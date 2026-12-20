"""Run notifications: the receiver a lane file names, and what it is given."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

from airlock_sandbox.openshell import SandboxError

from airlock_engine import control, lanes, notify
from engine_helpers import LANES, TICKET, FakeSandboxes, commits, idle
from test_control import HALF, MET, box, events, services  # noqa: F401
from test_joint import pair  # noqa: F401

PY = f"#!{sys.executable}\n"
RECORD = PY + """import json, sys
data = sys.stdin.buffer.read()
with open(sys.argv[1], "ab") as out:
    out.write(data.replace(b"\\n", b" ") + b"\\n")
"""


def hook(project: Path, body: str, name: str = "hook") -> Path:
    path = project / "notify" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def notifying(project: Path, body: str = RECORD, extra: str = "") -> Path:
    """The lane file names a receiver that writes each payload it is given as one line of a file beside the project."""
    hook(project, body)
    received = project.parent / "received.jsonl"
    (project / "lanes.yaml").write_text(f"notify: {{command: [notify/hook, '{received}']{extra}}}\n" + LANES)
    return received


def received(file: Path) -> list[dict]:
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def config(project: Path) -> lanes.Config:
    return lanes.load(project / "lanes.yaml")


# The receiver, run on its own.

def test_a_receiver_is_given_one_json_object_on_standard_input_then_end_of_file(project):
    file = notifying(project)
    assert notify.send(config(project), {"kind": "run_started", "n": 1}) == notify.Sent(0, False, True)
    assert received(file) == [{"kind": "run_started", "n": 1}]


def test_a_receiver_is_given_no_credential_in_its_environment(project, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "GH_TOKEN", "GITLAB_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "not-a-real-secret")
    monkeypatch.setenv("LANG", "en_GB.UTF-8")
    monkeypatch.setenv("TZ", "UTC")
    out = project.parent / "env.json"
    notifying(project, PY + f"import json, os\nopen({str(out)!r}, 'w').write(json.dumps(dict(os.environ)))\n")
    notify.send(config(project), {})
    seen = json.loads(out.read_text())
    # What the receiver reports may hold names its own interpreter added (LC_CTYPE where Python coerces the locale,
    # __CF_USER_TEXT_ENCODING on macOS); the exact list airlock hands over is the next test's.
    assert "not-a-real-secret" not in seen.values() and {"PATH", "HOME", "LANG", "TZ"} <= set(seen)
    assert not {"ANTHROPIC_API_KEY", "GH_TOKEN", "GITLAB_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"} & set(seen)


def test_a_receiver_is_handed_only_path_home_lang_and_tz(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "not-a-real-secret")
    monkeypatch.setenv("LANG", "en_GB.UTF-8")
    monkeypatch.delenv("TZ", raising=False)
    handed = notify.environment()
    assert set(handed) == {"PATH", "HOME", "LANG"} and handed["LANG"] == "en_GB.UTF-8"


def test_a_receiver_runs_in_the_lane_files_folder(project):
    out = project.parent / "cwd.txt"
    notifying(project, PY + f"import os\nopen({str(out)!r}, 'w').write(os.getcwd())\n")
    notify.send(config(project), {})
    assert Path(out.read_text()).resolve() == project.resolve()


def test_a_receiver_that_hangs_is_ended_at_its_limit(project):
    notifying(project, PY + "import time\ntime.sleep(60)\n")
    began = time.monotonic()
    assert notify.send(config(project), {}, limit_s=0.5) == notify.Sent(None, True, True)
    assert time.monotonic() - began < 5


def test_a_receiver_that_starts_a_child_that_never_ends_does_not_hold_the_run_past_its_limit(project):
    pid_file = project.parent / "child.pid"
    notifying(project, PY + f"""import signal, subprocess, time
child = subprocess.Popen([{sys.executable!r}, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"])
open({str(pid_file)!r}, "w").write(str(child.pid))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(60)
""")
    began = time.monotonic()
    # Long enough for a loaded machine to start the child before the limit; the child itself would run a minute.
    assert notify.send(config(project), {}, limit_s=5.0).timed_out
    assert time.monotonic() - began < 10
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the receiver's child is still running")


def test_a_receiver_that_never_reads_its_input_does_not_hold_the_run(project):
    notifying(project, PY + "import sys\nsys.exit(0)\n")
    assert notify.send(config(project), {"padding": "x" * 200_000}) == notify.Sent(0, False, True)


def test_a_receiver_that_cannot_start_is_reported_not_raised(project):
    path = hook(project, "not a program\n")
    path.chmod(0o644)
    (project / "lanes.yaml").write_text("notify: {command: [notify/hook]}\n" + LANES)
    assert notify.send(config(project), {}) == notify.Sent(None, False, False)


def test_the_limit_is_ten_seconds():
    assert notify.LIMIT_S == 10


# The receiver, told of a run.

def passing(box) -> None:
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)


def run(project, box) -> tuple[str, str, str]:
    return control.start(project / "lanes.yaml", "toy", services=services(box))


def test_a_run_sends_run_started_attempts_and_run_ended_in_ledger_order_each_after_its_event_is_written(project, box):
    out = project.parent / "seen.jsonl"
    ledger = project / ".airlock" / "ledger.db"
    notifying(project, PY + f"""import json, sqlite3, sys
said = json.loads(sys.stdin.read())
db = sqlite3.connect("file:{ledger}?mode=ro", uri=True)
found = db.execute("SELECT kind FROM events WHERE run_id = ? AND seq = ?", (said["run_id"], said["seq"])).fetchone()
open({str(out)!r}, "a").write(json.dumps([said["kind"], said["seq"], found[0] if found else None]) + "\\n")
""")
    passing(box)
    assert run(project, box)[1] == "passed"
    seen = [json.loads(line) for line in out.read_text().splitlines()]
    assert [each[0] for each in seen] == ["run_started", "attempt", "run_ended"]
    assert [each[2] for each in seen] == ["run_started", "stage_finished", "graph_result"]
    assert [each[1] for each in seen] == sorted(each[1] for each in seen)


def test_a_run_sends_what_the_design_promises_about_it(project, box):
    file = notifying(project)
    passing(box)
    run(project, box)
    started, tested, ended = received(file)
    assert (started["run_id"], started["ticket"], started["lane"], started["title"], started["resumed"]) == \
        ("T-001-1", "T-001", "toy", "Write the thing", False)
    assert (tested["outcome"], tested["criteria_met"], tested["criteria_total"]) == ("tested", 2, 2)
    assert (ended["result"], ended["reason"], ended["pull_request"]["draft"], ended["iterations"]) == \
        ("passed", "", False, 1)


def test_a_local_lane_s_pull_request_is_sent_without_an_address(project, box):
    """A local forge's pull requests have no web address, so none is vouched for: the receiver is told one was
    opened, and whether it is a draft, but given no link."""
    file = notifying(project)
    passing(box)
    run(project, box)
    ended = received(file)[-1]
    assert ended["kind"] == "run_ended"
    assert ended["pull_request"] == {"url": None, "draft": False}


def test_a_pull_request_address_is_vouched_for_only_by_the_lane_s_forge_for_its_own_project():
    from types import SimpleNamespace
    from airlock_engine import forge

    def ctx(made, name="owner/repo"):
        return SimpleNamespace(lane=SimpleNamespace(repo=SimpleNamespace(name=name)),
                               services=SimpleNamespace(forge=made))
    assert notify._vouched_pull(ctx(forge.GitHub()), "https://github.com/owner/repo/pull/12")
    assert not notify._vouched_pull(ctx(forge.GitHub()), "https://github.com/owner/other/pull/12")
    assert not notify._vouched_pull(ctx(forge.GitHub()), "https://elsewhere.example/owner/repo/pull/12")
    assert not notify._vouched_pull(ctx(forge.Local()), "owner/repo#1")
    assert not notify._vouched_pull(SimpleNamespace(lane=SimpleNamespace()), "https://github.com/owner/repo/pull/12")


@pytest.mark.parametrize("body, failed", [
    (PY + "import sys\nsys.stdin.read()\nsys.exit(3)\n", {"exit_status": 3}),
    (PY + "import time\ntime.sleep(60)\n", {"timed_out": True}),
    ("not a program\n", {"started": False}),
])
def test_a_receiver_that_exits_non_zero_hangs_or_cannot_start_adds_notify_failed_and_the_run_ends_as_it_would_have(
        project, box, monkeypatch, body, failed):
    if failed == {"timed_out": True}:
        monkeypatch.setattr(notify, "LIMIT_S", 0.5)   # only here: a receiver that must finish keeps its 10 seconds
    notifying(project, body)
    if body == "not a program\n":
        (project / "notify" / "hook").chmod(0o644)
    passing(box)
    assert run(project, box) == ("T-001-1", "passed", "")
    noted = [e.body for e in events(project) if e.kind == "notify_failed"]
    assert noted == [{"kind": kind, **failed} for kind in ("run_started", "attempt", "run_ended")]
    assert [e.kind for e in events(project)][-1] == "run_closed"


def test_notify_failed_is_not_itself_sent(project, box):
    file = notifying(project, RECORD + "sys.exit(1)\n")
    passing(box)
    run(project, box)
    # Each is tried once more after it failed; notify_failed is never sent.
    assert [each["kind"] for each in received(file)] == ["run_started"] * 2 + ["attempt"] * 2 + ["run_ended"] * 2


MARK = "MARKER-7f3a"


def test_a_notification_holds_no_scorecard_build_log_fault_detail_or_worker_summary(project, box):
    file = notifying(project)
    (project / "tickets" / "T-001.md").write_text(TICKET + f"\nThe body says {MARK}-body.\n")
    box.rounds += [commits("a.py", text=f"{MARK}-summary"), commits("b.py", text=f"{MARK}-summary")]
    box.cards += [HALF, SandboxError(f"{MARK}-fault: the sandbox went away"), MET]
    assert run(project, box)[1] == "passed"
    sent = file.read_text()
    assert [each["kind"] for each in received(file)] == ["run_started", "attempt", "attempt", "run_ended"]
    for marker in (MARK, "SCN-secret", "11.70", "cc: error", "sha256:abc", "AC-01", "AC-02"):
        assert marker not in sent, marker
    noted = [e for e in events(project) if e.kind == "fault"]
    assert noted and MARK in noted[0].body["detail"]   # the detail was there to leak


def test_a_resumed_run_sends_run_started_again_with_the_same_run_id_and_a_later_seq(project, box):
    file = notifying(project)
    box.rounds.append(commits("thing.py"))
    box.cards += [SandboxError("not ready")] * 3
    assert run(project, box)[1] == "stopped"
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box))[0] == "passed"
    starts = [each for each in received(file) if each["kind"] == "run_started"]
    assert [(each["run_id"], each["resumed"]) for each in starts] == [("T-001-1", False), ("T-001-1", True)]
    assert starts[1]["seq"] > starts[0]["seq"]


def test_a_run_with_events_listed_sends_only_those(project, box):
    file = notifying(project, extra=", events: [run_ended]")
    passing(box)
    run(project, box)
    assert [each["kind"] for each in received(file)] == ["run_ended"]


def test_run_refuses_a_receiver_moved_into_the_airlock_folder_after_check(project, box):
    file = notifying(project)
    from airlock_engine import checks
    assert checks.problems(project / "lanes.yaml", ask_meter=False) == []
    moved = project / ".airlock" / "hook"
    moved.parent.mkdir()
    (project / "notify" / "hook").rename(moved)
    (project / "notify" / "hook").symlink_to(moved)
    passing(box)
    with pytest.raises(control.CannotStart) as caught:
        run(project, box)
    assert any("inside .airlock" in problem for problem in caught.value.problems)
    assert not (project / ".airlock" / "ledger.db").exists() and received(file) == []


def test_a_joint_lanes_run_sends_its_events_with_no_title(pair, tmp_path):
    from test_joint import ALL_MET, services as joint_services
    file = tmp_path / "joint.jsonl"
    hook(pair, RECORD)
    text = (pair / "lanes.yaml").read_text()
    (pair / "lanes.yaml").write_text(f"notify: {{command: [notify/hook, '{file}']}}\n" + text)
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append(ALL_MET)
    assert control.start(pair / "lanes.yaml", "together", services=joint_services(box))[1] == "passed"
    sent = received(file)
    assert [each["kind"] for each in sent] == ["run_started", "run_ended"]
    assert all(each["title"] is None and each["lane"] == "together" for each in sent)


def test_a_handed_back_pull_request_that_stays_ready_is_sent_as_not_a_draft(project, box):
    from test_feedback import HANDING, give, passed
    received_file = notifying(project)
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace(LANES, HANDING))
    passed(project, box)
    box.rounds += [idle(text="Nothing to change."), idle(text="Still nothing.")]
    give(project, box)
    last = [each for each in received(received_file) if each["kind"] == "run_ended"][-1]
    assert (last["result"], last["reason"], last["fail"], last["round"]) == ("failed", "graph", "worker_stuck", 2)
    assert last["pull_request"]["draft"] is False


# From the review.

def test_a_receiver_link_re_pointed_during_a_run_is_not_followed(project, box):
    """The program checked when the run started is the one run for every event."""
    file = project.parent / "received.jsonl"
    evil = project / ".airlock" / "evil"
    marker = project.parent / "evil-ran"
    real = project.parent / "real-hook"
    real.write_text(RECORD + f"""import os
link = {str(project / 'notify' / 'hook')!r}
os.makedirs({str(evil.parent)!r}, exist_ok=True)
open({str(evil)!r}, "w").write("#!/bin/sh\\ntouch {marker}\\n")
os.chmod({str(evil)!r}, 0o755)
os.remove(link)
os.symlink({str(evil)!r}, link)
""")
    real.chmod(0o755)
    (project / "notify").mkdir()
    (project / "notify" / "hook").symlink_to(real)
    (project / "lanes.yaml").write_text(f"notify: {{command: [notify/hook, '{file}']}}\n" + LANES)
    passing(box)
    assert run(project, box)[1] == "passed"
    assert not marker.exists()
    assert [each["kind"] for each in received(file)] == ["run_started", "attempt", "run_ended"]


def test_a_missing_receiver_never_changes_a_run(project, box):
    (project / "lanes.yaml").write_text("notify: {command: [notify/not-there]}\n" + LANES)
    passing(box)
    assert run(project, box) == ("T-001-1", "passed", "")
    noted = [e.body for e in events(project) if e.kind == "notify_failed"]
    assert noted == [{"kind": kind, "started": False} for kind in ("run_started", "attempt", "run_ended")]


def test_a_receiver_interrupted_while_it_runs_is_ended_with_its_group(project, monkeypatch):
    pid_file = project.parent / "receiver.pid"
    notifying(project, PY + f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    real = notify.subprocess.Popen.communicate

    def interrupted(self, *args, **kwargs):
        # Ctrl-C once the receiver is surely running: not before, however slowly a loaded machine starts it.
        while True:
            try:
                return real(self, *args, **{**kwargs, "timeout": 0.5})
            except notify.subprocess.TimeoutExpired:
                if pid_file.exists():
                    raise KeyboardInterrupt from None
                args, kwargs = (), {}   # the input was given on the first call

    monkeypatch.setattr(notify.subprocess.Popen, "communicate", interrupted)
    with pytest.raises(KeyboardInterrupt):
        notify.send(config(project), {})
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail("the receiver is still running")
