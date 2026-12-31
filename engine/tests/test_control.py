import json
import subprocess
import sys
import threading
import fcntl
from pathlib import Path

import pytest

from airlock_sandbox.launcher import BuildFailed
from airlock_sandbox.session import Ran

from airlock_engine import control, forge, lanes
from airlock_engine.faults import Fault
from airlock_engine.context import Context, Services
from airlock_engine.ledger import Event, Ledger
from engine_helpers import (LANES, TICKET, git, FakeSandboxes, FakeSession, commits, crashes, cut_short, idle, links_out,
                            reviewed, searched, says)
from test_stages_worker import spends

MET = {"AC-01": "met", "AC-02": "met"}
HALF = {"AC-01": "met", "AC-02": "not_met"}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box, forge_=None) -> Services:
    return Services(sandboxes=box, forge=forge_ or forge.Local(sleep=lambda seconds: None))


def events(project, run_id="T-001-1"):
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        return ledger.events(run_id)
    finally:
        ledger.close()


def finished(project, run_id="T-001-1"):
    return [(e.body["stage"], e.body["iteration"], e.body["signal"]) for e in events(project, run_id) if e.kind == "stage_finished"]


def pull_requests(project):
    file = project / "origin.git" / "airlock-pull-requests.json"
    return json.loads(file.read_text()) if file.is_file() else []


def test_a_run_takes_the_next_ticket_to_a_pull_request(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    seen: list[str] = []
    assert control.start(project / "lanes.yaml", "toy", services=services(box), on_run=seen.append) == ("T-001-1", "passed", "")
    assert seen == ["T-001-1"] and len(pull_requests(project)) == 1
    started = events(project)[0]
    assert started.kind == "run_started" and started.body["ticket"] == "T-001" and started.body["resumed"] is False
    assert started.body["budgets"] == {"iterations": 3, "ticket_usd": 2.0, "stage_minutes": 30, "cap": "engine",
                                       "hard_usd": None, "auto_raise": False}
    assert started.body["graph_hash"].startswith("sha256:")


def test_a_run_leaves_its_files_in_a_folder_that_ignores_itself(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert (project / ".airlock" / ".gitignore").read_text() == "*\n"


def test_a_run_folder_made_before_it_ignored_itself_gets_its_gitignore_on_the_next_run_and_on_resume(project, box):
    box.rounds += [commits("thing.py"), commits("thing.py", "y")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    ignore = project / ".airlock" / ".gitignore"
    ignore.unlink()                                    # as an older airlock left it: a ledger and no .gitignore
    assert (project / ".airlock" / "ledger.db").is_file()
    control.start(project / "lanes.yaml", "toy", "T-001", services=services(box))
    assert ignore.read_text() == "*\n"
    ignore.unlink()
    with pytest.raises(control.CannotStart, match="has ended"):   # a finished run is not carried on, but asked
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert ignore.read_text() == "*\n"


def test_a_finished_run_shows_nothing_under_airlock_in_git_status_of_a_checkout_with_no_gitignore(project, box):
    git(project, "init", "-q", "-b", "main")
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert (project / ".airlock" / "runs" / "T-001-1").is_dir()
    shown = git(project, "status", "--porcelain", "--untracked-files=all")
    assert "lanes.yaml" in shown and ".airlock" not in shown


def test_a_gitignore_already_in_the_run_folder_is_left_as_it_is(project, box):
    (project / ".airlock").mkdir()
    (project / ".airlock" / ".gitignore").write_text("ledger.db\n")
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert (project / ".airlock" / ".gitignore").read_text() == "ledger.db\n"


def test_a_ticket_that_has_run_is_not_picked_up_again_unless_named(project, box):
    box.rounds += [commits("thing.py"), commits("thing.py")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    with pytest.raises(control.CannotStart, match="no ticket is waiting"):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.start(project / "lanes.yaml", "toy", "T-001", services=services(box))[0] == "T-001-2"
    assert git(project / "origin.git", "rev-parse", "--verify", "ticket/T-001-2")


def test_a_run_does_not_start_on_a_lane_file_with_problems_or_an_unknown_lane_or_ticket(project, box):
    with pytest.raises(control.CannotStart, match="there is no lane other"):
        control.start(project / "lanes.yaml", "other", services=services(box))
    with pytest.raises(control.CannotStart, match="there is no ticket T-404"):
        control.start(project / "lanes.yaml", "toy", "T-404", services=services(box))
    (project / "lanes.yaml").write_text(LANES.replace("- {stage: prepare}", "- {stage: polish}"))
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert any("unknown stage polish" in problem for problem in caught.value.problems)
    assert not (project / ".airlock").exists()


def test_a_run_killed_part_way_finishes_after_resume_without_repeating_what_was_done(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    box.alive.add("airlock-worker-0")   # as if the engine had died without closing it
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert box.deleted == ["airlock-worker-0"] and len(box.commands) == 1 and len(box.validated) == 2
    assert finished(project) == [("intake", 0, "accepted"), ("prepare", 0, "ready"), ("implement", 1, "done"),
                                 ("collect", 1, "new_commit"), ("validate", 1, "scored"), ("filter", 1, "passed"),
                                 ("deliver", 0, "delivered")]
    starts = [e.body["resumed"] for e in events(project) if e.kind == "run_started"]
    assert starts == [False, True] and len(pull_requests(project)) == 1


def test_a_commit_holding_a_link_out_of_the_repo_is_validated_as_committed_also_on_resume(project, box):
    box.rounds.append(links_out(commit=True))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError, match="killed"):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert len(box.validated) == 2 and all(".venv" in seen["files"] for seen in box.validated)
    assert ("validate", 1, "scored") in finished(project) and len(box.commands) == 1


class DiesAfter(forge.Local):
    """A forge whose named call does its work and then dies, once: on the nth time it is made."""

    def __init__(self, call: str, nth: int = 1) -> None:
        super().__init__(sleep=lambda seconds: None)
        self.call, self.nth, self.made = call, nth, 0

    def _after(self, call: str) -> None:
        if call == self.call:
            self.made += 1
            if self.made == self.nth:
                raise RuntimeError(f"killed after {call}")

    def push(self, clone, name, branch):
        super().push(clone, name, branch)
        self._after("push")

    def pull_request(self, name, branch, base, title, body, **kwargs):
        made = super().pull_request(name, branch, base, title, body, **kwargs)
        self._after("pull_request")
        return made


def test_killed_between_the_push_and_the_ledger_resume_keeps_that_commit(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    with pytest.raises(RuntimeError, match="killed after push"):
        control.start(project / "lanes.yaml", "toy", services=services(box, DiesAfter("push")))
    pushed = git(project / "origin.git", "rev-parse", "ticket/T-001-1")
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == pushed
    assert len(box.opened) == 1 and len(box.commands) == 1          # no second worker, no second round
    assert box.validated[0]["label"] == pushed[:12] and len(pull_requests(project)) == 1


def test_killed_after_opening_the_pull_request_resume_opens_no_second_one(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    with pytest.raises(RuntimeError, match="killed after pull_request"):
        control.start(project / "lanes.yaml", "toy", services=services(box, DiesAfter("pull_request")))
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert len(pull_requests(project)) == 1
    delivered = [e.body["output"] for e in events(project) if e.kind == "stage_finished" and e.body["stage"] == "deliver"]
    assert delivered == [{"number": 1, "url": f"{project.resolve() / 'origin.git'}#1", "opened": False, "draft": False}]


def test_a_run_stopped_by_faulty_hidden_tests_validates_again_when_resumed(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [{"AC-01": "met", "AC-02": "error"}, MET]
    assert control.start(project / "lanes.yaml", "toy", services=services(box)) == ("T-001-1", "stopped", "filter gave untestable")
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert len(box.validated) == 2 and len(box.commands) == 1
    assert [each for each in finished(project) if each[0] == "filter"] == [("filter", 1, "untestable"), ("filter", 1, "passed")]


def test_a_run_stopped_by_a_fault_runs_that_stage_again_when_resumed(project, box):
    limited = [json.dumps({"type": "result", "is_error": True, "api_error_status": 429}).encode() + b"\n"]
    box.rounds += [lambda repo, command: (limited, commits("x.py")(repo, command)[1]), commits("thing.py", session="s-2")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == (
        "stopped", "usage_limit: reported by the worker's own output")
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert len(box.opened) == 2 and "--resume" not in box.commands[1]


def test_money_spent_before_the_kill_still_counts_after_resume(project, box):
    box.rounds.append(commits("thing.py", cost=2.5))
    box.cards += [RuntimeError("killed"), HALF]
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("failed", "budget_spent: ticket_usd")


KILLED_MID_STAGE = """\
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from airlock_sandbox import image
from airlock_engine import control, forge
image.stale = lambda name=None: None      # as the suite's own fixture has it: Docker is not asked about the image
from airlock_engine import proof
proof.problem = lambda ledger_path, holdouts, lane: None   # as the suite's fixture has it: stubs taken as passed
from airlock_engine.context import Services
from engine_helpers import FakeSandboxes, FakeSession
from test_stages_worker import spends


class Spending(FakeSession):
    def run(self, command, *, timeout=3600, on_line=None):
        lines, _ = spends(0.50, lines=5)(self.repo, command)      # $2.50 on the stream, and then nothing
        for line in lines:
            on_line(line)
        print("spent", flush=True)
        time.sleep(600)


class Box(FakeSandboxes):
    def open_worker(self, **kwargs):
        made = super().open_worker(**kwargs)
        made.__class__ = Spending
        return made


services = Services(sandboxes=Box(Path(sys.argv[3])), forge=forge.Local(sleep=lambda seconds: None))
control.start(Path(sys.argv[1]) / "lanes.yaml", "toy", services=services)
"""


def killed_mid_stage(project, tmp_path):
    """An engine in a process of its own, killed with SIGKILL while its worker stage is spending: no handler runs."""
    (project / "lanes.yaml").write_text(LANES.replace("ticket_usd: 2.00", "ticket_usd: 4.00"))
    child = subprocess.Popen([sys.executable, "-c", KILLED_MID_STAGE, str(project), str(Path(__file__).parent),
                              str(tmp_path / "child-sandboxes")], stdout=subprocess.PIPE,
                             stderr=open(tmp_path / "child.err", "wb"), text=True)
    try:
        said = child.stdout.readline().strip()
        assert said == "spent", (tmp_path / "child.err").read_text()[-2000:]
    finally:
        child.kill()
        child.wait()
        child.stdout.close()
    assert [e.kind for e in events(project)].count("stage_finished") == 2     # intake and prepare only


def test_an_engine_killed_mid_stage_has_that_stages_spend_recorded_on_resume_and_the_budget_counts_it(project, box,
                                                                                                      tmp_path):
    killed_mid_stage(project, tmp_path)
    box.rounds.append(spends(0.50, lines=4))                   # the next worker reaches $4.00 with what went before
    run_id, (result, reason) = "T-001-1", control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert (result, reason) == ("failed", "over_budget: ticket_usd")
    log = events(project, run_id)
    killed = [e for e in log if e.kind == "stage_finished" and e.body.get("ended_by") == "killed"]
    assert len(killed) == 1 and killed[0].body["stage"] == "implement" and killed[0].body["signal"] is None
    assert killed[0].body["cost_usd"] >= 2.50 and killed[0].body["searches"] == 0
    resumed = next(e.seq for e in log if e.kind == "run_started" and e.body["resumed"])
    assert killed[0].seq < resumed                             # written before anything else is decided
    (fault,) = [e.body for e in log if e.kind == "fault"]
    assert fault["kind"] == "over_budget" and len(box.commands) == 1


def test_an_engine_killed_mid_stage_over_the_budget_is_not_given_another_worker(project, box, tmp_path):
    killed_mid_stage(project, tmp_path)
    (project / "lanes.yaml").write_text(LANES)                 # $2.00: the killed stage alone is past it
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == (
        "failed", "budget_spent: ticket_usd")
    assert box.commands == []


def killed_in_process(project, box, monkeypatch, held=None, *, lines=3):
    """As if the engine were killed mid-stage: the stage's end is never written."""
    from airlock_engine import runner as runner_module

    def dies(repo, command):
        made, _ = spends(0.50, lines=lines)(repo, command)
        return made + [b"\0KILL"], Ran(0, b"", b"")

    class Killed(BaseException):
        pass

    def feed(self, line, real=__import__("airlock_engine.worker", fromlist=["Reader"]).Reader.feed):
        if line == b"\0KILL":
            raise Killed()
        real(self, line)

    with monkeypatch.context() as patched:
        patched.setattr(runner_module.Runner, "_cut_short", lambda *args: None)
        patched.setattr("airlock_engine.worker.Reader.feed", feed)
        box.rounds.append(dies)
        with pytest.raises(Killed):
            control.start(project / "lanes.yaml", "toy", services=held or services(box))


def test_a_killed_stage_whose_trajectory_cannot_be_read_is_recorded_at_zero_with_a_note(project, box, monkeypatch):
    killed_in_process(project, box, monkeypatch)
    for each in (project / ".airlock" / "runs" / "T-001-1").glob("trajectory-*.jsonl"):
        each.unlink()
        each.mkdir()                                            # there, and not a file that can be read
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    (killed,) = [e.body for e in events(project) if e.kind == "stage_finished" and e.body.get("ended_by") == "killed"]
    assert killed["cost_usd"] == 0 and "trajectory" in killed["note"] and "Error" in killed["note"]


def test_a_worker_stage_whose_worker_never_started_is_not_taken_for_a_killed_one(project, box, monkeypatch):
    """An engine error before the worker started leaves a stage_started and no trajectory: nothing was spent,
    so nothing is recorded, as for any exit with no spend."""
    from airlock_engine import gitio

    def broken(*args, **kwargs):
        raise KeyboardInterrupt                                 # as the bundle is made, before any worker

    with monkeypatch.context() as patched:
        patched.setattr(gitio, "bundle", broken)
        with pytest.raises(KeyboardInterrupt):
            control.start(project / "lanes.yaml", "toy", services=services(box))
    assert not list((project / ".airlock" / "runs" / "T-001-1").glob("trajectory-*.jsonl"))
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert not [e for e in events(project) if e.kind == "stage_finished" and e.body.get("ended_by") == "killed"]


def test_on_a_metered_lane_a_killed_stage_records_the_larger_of_its_trajectory_and_the_meter_and_counts_it_once(
        project, box, monkeypatch):
    from engine_helpers import FakeMeter
    metered_lane(project)
    meter = FakeMeter()
    killed_in_process(project, box, monkeypatch, with_meter(box, meter))   # $1.50 on the stream
    meter.usd = 1.80                                                       # and the meter saw more

    def again(repo, command):
        meter.usd += 0.30
        return commits("thing.py", cost=0.01)(repo, command)

    box.rounds.append(again)
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=with_meter(box, meter)) == ("passed", "")
    ends = [(e.body.get("ended_by"), e.body["cost_usd"]) for e in events(project)
            if e.kind == "stage_finished" and e.body["stage"] == "implement"]
    assert ends == [("killed", pytest.approx(1.80)), (None, pytest.approx(0.30))]
    assert sum(e.body["cost_usd"] for e in events(project) if e.kind == "stage_finished") == pytest.approx(meter.usd)


def test_a_build_log_holding_nul_reaches_the_next_worker_without_it_and_the_run_goes_on(project, box):
    validating = box.validate

    def dumps_binary(**given):
        try:
            return validating(**given)
        finally:
            with open(given["out"] / "build.log", "ab") as log:
                log.write(b"FAIL: buffer \x00\x01\x02 dumped\n")

    box.validate = dumps_binary
    box.rounds += [commits("thing.py"), commits("more.py", session="s-2", message="m-2")]
    box.cards += [BuildFailed("the build command ended with exit status 1"), MET]   # a failed build, then a pass
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("passed", "")
    repair = box.commands[1]
    assert not any("\0" in arg for arg in repair) and any("buffer" in arg and "dumped" in arg for arg in repair)


def test_what_cannot_be_resumed(project, box):
    with pytest.raises(control.CannotStart, match="there is no run T-001-1"):
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    with pytest.raises(control.CannotStart, match="has ended: passed"):
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))


def test_two_runners_cannot_work_on_one_run(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    folder = project / ".airlock" / "runs" / "T-001-1"
    assert control.is_locked(folder) is False
    with control.locked(folder):
        assert control.is_locked(folder) is True
        with pytest.raises(control.CannotStart, match="another runner is working on T-001-1") as caught:
            control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
        assert caught.value.code == "run_still_going"
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")


def done(seq, stage, iteration, signal):
    return Event(seq, "t", "stage_finished", {"stage": stage, "iteration": iteration, "signal": signal, "output": {"n": seq}})


def test_what_a_resume_takes_as_done():
    lost = Event(5, "t", "fault", {"stage": "collect", "iteration": 1, "kind": "worker_lost", "detail": "", "response": "fresh_worker"})
    retried = Event(9, "t", "fault", {"stage": "validate", "iteration": 1, "kind": "sandbox_failed", "detail": "", "response": "retry"})
    log = [done(1, "intake", 0, "accepted"), done(2, "prepare", 0, "ready"), done(3, "implement", 1, "done"), lost,
           done(6, "implement", 1, "done"), done(7, "collect", 1, "new_commit"), retried]
    assert control.recorded(log) == {("intake", 0): ("accepted", {"n": 1}), ("prepare", 0): ("ready", {"n": 2}),
                                     ("implement", 1): ("done", {"n": 6}), ("collect", 1): ("new_commit", {"n": 7})}
    assert control.recorded(log[:4]) == {("intake", 0): ("accepted", {"n": 1}), ("prepare", 0): ("ready", {"n": 2})}


def test_a_stage_that_stopped_the_run_is_run_again_and_a_stop_at_filter_validates_again():
    log = [done(1, "intake", 0, "accepted"), done(2, "validate", 1, "scored"), done(3, "filter", 1, "untestable"),
           Event(4, "t", "graph_result", {"result": "stopped", "reason": "", "stopped_at": {"stage": "filter", "iteration": 1}})]
    assert control.recorded(log) == {("intake", 0): ("accepted", {"n": 1})}
    refused = [done(1, "intake", 0, "refused"),
               Event(2, "t", "graph_result", {"result": "stopped", "reason": "", "stopped_at": {"stage": "intake", "iteration": 0}})]
    assert control.recorded(refused) == {}
    by_fault = log[:3] + [Event(4, "t", "graph_result", {"result": "stopped", "reason": "usage_limit", "stopped_at": None})]
    assert ("filter", 1) in control.recorded(by_fault)


class DiesBeforePush(forge.Local):
    """A forge that dies on its first push, before anything reaches the origin."""

    def __init__(self) -> None:
        super().__init__(sleep=lambda seconds: None)
        self.died = False

    def push(self, clone, name, branch):
        if not self.died:
            self.died = True
            raise RuntimeError("killed before push")
        super().push(clone, name, branch)


def test_killed_after_moving_the_branch_but_before_the_push_resume_pushes_that_commit(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    with pytest.raises(RuntimeError, match="killed before push"):
        control.start(project / "lanes.yaml", "toy", services=services(box, DiesBeforePush()))
    clone = project / ".airlock" / "runs" / "T-001-1" / "clone.git"
    taken = git(clone, "rev-parse", "ticket/T-001-1")
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == taken
    assert len(box.opened) == 1 and len(box.commands) == 1 and len(pull_requests(project)) == 1


def test_killed_after_the_push_in_deliver_resume_keeps_that_commit_and_opens_one_pull_request(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    with pytest.raises(RuntimeError, match="killed after push"):
        control.start(project / "lanes.yaml", "toy", services=services(box, DiesAfter("push", nth=2)))
    pushed = git(project / "origin.git", "rev-parse", "ticket/T-001-1")
    assert pull_requests(project) == []
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == pushed
    assert len(box.commands) == 1 and len(box.validated) == 1 and len(pull_requests(project)) == 1
    assert [each[0] for each in finished(project)].count("deliver") == 1


def interrupted(repo, command):
    raise KeyboardInterrupt   # Ctrl-C while the worker is at work


class Revives(FakeSandboxes):
    """Sandboxes where a lost worker sandbox is lost alone: the next one opened works."""

    def open_worker(self, **kwargs):
        self.lost = False
        return super().open_worker(**kwargs)


def loses(box, name):
    """A worker round that commits, after which its sandbox dies."""
    def act(repo, command):
        made = commits(name)(repo, command)
        box.lost = True
        return made
    return act


def test_resume_does_not_take_the_dead_worker_s_results_from_a_restarted_iteration(project, box):
    box = Revives(box.tmp)
    box.rounds += [loses(box, "lost.py"), interrupted, commits("thing.py")]
    box.cards.append(MET)
    with pytest.raises(KeyboardInterrupt):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.is_locked(project / ".airlock" / "runs" / "T-001-1") is False
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    log = events(project)
    second = max(e.seq for e in log if e.kind == "run_started")
    after = [e for e in log if e.seq > second]
    # The dead worker's implement is not taken as done: the resumed run starts a worker before anything else.
    assert [e.kind for e in after if e.kind == "fault"] == []
    assert [(e.body["stage"], e.body["iteration"]) for e in after if e.kind == "stage_started"][:2] == [
        ("implement", 1), ("collect", 1)]
    assert len(box.opened) == 3 and "lost.py" not in git(project / "origin.git", "ls-tree", "--name-only",
                                                         "ticket/T-001-1")


def test_fresh_worker_restarts_used_before_the_kill_still_count_after_resume(project, box):
    box.rounds += [crashes(), crashes(), commits("thing.py"), crashes()]
    box.cards += [RuntimeError("killed"), HALF]
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    result, reason = control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert (result, reason.split(":")[0]) == ("stopped", "worker_crashed")
    responses = [e.body["response"] for e in events(project) if e.kind == "fault"]
    assert responses == ["fresh_worker", "fresh_worker", "stop"]


def test_a_resume_reads_the_lane_afresh_and_records_its_new_hash(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    (project / "lanes.yaml").write_text(LANES.replace("ticket_usd: 2.00", "ticket_usd: 5.00"))
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    first, second = [e.body for e in events(project) if e.kind == "run_started"]
    assert second["resumed"] is True and second["budgets"]["ticket_usd"] == 5.0
    assert second["graph_hash"] != first["graph_hash"]
    assert second["graph_hash"] == lanes.load(project / "lanes.yaml").graph_hash("toy")


def test_a_resume_refuses_a_run_that_failed(project, box):
    box.rounds.append(commits("thing.py", cost=2.5))
    box.cards.append(HALF)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == (
        "failed", "budget_spent: ticket_usd")
    count = len(events(project))
    with pytest.raises(control.CannotStart, match="has ended: failed"):
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert len(events(project)) == count


def test_the_lock_is_held_for_the_whole_run(project, box):
    folder = project / ".airlock" / "runs" / "T-001-1"
    held: list[bool] = []

    def looks(repo, command):
        held.append(control.is_locked(folder))
        return commits("thing.py")(repo, command)

    box.rounds.append(looks)
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert held == [True] and control.is_locked(folder) is False


def test_a_lock_left_by_a_dead_process_does_not_block_the_next_runner(tmp_path):
    folder = tmp_path / "runs" / "T-001-1"
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys, time\nfrom pathlib import Path\nfrom airlock_engine import control\n"
         "with control.locked(Path(sys.argv[1])):\n    print('held', flush=True)\n    time.sleep(60)\n",
         str(folder)], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "held"
        assert control.is_locked(folder) is True
    finally:
        child.kill()
        child.wait()
        child.stdout.close()
    assert control.is_locked(folder) is False
    with control.locked(folder):
        pass


def test_a_restart_mark_alone_drops_what_the_iteration_had_done():
    marked = Event(5, "t", "iteration_restarted", {"iteration": 1, "reason": "worker_lost"})
    log = [done(1, "intake", 0, "accepted"), done(2, "prepare", 0, "ready"), done(3, "implement", 1, "done"),
           done(4, "collect", 1, "new_commit"), marked]
    assert control.recorded(log) == {("intake", 0): ("accepted", {"n": 1}), ("prepare", 0): ("ready", {"n": 2})}


def test_what_was_done_after_a_resumed_stop_is_kept():
    log = [done(1, "intake", 0, "accepted"), done(2, "validate", 1, "scored"), done(3, "filter", 1, "untestable"),
           Event(4, "t", "graph_result", {"result": "stopped", "reason": "", "stopped_at": {"stage": "filter", "iteration": 1}}),
           Event(5, "t", "run_started", {"resumed": True}), done(6, "validate", 1, "scored"), done(7, "filter", 1, "passed")]
    assert control.recorded(log) == {("intake", 0): ("accepted", {"n": 1}), ("validate", 1): ("scored", {"n": 6}),
                                     ("filter", 1): ("passed", {"n": 7})}


def test_a_fault_at_filter_that_stopped_the_run_validates_again():
    faulty = Event(4, "t", "fault", {"stage": "filter", "iteration": 1, "kind": "holdouts_faulty", "detail": "",
                                     "response": "stop"})
    log = [done(1, "intake", 0, "accepted"), done(2, "collect", 1, "new_commit"), done(3, "validate", 1, "scored"),
           faulty, Event(5, "t", "graph_result", {"result": "stopped", "reason": "", "stopped_at": None})]
    assert control.recorded(log) == {("intake", 0): ("accepted", {"n": 1}), ("collect", 1): ("new_commit", {"n": 2})}


STALE = "the sandbox image airlock-base:dev holds an older harness than this checkout; run `airlock-sandbox build-image`"


def test_a_stale_image_stops_a_run_before_it_starts_and_says_to_build_the_image(project, box, monkeypatch):
    from airlock_sandbox import image
    monkeypatch.setattr(image, "stale", lambda name=None: STALE)
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert STALE in caught.value.problems and box.opened == [] and not (project / ".airlock" / "runs").exists()


def test_a_stale_image_stops_a_resume_too(project, box, monkeypatch):
    from airlock_sandbox import image
    box.rounds.append(interrupted)
    with pytest.raises(KeyboardInterrupt):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    monkeypatch.setattr(image, "stale", lambda name=None: STALE)
    with pytest.raises(control.CannotStart) as caught:
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert caught.value.problems == [STALE] and len(box.opened) == 1


def test_a_resume_deletes_what_the_killed_run_left_before_it_starts_work(project, box):
    box.rounds.append(interrupted)
    with pytest.raises(KeyboardInterrupt):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    box.alive.add("airlock-worker-0")   # as if the engine had died without closing it
    seen: list[list[str]] = []

    def looks(repo, command):
        seen.append(list(box.deleted))
        return commits("thing.py")(repo, command)

    box.rounds.append(looks)
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert seen == [["airlock-worker-0"]]
    resumed = [e.body for e in events(project) if e.kind == "run_started"][1]
    assert resumed["swept"] == {"sandboxes_deleted": ["airlock-worker-0"]}


def test_a_run_stopped_at_collect_with_its_restarts_used_up_resumes_by_running_implement_again(project, box):
    box = Revives(box.tmp)
    box.rounds += [crashes(), crashes(), loses(box, "lost.py"), commits("thing.py")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == (
        "stopped", "worker_lost: sandbox is not ready (phase: Error)")
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert len(box.opened) == 4 and len(pull_requests(project)) == 1
    assert "lost.py" not in git(project / "origin.git", "ls-tree", "--name-only", "ticket/T-001-1")


class KilledAtCollect(FakeSandboxes):
    """Sandboxes whose first worker is interrupted as collect starts to take its commits out."""

    def open_worker(self, **kwargs):
        made = super().open_worker(**kwargs)
        if len(self.opened) == 1:
            made.__class__ = type("Killed", (FakeSession,), {"pull_commits": interrupted_pull})
        return made


def interrupted_pull(session, dest, base):
    raise KeyboardInterrupt


def test_killed_between_implement_and_collect_resume_runs_implement_again_and_spends_no_restart(project, box):
    box = KilledAtCollect(box.tmp)
    box.rounds += [commits("lost.py"), commits("thing.py")]
    box.cards.append(MET)
    with pytest.raises(KeyboardInterrupt):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")
    assert [e for e in events(project) if e.kind == "fault"] == [] and len(box.opened) == 2
    assert "lost.py" not in git(project / "origin.git", "ls-tree", "--name-only", "ticket/T-001-1")


def test_a_run_killed_after_its_result_is_swept_when_resume_refuses_it(project, box, monkeypatch):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    close = Context.drop_session

    def dies_after_the_result(ctx):
        if ctx.ledger.events(ctx.run_id)[-1].kind == "graph_result":
            raise KeyboardInterrupt
        close(ctx)

    monkeypatch.setattr(Context, "drop_session", dies_after_the_result)
    with pytest.raises(KeyboardInterrupt):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    monkeypatch.setattr(Context, "drop_session", close)
    assert box.alive == {"airlock-worker-0"}
    with pytest.raises(control.CannotStart, match="has ended: passed"):
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert box.alive == set() and box.deleted == ["airlock-worker-0"]
    closed = events(project)[-1]
    assert closed.kind == "run_closed" and closed.body["sandboxes_deleted"] == ["airlock-worker-0"]
    count = len(events(project))
    with pytest.raises(control.CannotStart, match="has ended: passed"):
        control.resume(project / "lanes.yaml", "T-001-1", services=services(box))
    assert len(events(project)) == count


def test_a_runner_waits_out_a_viewer_that_is_looking_at_the_lock(tmp_path):
    folder = tmp_path / "runs" / "T-001-1"
    folder.mkdir(parents=True)
    viewer = open(folder / "lock", "a")
    fcntl.flock(viewer, fcntl.LOCK_EX | fcntl.LOCK_NB)   # what is_locked does, for a moment
    threading.Timer(0.01, viewer.close).start()
    with control.locked(folder):
        pass


def test_a_run_starts_by_deleting_sandboxes_nobody_owns_and_says_so(project, box):
    box.stray = ["airlock-test-dead", "airlock-worker-dead"]
    box.alive |= set(box.stray)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"
    log = events(project)
    assert [e.kind for e in log[:2]] == ["run_started", "swept"]
    assert log[1].body == {"deleted": ["airlock-test-dead", "airlock-worker-dead"]}
    assert box.deleted[:2] == ["airlock-test-dead", "airlock-worker-dead"]


def test_a_run_with_nothing_to_sweep_writes_no_swept_event_and_one_that_cannot_list_says_so(project, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert "swept" not in [e.kind for e in events(project)]

    def cannot():
        raise RuntimeError("gateway down: secret detail")

    box.strays = cannot
    box.rounds.append(commits("other.py"))
    box.cards.append(MET)
    run_id, result, _ = control.start(project / "lanes.yaml", "toy", "T-001", services=services(box))
    assert result == "passed"
    (swept,) = [e.body for e in events(project, run_id) if e.kind == "swept"]
    assert swept == {"deleted": [], "list_failed": "RuntimeError"}


def test_a_live_run_in_another_project_keeps_its_sandboxes(monkeypatch):
    """Review Focus 3, with real lock files: owned by a live process, not a stray; its owner dead, a stray."""
    import airlock_sandbox.openshell as real_openshell
    from airlock_engine.sandboxes import Real
    hold = ("import sys, time\nfrom airlock_sandbox import owners\n"
            "with owners.owned(sys.argv[1]):\n    print('held', flush=True)\n    time.sleep(60)\n")
    monkeypatch.setattr(real_openshell, "names", lambda: {"airlock-worker-live", "airlock-build-gone", "not-airlocks"})
    other = subprocess.Popen([sys.executable, "-c", hold, "airlock-worker-live"], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline() == "held\n"
        assert Real().strays() == ["airlock-build-gone"]
        other.kill()
        other.wait()
        assert Real().strays() == ["airlock-build-gone", "airlock-worker-live"]
    finally:
        other.kill()
        other.wait()


def stage_ends(project, run_id="T-001-1"):
    return [(e.body["signal"], e.body.get("ended_by"), e.body["cost_usd"]) for e in events(project, run_id)
            if e.kind == "stage_finished" and e.body["stage"] == "implement"]


def test_a_worker_cut_short_records_what_it_spent_before_its_fault_and_is_run_again(project, box):
    box.rounds += [cut_short(), commits("thing.py", cost=0.10, session="s-2", message="m-2")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"
    (cut, done) = stage_ends(project)
    assert cut[:2] == (None, "crash") and cut[2] > 0.10 and done == ("done", None, 0.10)
    kinds = [e.kind for e in events(project)]
    assert kinds.index("fault") == kinds.index("stage_finished", kinds.index("model_call")) + 1
    from airlock_engine.summary import summarise
    assert summarise(events(project)).cost_usd == pytest.approx(cut[2] + 0.10)


def test_a_stage_whose_first_line_reaches_the_tickets_budget_fails_the_ticket_without_a_fresh_worker(project, box):
    # The watchdog sees the spend as the line arrives, so the ticket fails in the stage, not before the next one.
    (project / "lanes.yaml").write_text(LANES.replace("ticket_usd: 2.00", "ticket_usd: 0.05"))
    box.rounds.append(cut_short())
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("failed", "over_budget: ticket_usd")
    assert len(box.opened) == 1                # the fresh worker the fault asked for was never started


def test_an_engine_error_mid_stage_records_the_stage_as_cut_short_and_resume_runs_it_again(project, box):
    def bug(repo, command):
        raise RuntimeError("a bug in the engine")

    box.rounds += [bug, commits("thing.py")]
    box.cards.append(MET)
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert stage_ends(project) == [(None, "error", 0.0)]
    assert ("implement", 1) not in control.recorded(events(project))
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box)) == ("passed", "")


def test_a_worker_stage_records_the_searches_it_made_however_it_ends(project, box):
    def commits_after_a_search(repo, command):
        lines, ran = commits("thing.py", cost=0.10, session="s-2", message="m-2")(repo, command)
        return [*lines[:-1], searched("m-3", reported=0), lines[-1]], ran

    box.rounds += [lambda repo, command: ([*says()[:2], searched()], Ran(1, b"", b"")), commits_after_a_search]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"
    ends = [(e.body["signal"], e.body["searches"]) for e in events(project)
            if e.kind == "stage_finished" and e.body["stage"] == "implement"]
    assert ends == [(None, 3), ("done", 1)]        # two reported and one WebSearch call; then one call


def test_a_stage_with_no_signal_is_never_taken_as_done():
    log = [done(1, "prepare", 0, "ready"),
           Event(2, "t", "stage_finished", {"stage": "implement", "iteration": 1, "signal": None, "output": {},
                                            "cost_usd": 0.3, "ended_by": "budget"})]
    assert set(control.recorded(log)) == {("prepare", 0)}


def test_a_run_whose_worker_overspends_fails_with_the_spend_on_record(project, box):
    from test_stages_worker import spends
    box.rounds.append(spends(0.50, lines=10))
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("failed", "over_budget: ticket_usd")
    (cut,) = stage_ends(project)
    assert cut[:2] == (None, "budget") and 2.0 <= cut[2] <= 5.01
    (fault,) = [e.body for e in events(project) if e.kind == "fault"]
    assert (fault["kind"], fault["response"]) == ("over_budget", "fail")


def test_a_worker_ended_for_want_of_a_heartbeat_is_replaced_and_the_run_goes_on(project, box):
    box.stale = True
    box.rounds += [cut_short(Ran(137, b"", b"")), commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"
    assert [each[:2] for each in stage_ends(project)] == [(None, "heartbeat"), ("done", None)]
    assert len(box.opened) == 2


def test_a_laptop_that_sleeps_three_times_mid_stage_still_finishes_without_using_the_fresh_worker_restarts(project,
                                                                                                         box):
    box.stale = True                                            # each wake finds the worker ended for want of a beat

    def awake_and_crashes(repo, command):
        box.stale = False
        return crashes()(repo, command)

    box.rounds += [cut_short(Ran(137, b"", b""))] * 3 + [awake_and_crashes, crashes(), commits("thing.py")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("passed", "")
    said = [(e.body["kind"], e.body["response"], e.body.get("allowance")) for e in events(project) if e.kind == "fault"]
    assert said == [("worker_lost", "fresh_worker", "heartbeat")] * 3 + [("worker_crashed", "fresh_worker", None)] * 2


def test_a_laptop_that_sleeps_six_times_stops_the_run_and_it_resumes(project, box):
    from airlock_engine.faults import SLEEPS
    assert SLEEPS == 5
    box.stale = True
    box.rounds += [cut_short(Ran(137, b"", b""))] * 6
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=services(box))
    assert (result, reason.split(":")[0]) == ("stopped", "worker_lost")
    said = [(e.body["response"], e.body.get("allowance")) for e in events(project) if e.kind == "fault"]
    assert said == [("fresh_worker", "heartbeat")] * 5 + [("stop", "heartbeat")]
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", run_id, services=services(box)) == ("passed", "")


def test_a_worker_that_kills_its_sandboxs_supervisor_is_replaced_and_the_spend_is_on_record(project, box, monkeypatch):
    from engine_helpers import ticks_by_hand
    tick = ticks_by_hand(monkeypatch)

    def kills_the_supervisor(repo, command):
        box.no_supervisor = True
        tick()
        box.no_supervisor = False                       # the next sandbox's supervisor runs
        return spends(0.25, lines=2)(repo, command)

    box.rounds += [kills_the_supervisor, commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("passed", "")
    (fault,) = [(e.body["kind"], e.body["response"]) for e in events(project) if e.kind == "fault"]
    assert fault == ("worker_crashed", "fresh_worker")
    assert stage_ends(project)[0][:2] == (None, "supervisor") and len(box.opened) == 2


def meter_key(project, run_id="T-001-1"):
    (key,) = {event.body["meter_key"] for event in events(project, run_id)
              if event.kind == "run_started" and "meter_key" in event.body}
    return key


def metered_lane(project):
    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))


def with_meter(box, meter):
    held = services(box)
    held.meter = meter
    return held


def test_a_metered_lane_starts_nothing_while_the_daily_limit_is_reached_and_says_the_figures(project, box):
    from engine_helpers import FakeMeter
    metered_lane(project)
    meter = FakeMeter()
    meter.today, meter.daily = 41.5, 40.0
    with pytest.raises(control.CannotStart, match=r"daily limit is reached: \$41.50 of \$40.00 today"):
        control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))
    assert not (project / ".airlock" / "ledger.db").exists() and box.opened == []
    meter.daily = 60.0                                        # raised: the same command now runs
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))[1] == "passed"


def test_a_metered_lane_starts_nothing_while_the_meter_is_down(project, box):
    from engine_helpers import FakeMeter
    metered_lane(project)
    meter = FakeMeter()
    meter.down = True
    with pytest.raises(control.CannotStart, match="the meter is not answering"):
        control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))
    assert box.opened == []


def test_a_run_the_daily_limit_stops_is_stopped_not_failed_and_resumes_once_there_is_room(project, box):
    from engine_helpers import FakeMeter
    metered_lane(project)
    meter = FakeMeter()
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": "daily_cap_exceeded"})
    refused = lambda repo, command: (  # noqa: E731
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b""))
    box.rounds += [refused, commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))
    assert (result, reason.split(":")[0]) == ("stopped", "daily_limit")
    assert stage_ends(project)[0][:2] == (None, "denied")
    meter.today, meter.daily = 40.0, 40.0
    with pytest.raises(control.CannotStart, match="daily limit is reached"):
        control.resume(project / "lanes.yaml", run_id, services=with_meter(box, meter))
    meter.today = 0.0                                          # the day has turned
    assert control.resume(project / "lanes.yaml", run_id, services=with_meter(box, meter)) == ("passed", "")
    keys = {opened["meter"]["run_key"] for opened in box.opened}
    assert len(box.opened) == 2 and keys == {meter_key(project, run_id) + ":" + run_id}   # one run, one key


def test_a_run_the_meters_spend_cap_refuses_fails_with_the_meters_code_in_its_reason(project, box):
    from engine_helpers import FakeMeter
    metered_lane(project)
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": "spend_cap_exceeded"})
    refused = lambda repo, command: (  # noqa: E731
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b""))
    box.rounds.append(refused)
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=with_meter(box, FakeMeter()))
    assert (result, reason) == ("failed", "over_budget: refused at the gateway: spend_cap_exceeded")
    assert stage_ends(project, run_id)[0][:2] == (None, "denied")


@pytest.mark.parametrize("code", ["reply_not_countable", "meter_fault"])
def test_a_run_the_meter_cannot_count_is_stopped_with_the_reason_and_no_fresh_worker_is_tried(project, box, code):
    from engine_helpers import FakeMeter
    metered_lane(project)
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": code})
    refused = lambda repo, command: (  # noqa: E731
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b""))
    box.rounds += [refused, commits("thing.py", session="s-2", message="m-2")]
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=with_meter(box, FakeMeter()))
    assert result == "stopped" and reason.startswith(f"meter_fault: refused at the gateway: {code}; ")
    (fault,) = [event.body for event in events(project, run_id) if event.kind == "fault"]
    assert (fault["kind"], fault["response"]) == ("meter_fault", "stop") and f"gateway: {code}" in fault["detail"]
    assert stage_ends(project, run_id)[0][:2] == (None, "denied")
    assert len(box.opened) == 1 and len(box.rounds) == 1        # the second worker was never started


@pytest.mark.parametrize("code", ["server_tool_refused", "path_refused", "body_field_refused", "calls_in_flight"])
def test_a_worker_refused_for_asking_too_much_gets_fresh_workers_then_stops_and_the_code_is_on_record(project, box, code):
    from engine_helpers import FakeMeter
    metered_lane(project)
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": code})
    refused = lambda repo, command: (  # noqa: E731
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b""))
    box.rounds += [refused] * 3
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=with_meter(box, FakeMeter()))
    assert (result, reason) == ("stopped", f"worker_crashed: refused at the gateway: {code}")
    recorded_ = [(e.body["kind"], e.body["response"], e.body["detail"]) for e in events(project, run_id) if e.kind == "fault"]
    assert recorded_ == ([("worker_crashed", "fresh_worker", f"refused at the gateway: {code}")] * 2
                         + [("worker_crashed", "stop", f"refused at the gateway: {code}")])
    assert [each[:2] for each in stage_ends(project, run_id)] == [(None, "denied")] * 3 and len(box.opened) == 3


def test_a_metered_runs_key_is_its_own_even_in_a_project_made_again_with_the_same_run_ids(project, box, tmp_path):
    import shutil
    from engine_helpers import FakeMeter
    metered_lane(project)
    shutil.copytree(project, tmp_path / "pristine", symlinks=True)
    keys = []
    for _ in range(2):
        box.rounds.append(commits("thing.py"))
        box.cards.append(MET)
        assert control.start(project / "lanes.yaml", "toy", services=with_meter(box, FakeMeter()))[:2] == ("T-001-1", "passed")
        keys.append(box.opened[-1]["meter"]["run_key"])
        assert keys[-1] == meter_key(project) + ":T-001-1" and len(meter_key(project)) == 16
        shutil.rmtree(project)
        shutil.copytree(tmp_path / "pristine", project, symlinks=True)    # the same folder, a new ledger
    assert keys[0] != keys[1]


def test_a_run_from_before_meter_keys_is_given_one_when_it_resumes_on_a_metered_lane(project, box):
    from engine_helpers import FakeMeter
    limited = [json.dumps({"type": "result", "is_error": True, "api_error_status": 429}).encode() + b"\n"]
    box.rounds += [lambda repo, command: (limited, Ran(1, b"", b"")), commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "stopped"
    assert box.opened[0]["meter"] is None and "meter_key" not in events(project)[0].body
    metered_lane(project)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=with_meter(box, FakeMeter())) == ("passed", "")
    assert box.opened[1]["meter"]["run_key"] == meter_key(project) + ":T-001-1"


def test_a_run_the_meter_has_stopped_is_not_resumed_until_the_meter_lets_it_go(project, box):
    from engine_helpers import FakeMeter
    metered_lane(project)
    meter = FakeMeter()
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": "reply_not_countable"})
    refused = lambda repo, command: (  # noqa: E731
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b""))
    box.rounds += [refused, commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    run_id, result, _ = control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))
    meter.stopped[f"{meter_key(project)}:{run_id}"] = "reply_not_countable"
    meter.stopped["someone-else:T-001-1"] = "meter_fault"
    with pytest.raises(control.CannotStart) as caught:
        control.resume(project / "lanes.yaml", run_id, services=with_meter(box, meter))
    (problem,) = caught.value.problems
    assert problem.startswith(f"the meter has stopped run {run_id} (reply_not_countable); look at `airlock meter status`")
    assert "launchctl kickstart -k gui/$(id -u)/dev.airlock.meter" in problem and len(box.opened) == 1
    meter.stopped.pop(f"{meter_key(project)}:{run_id}")                 # the meter was restarted
    assert control.resume(project / "lanes.yaml", run_id, services=with_meter(box, meter)) == ("passed", "")


def test_a_meter_quiet_only_when_a_worker_finishes_keeps_its_work_and_the_next_worker_stage_waits_for_it(project, box,
                                                                                                    monkeypatch):
    from engine_helpers import FakeMeter, ticks_by_hand
    tick = ticks_by_hand(monkeypatch)
    metered_lane(project)
    meter = FakeMeter()

    def finishing(repo, command):
        meter.usd = 0.75
        tick()                                          # heard
        done = commits("thing.py", cost=0.10)(repo, command)
        meter.down = True                               # gone when the stage ends, and it stays gone
        return done

    box.rounds += [finishing, commits("more.py", session="s-2", message="m-2", cost=0.20)]
    box.cards += [HALF, MET]
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))
    assert (result, reason.split(":")[0]) == ("stopped", "meter_unreachable")
    ended = [(e.body["stage"], e.body["iteration"], e.body["signal"], e.body["cost_usd"], e.body["output"].get("meter_total"))
             for e in events(project, run_id) if e.kind == "stage_finished" and e.body["stage"] in ("implement", "collect")]
    assert ended[:2] == [("implement", 1, "done", pytest.approx(0.75), "unknown"), ("collect", 1, "new_commit", 0.0, None)]
    assert ended[2:] == [] and len(box.commands) == 1          # the second worker stage stopped before its worker ran
    (fault,) = [e.body for e in events(project, run_id) if e.kind == "fault"]
    assert (fault["stage"], fault["iteration"], fault["kind"]) == ("implement", 2, "meter_unreachable")
    meter.down = False
    assert control.resume(project / "lanes.yaml", run_id, services=with_meter(box, meter)) == ("passed", "")
    assert "thing.py" in box.validated[-1]["files"] and "more.py" in box.validated[-1]["files"]


def test_a_metered_runs_ledger_misses_nothing_the_meter_booked_between_stages_or_across_a_resume(project, box):
    from engine_helpers import FakeMeter
    metered_lane(project)
    meter = FakeMeter()
    validating = box.validate

    def then_a_helper_spends(**given):
        meter.usd += 0.20       # after the first worker stage's last ask, before the second's first
        box.validate = validating
        return validating(**given)

    box.validate = then_a_helper_spends

    def first(repo, command):
        meter.usd = 0.50
        return commits("thing.py", cost=0.10)(repo, command)

    def refused(repo, command):
        meter.usd += 0.10
        said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": "daily_cap_exceeded"})
        return ([json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode()
                 + b"\n"], Ran(1, b"", b""))

    def again(repo, command):
        meter.usd += 0.30
        return commits("more.py", session="s-2", message="m-2", cost=0.02)(repo, command)

    box.rounds += [first, refused, again]
    box.cards += [HALF, MET]
    run_id, result, _ = control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))
    assert result == "stopped"
    meter.usd += 0.15           # booked while the run was stopped: a call still in flight when it ended
    assert control.resume(project / "lanes.yaml", run_id, services=with_meter(box, meter)) == ("passed", "")
    costs = [(e.body["iteration"], e.body["signal"], e.body["cost_usd"])
             for e in events(project, run_id) if e.kind == "stage_finished" and e.body["stage"] == "implement"]
    assert costs == [(1, "done", pytest.approx(0.50)), (2, None, pytest.approx(0.20 + 0.10)),
                     (2, "done", pytest.approx(0.15 + 0.30))]
    total = sum(e.body["cost_usd"] for e in events(project, run_id) if e.kind == "stage_finished")
    assert total == pytest.approx(meter.usd)    # every dollar the meter booked, and none of them twice


def test_an_engine_lane_runs_whatever_the_meter_of_a_metered_lane_beside_it_is_doing(project, box):
    from engine_helpers import FakeMeter
    lane = LANES[LANES.index("  toy:\n"):LANES.index("graphs:")]
    beside = lane.replace("  toy:", "  metered:").replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}")
    (project / "lanes.yaml").write_text(LANES.replace("graphs:", beside + "graphs:"))
    meter = FakeMeter()
    meter.down = True
    meter.today, meter.daily = 50.0, 40.0
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=with_meter(box, meter))[1] == "passed"
    assert meter.asked == 0 and box.opened[0]["meter"] is None
    with pytest.raises(control.CannotStart, match="the meter is not answering"):
        control.start(project / "lanes.yaml", "metered", services=with_meter(box, meter))
    meter.down = False
    with pytest.raises(control.CannotStart, match="daily limit is reached"):
        control.start(project / "lanes.yaml", "metered", services=with_meter(box, meter))
    assert len(box.opened) == 1


def second_ticket(project):
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("T-001", "T-002"))


def test_the_next_ticket_does_not_start_while_the_last_one_s_pull_request_is_open(project, box):
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert caught.value.problems == ["T-001 passed as T-001-1 and its pull request is still open; "
                                     "merge or close it, then run T-002"]
    assert len(box.opened) == 1                       # nothing was started for T-002


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_the_next_ticket_starts_once_the_pull_request_is_merged_or_closed(project, box, state):
    second_ticket(project)
    box.rounds += [commits("thing.py"), commits("other.py")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    reviewed(project / "origin.git", "ticket/T-001-1", state)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[:2] == ("T-002-1", "passed")


def test_the_next_ticket_starts_once_the_ticket_branch_is_merged_into_main_on_a_local_forge(project, box):
    second_ticket(project)
    box.rounds += [commits("thing.py"), commits("other.py")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    origin = project / "origin.git"
    git(origin, "update-ref", "refs/heads/main", git(origin, "rev-parse", "ticket/T-001-1"))   # a fast-forward merge
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[:2] == ("T-002-1", "passed")


def test_a_damaged_local_pull_request_file_starts_nothing(project, box):
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    (project / "origin.git" / "airlock-pull-requests.json").write_text("not json")
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert caught.value.problems == ["whether the pull request of T-001-1 is still open could not be asked "
                                     "(the local pull request file cannot be read); nothing was started"]
    assert len(box.opened) == 1


def test_running_the_same_ticket_again_is_not_held_by_its_own_open_pull_request(project, box):
    box.rounds += [commits("thing.py"), commits("thing.py", "y")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.start(project / "lanes.yaml", "toy", "T-001", services=services(box))[0] == "T-001-2"


def test_a_pull_request_that_cannot_be_asked_about_starts_nothing(project, box):
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))

    class Silent(forge.Local):
        def pr_state(self, name, branch):
            raise forge.Unreachable("gh pr failed: no network\nsecond line")

    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box, Silent(sleep=lambda seconds: None)))
    assert caught.value.problems == ["whether the pull request of T-001-1 is still open could not be asked "
                                     "(gh pr failed: no network); nothing was started"]


def test_a_failed_run_s_ticket_holds_nothing_back(project, box):
    second_ticket(project)
    box.rounds += [commits("thing.py", "a"), commits("thing.py", "b"), commits("thing.py", "c"), commits("other.py")]
    box.cards += [HALF, HALF, HALF, MET]
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "failed"
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[:2] == ("T-002-1", "passed")


class Says(forge.Local):
    """A forge whose answer about a pull request is whatever it is told to give or raise."""

    def __init__(self, answer):
        super().__init__(sleep=lambda seconds: None)
        self.answer = answer
        self.asked = []

    def pr_state(self, name, branch):
        self.asked.append(branch)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_an_answer_about_a_pull_request_that_cannot_be_read_starts_nothing(project, box, monkeypatch):
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    hub = forge.GitHub(sleep=lambda seconds: None)
    monkeypatch.setattr(hub, "_gh", lambda *args: "not json")
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box, hub))
    assert caught.value.problems == ["whether the pull request of T-001-1 is still open could not be asked "
                                     "(gh pr list answered with something that cannot be read); nothing was started"]
    assert len(box.opened) == 1


def test_only_the_first_pull_request_that_cannot_be_asked_about_is_reported(project, box):
    for number in (2, 3, 4):
        (project / "tickets" / f"T-00{number}.md").write_text(TICKET.replace("T-001", f"T-00{number}"))
    box.rounds += [commits("thing.py", str(n)) for n in range(3)]
    box.cards += [MET] * 3
    for _ in range(3):
        merged = Says("merged")
        control.start(project / "lanes.yaml", "toy", services=services(box, merged))
    silent = Says(forge.Unreachable("no network"))
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box, silent))
    assert len(caught.value.problems) == 1 and len(silent.asked) == 1


def test_a_long_error_about_a_pull_request_is_cut_short_in_the_message(project, box):
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box, Says(forge.Unreachable("x" * 1000))))
    assert len(caught.value.problems[0]) < 400


def test_a_second_passed_run_of_a_ticket_with_an_open_pull_request_holds_the_next_ticket_back(project, box):
    second_ticket(project)
    box.rounds += [commits("thing.py"), commits("thing.py", "y")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    control.start(project / "lanes.yaml", "toy", "T-001", services=services(box))
    reviewed(project / "origin.git", "ticket/T-001-1", "merged")
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert caught.value.problems == ["T-001 passed as T-001-2 and its pull request is still open; "
                                     "merge or close it, then run T-002"]


def test_an_open_pull_request_on_another_lane_holds_nothing_back(project, box):
    other = LANES.replace("graphs:\n", "  elsewhere:\n" + LANES.split("  toy:\n")[1].split("graphs:")[0]
                          .replace("tickets:    tickets", "tickets:    tickets2") + "graphs:\n", 1)
    (project / "lanes.yaml").write_text(other)
    (project / "tickets2").mkdir()
    (project / "tickets2" / "T-002.md").write_text(TICKET.replace("T-001", "T-002"))
    box.rounds += [commits("thing.py"), commits("other.py")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.start(project / "lanes.yaml", "elsewhere", services=services(box))[:2] == ("T-002-1", "passed")


def test_a_stopped_run_s_ticket_holds_nothing_back(project, box):
    second_ticket(project)
    box.rounds += [commits("thing.py"), commits("other.py")]
    box.cards += [{"AC-01": "met", "AC-02": "error"}, MET]
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "stopped"
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[:2] == ("T-002-1", "passed")


def test_a_forge_that_is_not_set_up_starts_nothing(project, box):
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    control.start(project / "lanes.yaml", "toy", services=services(box))
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy",
                      services=services(box, Says(Fault("misconfigured", "gh is not installed"))))
    assert caught.value.problems == ["whether the pull request of T-001-1 is still open could not be asked "
                                     "(misconfigured: gh is not installed); nothing was started"]


def test_a_passed_run_with_no_pull_request_holds_nothing_back(project, box):
    second_ticket(project)
    box.rounds += [commits("thing.py"), commits("other.py")]
    box.cards += [MET, MET]
    control.start(project / "lanes.yaml", "toy", services=services(box))
    assert control.start(project / "lanes.yaml", "toy", services=services(box, Says(None)))[:2] == ("T-002-1", "passed")


HANDING = """    - choice: build
      converged: [{stage: deliver}]
      exhausted: [{stage: hand_back}, {fail: attempts_exhausted}]
      stuck:     [{stage: hand_back}, {fail: worker_stuck}]
"""


def test_a_worker_that_stops_committing_is_handed_back_as_a_draft_and_the_run_fails_stuck(project, box):
    (project / "lanes.yaml").write_text(LANES.replace(
        "    - choice: build\n      converged: [{stage: deliver}]\n      exhausted: [{fail: attempts_exhausted}]\n", HANDING))
    box.rounds += [commits("thing.py"), idle(text="I cannot find the fault."), idle(text="Still nothing.")]
    box.cards.append(HALF)
    assert control.start(project / "lanes.yaml", "toy", services=services(box)) == ("T-001-1", "failed", "worker_stuck")
    assert [each[:2] for each in finished(project)][-3:] == [("implement", 3), ("collect", 3), ("hand_back", 0)]
    (made,) = pull_requests(project)
    assert made["draft"] is True and made["title"] == "[not passing] T-001: Write the thing"
    assert "This run did not pass: the worker made no new commit twice running." in made["body"]
    assert "| AC-02 | not met (1 of 1 check fails) |" in made["body"] and "> Still nothing." in made["body"]
    assert "SCN-secret" not in made["body"] and "11.70" not in made["body"]


def test_what_a_run_did_before_feedback_after_its_loop_is_done_again_in_the_new_round():
    from airlock_engine.ledger import Event
    finished_ = lambda seq, stage, iteration, signal: Event(seq, "t", "stage_finished", {
        "stage": stage, "iteration": iteration, "signal": signal, "output": {}})
    log = [finished_(1, "intake", 0, "accepted"), finished_(2, "prepare", 0, "ready"),
           finished_(3, "filter", 1, "passed"), finished_(4, "deliver", 0, "delivered"),
           Event(5, "t", "feedback", {"round": 2, "file": "feedback-2.md", "hash": "sha256:x", "from_iteration": 2}),
           finished_(6, "filter", 2, "passed")]
    assert sorted(control.recorded(log)) == [("filter", 1), ("filter", 2), ("intake", 0), ("prepare", 0)]
    assert ("deliver", 0) in control.recorded(log[:4])


def test_the_waiting_rule_finds_a_runs_pull_request_by_the_branch_it_recorded(project, box):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", '    footprint:  {branch: "feature/{ticket}-{counter}"}\n    budgets:'))
    second_ticket(project)
    box.rounds += [commits("thing.py"), commits("other.py")]
    box.cards += [MET, MET]
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"
    assert git(project / "origin.git", "rev-parse", "--verify", "feature/T-001-1")
    with pytest.raises(control.CannotStart) as caught:
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert caught.value.problems == ["T-001 passed as T-001-1 and its pull request is still open; "
                                     "merge or close it, then run T-002"]
    reviewed(project / "origin.git", "feature/T-001-1", "merged")
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[:2] == ("T-002-1", "passed")
