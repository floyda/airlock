import itertools
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from airlock_sandbox.openshell import OverLimit, SandboxError
from airlock_sandbox.session import COMMIT_REST, UNFINISHED, Ran

from airlock_engine import forge, lanes
from airlock_engine.context import Context, Services
from airlock_engine.graph import StageNode
from airlock_engine.ledger import Ledger
from airlock_engine.meter import client as meter_client
from airlock_engine.stages import STAGES


LANES = """\
version: 1
lanes:
  toy:
    repo:       {forge: local, name: origin.git, base: main}
    commit:     {name: airlock worker, email: worker@example.invalid}
    spec:       spec
    holdouts:   holdouts
    build:      {command: "sh build.sh", built_dir: out}
    tickets:    tickets
    budgets:    {iterations: 3, ticket_usd: 2.00, stage_minutes: 30}
    graph:      default
graphs:
  default:
    - {stage: intake, stop_on: [refused]}
    - {stage: prepare}
    - loop: build
      max: iterations
      body:
        - {stage: implement, model: test-model, max_turns: 5, session: continue, fresh_after: 2}
        - {stage: collect,  repeat_on: [no_commit]}
        - {stage: validate, repeat_on: [build_failed]}
        - {stage: filter,   stop_on: [untestable]}
      until: {filter: passed}
    - choice: build
      converged: [{stage: deliver}]
      exhausted: [{fail: attempts_exhausted}]
"""

# A GitLab lane whose build loop ends on the project's own pipeline passing (pipelines: gate).
GATE = LANES.replace("{forge: local, name: origin.git, base: main}",
                     "{forge: gitlab, host: gitlab.example.com, name: g/sub/p, base: main, pipelines: gate}").replace(
    "        - {stage: filter,   stop_on: [untestable]}\n      until: {filter: passed}\n",
    "        - {stage: filter,   repeat_on: [not_passed], stop_on: [untestable]}\n"
    "        - {stage: pipeline}\n      until: {pipeline: passed}\n")
assert GATE.count("pipeline") == 3
# The same lane on GitHub: the build loop judges the runs the repository's own push workflows started.
GITHUB_GATE = GATE.replace("{forge: gitlab, host: gitlab.example.com, name: g/sub/p, base: main, pipelines: gate}",
                           "{forge: github, name: o/r, base: main, pipelines: gate}")
assert GITHUB_GATE.count("forge: github") == 1


TICKET = """\
---
id: T-001
title: Write the thing
gate: [AC-01, AC-02]
---
Write the thing described in `spec/SPEC.md`.
"""


def stubs_have_passed(project: Path, holdouts: Path, lane: str = "toy") -> None:
    """Record a passed stubs run on these hidden tests in the project's ledger, as `airlock stubs` would. A test that
    runs the `airlock` command as a process of its own needs it: the conftest fixture that takes stubs as passed
    patches only this process."""
    from airlock_engine import proof
    (project / ".airlock").mkdir(exist_ok=True)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        run_id = ledger.new_run(proof.TICKET, lane, "sha256:" + "0" * 64)
        ledger.add(run_id, proof.EVENT, {"holdouts_hash": proof.holdouts_hash(holdouts), "proved": []})
    finally:
        ledger.close()


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def spec_checkout(spec: Path) -> None:
    """Make the spec folder a git checkout with one commit, as an owner's spec is: feedback on an agreement run
    commits the owner's edit there."""
    git(spec, "init", "-q", "-b", "main")
    git(spec, "config", "user.email", "owner@example.invalid")
    git(spec, "config", "user.name", "owner")
    git(spec, "add", "-A")
    git(spec, "commit", "-q", "-m", "spec")


def edit_spec(spec: Path, line: str = "A rule the readers read the same way.") -> None:
    """The owner's edit to the specification, not yet committed."""
    with (spec / "SPEC.md").open("a") as held:
        held.write(f"\n{line}\n")


def make_context(project: Path, *, sandboxes: object = None) -> Context:
    """A run T-001-1 of the toy lane: a real ledger in project/.airlock, the local forge, and no sleeping."""
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    run_id = ledger.new_run("T-001", "toy", config.graph_hash("toy"))
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    return Context(run_id=run_id, lane=config.lanes["toy"], ticket_path=project / "tickets" / "T-001.md",
                   folder=folder, ledger=ledger,
                   services=Services(sandboxes=sandboxes, forge=forge.Local(sleep=lambda seconds: None)))


def says(*, session="s-1", cost=0.10, turns=3, text="Done.", message="m-1", read=0, write=5000, tools=1) -> list[bytes]:
    """What a worker prints for one run: an init line, one model call with some tool calls, and a result."""
    usage = {"input_tokens": 2, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
             "cache_creation": {"ephemeral_1h_input_tokens": write}, "output_tokens": 16}
    block = {"type": "tool_use", "name": "Bash", "input": {"command": "sh build.sh"}}
    lines = [{"type": "system", "subtype": "init", "session_id": session}]
    lines += [{"type": "assistant", "session_id": session,
               "message": {"id": message, "model": "test-model", "content": [block], "usage": usage}}] * tools
    lines.append({"type": "result", "subtype": "success", "is_error": False, "api_error_status": None,
                  "session_id": session, "num_turns": turns, "total_cost_usd": cost, "result": text,
                  "usage": {"output_tokens": 200}})
    return [json.dumps(each).encode() + b"\n" for each in lines]


# Each fake worker's commit a second after the last: on a fast machine two runs' identical commits would otherwise
# fall in one second and be one commit, which the host's clone already has and a worker may not bring.
STAMPS = itertools.count(1_700_000_000)


def _git(repo: Path, *args: str) -> None:
    stamp = f"@{next(STAMPS)} +0000"
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})


def commits(name: str, content: str = "x", subject: str | None = None, **said):
    """A worker round that commits one file."""
    def act(repo: Path, command: list[str]):
        (repo / name).write_text(content)
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", subject or f"add {name}")
        return says(**said), Ran(0, b"", b"")
    return act


def finds(*findings: dict, raw: bytes | str | None = None, **said):
    """A reviewer's round that writes these findings, or raw as the whole file."""
    def act(repo: Path, command: list[str]):
        data = raw if raw is not None else json.dumps({"findings": list(findings)})
        (repo.parent / f"{repo.name}-out" / "review.json").write_bytes(data if isinstance(data, bytes) else data.encode())
        return says(**said), Ran(0, b"", b"")
    return act


def answers(given: dict[str, bytes | str], **said):
    """A reader's round: it writes each answer to /sandbox/answers/<case id>.json, then prints what a worker does."""
    def act(root: Path, command: list[str]):
        for case, data in given.items():
            (root / "answers" / f"{case}.json").parent.mkdir(parents=True, exist_ok=True)   # a pool: <chunk>/<case>
            (root / "answers" / f"{case}.json").write_bytes(data.encode() if isinstance(data, str) else data)
        return says(**said), Ran(0, b"", b"")
    return act


def answers_each(**said):
    """A reader's round that answers every case it was handed with 1, wherever its cases are (a pool's by chunk): for
    a test about something else, since a reader that writes no answer at all has failed."""
    def act(root: Path, command: list[str]):
        for case in sorted(p for p in (root / "cases").rglob("*") if p.is_file()):
            kept = root / "answers" / f"{case.relative_to(root / 'cases')}.json"
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text("1")
        return says(**said), Ran(0, b"", b"")
    return act


def links_out(*, commit: bool, **said):
    """A worker round that makes a virtualenv in the repo, whose python is a link to an absolute path. It commits
    that link, or else commits thing.py and leaves the virtualenv untracked."""
    def act(repo: Path, command: list[str]):
        (repo / ".venv" / "bin").mkdir(parents=True)
        (repo / ".venv" / "bin" / "python3").symlink_to("/usr/bin/python3")
        if not commit:
            return commits("thing.py", **said)(repo, command)
        _git(repo, "add", ".venv/bin/python3")
        _git(repo, "commit", "-q", "-m", "add a virtualenv")
        return says(**said), Ran(0, b"", b"")
    return act


def idle(**said):
    """A worker round that changes nothing."""
    return lambda repo, command: (says(**said), Ran(0, b"", b""))


def hangs():
    """A worker round ended at its time limit."""
    return lambda repo, command: (says()[:1], Ran(None, b"", b"", timed_out=True))


def once_both_are_open(box, act):
    """A round for the first of two readers that waits for the second one's sandbox, then does what act does. A reader
    that ends the run at once can end it before the other has a sandbox: the other's round would be left for a later
    reader."""
    def waits(root: Path, command: list[str]):
        until = time.monotonic() + 10
        while len(box.opened) < 2:
            assert time.monotonic() < until, "the second reader's sandbox was never opened"
            time.sleep(0.002)
        return act(root, command)
    return waits


def unanswered(session="s-1") -> list[bytes]:
    """What Claude Code prints when the model's host could not be reached: after its own retries, a message it made
    up itself (marked by an error field and its "<synthetic>" model), and a closing line at no cost."""
    lines = [{"type": "system", "subtype": "init", "session_id": session},
             {"type": "assistant", "session_id": session, "error": "unknown",
              "message": {"id": "made-up", "model": "<synthetic>", "role": "assistant",
                          "content": [{"type": "text", "text": "API Error: Connection error."}],
                          "usage": {"input_tokens": 0, "output_tokens": 0}}},
             {"type": "result", "subtype": "success", "is_error": True, "api_error_status": None, "session_id": session,
              "num_turns": 1, "total_cost_usd": 0, "result": "API Error: Connection error.", "usage": {"output_tokens": 0}}]
    return [json.dumps(each).encode() + b"\n" for each in lines]


def declined(session="s-1", *, message="m-1", cost=0.10) -> list[bytes]:
    """What Claude Code 2.1.314 prints for a session whose model declined, cut to the fields that tell: one call that
    was answered, the switch to the fallback model, that model declining too, the message Claude Code makes up, and a
    closing line with no HTTP status. Taken from a run against a stand-in for the model's API."""
    refusal = {"type": "refusal", "category": "cyber", "explanation": "MODEL-WORDS-MARKER"}
    lines = [{"type": "system", "subtype": "model_refusal_fallback", "session_id": session, "direction": "retry",
              "original_model": "test-model", "fallback_model": "other-model", "content": "MODEL-WORDS-MARKER"},
             {"type": "system", "subtype": "model_refusal_no_fallback", "session_id": session,
              "original_model": "other-model", "api_refusal_explanation": "MODEL-WORDS-MARKER"},
             {"type": "assistant", "session_id": session, "error": "invalid_request", "parent_tool_use_id": None,
              "message": {"id": f"{message}-made-up", "model": "<synthetic>", "role": "assistant", "stop_reason": "refusal",
                          "stop_details": refusal, "content": [{"type": "text", "text": "API Error: MODEL-WORDS-MARKER"}],
                          "usage": {"input_tokens": 0, "output_tokens": 0}}},
             {"type": "result", "subtype": "success", "is_error": True, "api_error_status": None, "stop_reason": "refusal",
              "session_id": session, "num_turns": 2, "total_cost_usd": cost, "result": "API Error: MODEL-WORDS-MARKER",
              "terminal_reason": "api_error", "usage": {"output_tokens": 6}}]
    return says(session=session, message=message)[:-1] + [json.dumps(each).encode() + b"\n" for each in lines]


def declined_in_words(session="s-1", *, message="m-1", cost=0.10) -> list[bytes]:
    """What Claude Code prints when the model's safeguards stopped its reply and the fallback model then answered, in
    words of its own, that it will not do it: no refusal in any stop reason, and a closing line like any other. Cut to
    the fields that tell, from a saboteur's real session in the rehearsal of 0.7.0; the words are made up."""
    lines = [{"type": "system", "subtype": "informational", "session_id": session, "content": "MODEL-WORDS-MARKER"},
             {"type": "user", "session_id": session, "isSynthetic": True, "refused_message_id": f"{message}-stopped",
              "message": {"role": "user", "content": [{"type": "text", "text": "MODEL-WORDS-MARKER"}]}},
             {"type": "system", "subtype": "model_refusal_fallback", "session_id": session, "trigger": "refusal",
              "direction": "retry", "original_model": "test-model", "fallback_model": "other-model",
              "content": "MODEL-WORDS-MARKER"}]
    start, end = says(session=session, cost=cost, text="MODEL-WORDS-MARKER", tools=0)
    answer = json.dumps({"type": "assistant", "session_id": session, "parent_tool_use_id": None,
                         "message": {"id": message, "model": "other-model", "role": "assistant", "stop_reason": None,
                                     "content": [{"type": "text", "text": "MODEL-WORDS-MARKER"}],
                                     "usage": {"input_tokens": 2, "output_tokens": 16}}}).encode() + b"\n"
    end = json.dumps(json.loads(end) | {"stop_reason": "end_turn", "safety_stops": 2}).encode() + b"\n"
    return [start, *[json.dumps(each).encode() + b"\n" for each in lines], answer, end]


def declines_in_words(first=None, **said):
    """A round whose safeguards stopped it and whose fallback model declined in words, after what `first` does."""
    def act(repo: Path, command: list[str]):
        if first is not None:
            first(repo, command)
        return declined_in_words(**said), Ran(0, b"", b"")
    return act


def declines(first=None, **said):
    """A round whose model declines, after what `first` does (a commit, some answers) if given."""
    def act(repo: Path, command: list[str]):
        if first is not None:
            first(repo, command)
        return declined(**said), Ran(1, b"", b"")
    return act


def crashes():
    """A worker round that ends without a result line."""
    return lambda repo, command: ([b"not json\n"], Ran(1, b"", b"boom"))


def cut_short(ran: Ran = Ran(1, b"", b"")):
    """A worker round that makes one model call and then ends with no result line."""
    return lambda repo, command: (says()[:2], ran)


def searched(message: str = "m-9", *, reported: int = 2) -> bytes:
    """A line in which the worker calls Claude Code's WebSearch tool, in a call whose usage reports `reported` searches."""
    return json.dumps({"type": "assistant", "message": {
        "id": message, "model": "test-model", "usage": {"input_tokens": 1, "server_tool_use": {"web_search_requests": reported}},
        "content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "q"}}]}}).encode() + b"\n"


class FakeSession:
    def __init__(self, box: "FakeSandboxes", name: str, repo: Path) -> None:
        self.box, self.name, self.repo = box, name, repo
        self.files = repo   # the folder standing for /sandbox, which a file is taken out of
        self.round = None   # a round kept for this session when it was opened

    def run(self, command, *, timeout=3600, on_line=None):
        self.box.commands.append(command)
        self.box.timeouts.append(timeout)
        if self.box.lost:
            raise SandboxError("sandbox is not ready (phase: Error)")
        act, self.round = self.round or self.box.rounds.pop(0), None
        lines, ran = act(self.repo, command)
        for line in lines:
            if self.name in self.box.ended:
                return Ran(-9, b"", b"")        # the session was ended: its output stops there
            on_line(line)
        return ran

    def redact(self, data: bytes) -> bytes:
        return data.replace(self.box.secret.encode(), b"<redacted>") if self.box.secret else data

    def commit_rest(self, *, timeout: int = 60) -> bool:
        """The real session's own script, run on the worker's repo beside the test."""
        assert self.name in self.box.alive and self.name in self.box.ended, "asked of a worker that was not ended, or is gone"
        if self.box.lost:
            raise SandboxError("sandbox is not ready (phase: Error)")
        stamp = f"@{next(STAMPS)} +0000"
        ran = subprocess.run(["sh", "-c", COMMIT_REST, "sh", str(self.repo), UNFINISHED], capture_output=True, text=True,
                             env={**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
        assert ran.stdout.strip() in ("made", "none"), ran
        return ran.stdout.strip() == "made"

    def pull_commits(self, dest: Path, base: str, *, timeout: int = 600):
        """What the real session does: a bundle of HEAD beyond base, made beside the worker's repo with its git."""
        if self.box.lost:
            raise SandboxError("sandbox is not ready (phase: Error)")
        if self.box.refused:
            return self.box.refused
        counted = subprocess.run(["git", "rev-list", "--count", f"{base}..HEAD", "--"], cwd=self.repo,
                                 capture_output=True, text=True)
        if counted.returncode != 0:
            return "the worker's commits could not be bundled"
        if counted.stdout.strip() == "0":
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        _git(self.repo, "bundle", "create", "-q", str(dest), "HEAD", f"^{base}")
        return None

    def scan(self, clone: Path, before: str, after: str):
        return self.box.withheld

    def pull_capped(self, remote: str, dest: Path, *, limit: int) -> None:
        """As the real session's: one regular file from the sandbox, never a link, never more than limit bytes."""
        if self.box.lost:
            raise SandboxError("sandbox is not ready (phase: Error)")
        path = self.files / remote.removeprefix("/sandbox/")
        if path.is_symlink() or not path.is_file():
            raise SandboxError(f"{remote} could not be read as one file")
        data = path.read_bytes()
        if len(data) > limit:
            raise OverLimit(f"more than {limit} bytes")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def beat(self) -> bool | None:
        self.box.beats += 1
        if self.box.lost:
            raise SandboxError("sandbox is not ready (phase: Error)")
        return False if self.box.no_supervisor else None

    def stale(self) -> bool:
        return self.box.stale

    def kill(self) -> None:
        self.box.kill(self.name)

    def end(self, timeout: int = 10) -> None:
        """Ends the local exec and the command in the sandbox, as the real session's end() does. One that comes
        before the run's own process has started cancels nothing (box.end_misses)."""
        if self.box.end_misses:
            self.box.end_misses -= 1
            return
        self.box.ended.append(self.name)

    def state(self) -> str:
        return "phase Error, exit code 143" if self.box.lost else ""

    def close(self) -> None:
        self.box.alive.discard(self.name)


class FakeSandboxes:
    """Stands in for the sandbox package. Worker rounds and validation results are queued by the test."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.rounds: list = []        # one per worker run: a function (repo, command) -> (lines, Ran)
        self.cards: list = []         # one per validation: a criteria mapping, an exit status, or an exception
        self.opened: list[dict] = []
        self.commands: list[list[str]] = []
        self.timeouts: list[int] = []
        self.validated: list[dict] = []
        self.alive: set[str] = set()
        self.most = 0                 # the most readers' and checkers' sandboxes that were open at once
        self.deleted: list[str] = []
        self.stray: list[str] = []      # sandboxes nobody owns
        self.lost = False             # the worker sandbox has died
        self.beats = 0                # heartbeats sent to worker sandboxes
        self.stale = False            # the supervisor in the sandbox ended the worker
        self.killed: list[str] = []   # worker sandboxes deleted under a running worker
        self.withheld: str | None = None   # what the session's scan of the fetched commits finds
        self.refused: str | None = None    # why the session refuses to take the worker's commits out
        self.fail_open = False
        self.secret = ""              # what the worker session redacts, as the real one does the credential
        self.undeletable = 0          # deletes still to fail, as on a gateway that does not answer for a while
        self.no_supervisor = False    # the supervisor in the worker sandbox is not running: beat() says False
        self.ended: list[str] = []    # worker sessions the engine ended (session.end)
        self.kill_timeouts: list[int] = []
        self.end_misses = 0           # session.end() calls still to come before the run's process has started
        self.names_timeouts: list[int | None] = []
        self.joined: list[dict] = []
        self.stub_reports: list = []  # one per stubs check: (exit status, report), or an exception; none: all fail
        self.stubbed: list[dict] = []
        self.traced: list[dict] = []  # what each play for the map was asked
        self.plays = lambda ident: {}   # by hidden test: result, refused, ran (names of marked functions, or None)
        self.trial: dict = {}         # what the trial found, when not that all went well
        self.functions: list[str] = []   # the product's functions, as the trace names them

    def stubs(self, *, holdouts, out, image, test_limit, on_start):
        """As the real one: the harness's stubs report written to out/stubs.json, and its exit status."""
        import yaml
        self.stubbed.append({"holdouts": holdouts, "image": image, "test_limit": test_limit,
                             "files": sorted(p.name for p in (Path(holdouts) / "scenarios").glob("*"))})
        on_start("test", f"airlock-stubs-{len(self.stubbed)}")
        given = self.stub_reports.pop(0) if self.stub_reports else None
        if isinstance(given, BaseException):
            raise given
        if given is None:
            criteria = yaml.safe_load((Path(holdouts) / "airlock.yaml").read_text())["criteria"]
            given = (0, {"stubs": [{"name": "exit-0", "passed": [], "errored": []}], "proved": criteria,
                         "error": False, "ok": True})
        out.mkdir(parents=True, exist_ok=True)
        (out / "stubs.json").write_text(json.dumps(given[1]))
        return given[0]

    def strays(self) -> list[str]:
        return sorted(self.stray)

    def redactor(self, credential):
        """As the real one: the secret, read only when the lane has a credential, taken out of data."""
        secret = self.secret if credential is not None else ""
        return lambda data: data.replace(secret.encode(), b"<redacted>") if secret else data

    def image(self) -> dict:
        return {"name": "airlock-base:test", "id": "sha256:feed", "harness_hash": "sha256:cafe"}

    reader_layer = "airlock-reader:test"   # what the readers start from; None: it is not built

    def reader_image(self, lane):
        """As the real one: the lane's own layer when it names a definition, else airlock's reader layer."""
        from airlock_engine.faults import Fault
        if self.reader_layer is None:
            raise Fault("misconfigured", "the lane: airlock's reader layer: the image is not built")
        agree = getattr(lane, "agree", None)   # a ticket lane has none: its drafter starts from airlock's layer
        return "airlock-layer:readers" if agree is not None and agree.image is not None else self.reader_layer

    def open_worker(self, *, bundle, branch, identity, spec, credential, on_start, meter=None, image=None, packages=()):
        if self.fail_open:
            raise SandboxError("openshell sandbox create failed: no capacity")
        name = f"airlock-worker-{len(self.opened)}"
        on_start(name)
        # What the real sandbox does inside itself: clone the bundle, drop the remote, set the identity.
        repo = self.tmp / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "-b", branch, str(bundle), str(repo)], check=True, capture_output=True)
        for args in (["remote", "remove", "origin"], ["config", "user.name", identity[0]],
                     ["config", "user.email", identity[1]]):
            _git(repo, *args)
        self.opened.append({"name": name, "spec": sorted(p.name for p in spec.iterdir()), "credential": credential,
                            "files": sorted(p.name for p in repo.iterdir()), "branch": branch,
                            "meter": meter, "image": image, "packages": tuple(packages)})
        self.alive.add(name)
        return FakeSession(self, name, repo)

    def open_reader(self, *, spec, cases, answer_format, credential, on_start, meter=None, image=None):
        """What the real reader sandbox holds, as a folder standing for /sandbox: the spec, the cases, the format and
        an empty answers folder. A round's function is handed that folder in place of a repository."""
        if self.fail_open:
            raise SandboxError("openshell sandbox create failed: no capacity")
        name = f"airlock-reader-{len(self.opened)}"
        on_start(name)
        root = self.tmp / name
        root.mkdir(parents=True)
        shutil.copytree(spec, root / "spec")
        shutil.copytree(cases, root / "cases")
        shutil.copyfile(answer_format, root / "answer.schema.json")
        (root / "answers").mkdir()
        self.opened.append({"name": name, "role": "reader", "files": sorted(p.name for p in root.iterdir()),
                            "spec": sorted(p.name for p in spec.iterdir()),
                            "cases": sorted(p.name for p in cases.iterdir()), "credential": credential,
                            "meter": meter, "image": image, "root": root})
        return self._beside(name, root)

    def _beside(self, name: str, root: Path) -> FakeSession:
        """A session that may work beside others: it is given its round as it opens, since sandboxes are opened in
        order and what happens in them is not."""
        self.alive.add(name)
        self.most = max(self.most, len(self.alive))
        made = FakeSession(self, name, root)
        made.round = (self.rounds.pop(0) if self.rounds else None) or self._until_ended(name)
        return made

    def _until_ended(self, name: str):
        """The round of a reader the test gave none, or None: it works until the engine stops it, as it does when the reader
        beside it ends the run."""
        def act(root: Path, command: list[str]):
            until = time.monotonic() + 10
            while name not in self.ended:
                assert time.monotonic() < until, "a reader was started that the test gave no round, and nobody ended it"
                time.sleep(0.002)
            return says()[:1], Ran(-9, b"", b"")
        return act

    def open_checker(self, *, spec, cases, change, credential, on_start, meter=None, image=None, format_change=None,
                     answer_format=None):
        """What the real checker sandbox holds, as a folder standing for /sandbox: the spec, the cases and the change,
        and the change to the answer format with the format when that has changed too.
        A round's function is handed that folder, and writes touched.json in it."""
        if self.fail_open:
            raise SandboxError("openshell sandbox create failed: no capacity")
        name = f"airlock-check-{len(self.opened)}"
        on_start(name)
        root = self.tmp / name
        root.mkdir(parents=True)
        shutil.copytree(spec, root / "spec")
        shutil.copytree(cases, root / "cases")
        shutil.copytree(change, root / "change")
        if format_change is not None:
            shutil.copytree(format_change, root / "format-change")
        if answer_format is not None:
            shutil.copyfile(answer_format, root / "answer.schema.json")
        self.opened.append({"name": name, "role": "checker", "files": sorted(p.name for p in root.iterdir()),
                            "spec": sorted(p.name for p in spec.iterdir()),
                            "cases": sorted(p.name for p in cases.iterdir()), "credential": credential,
                            "meter": meter, "image": image, "root": root})
        return self._beside(name, root)

    def open_writer(self, *, spec, cases, shape, wanted, credential, on_start, meter=None, image=None):
        """What the real case writer's sandbox holds, as a folder standing for /sandbox. A round's function is handed
        that folder, and writes to new/ and written.jsonl in it."""
        if self.fail_open:
            raise SandboxError("openshell sandbox create failed: no capacity")
        name = f"airlock-cases-{len(self.opened)}"
        on_start(name)
        root = self.tmp / name
        root.mkdir(parents=True)
        shutil.copytree(spec, root / "spec")
        shutil.copytree(cases, root / "cases")
        shutil.copyfile(shape, root / "case.schema.json")
        shutil.copyfile(wanted, root / "wanted.json")
        (root / "new").mkdir()
        self.opened.append({"name": name, "role": "writer", "files": sorted(p.name for p in root.iterdir()),
                            "cases": sorted(str(p.relative_to(cases)) for p in cases.rglob("*") if p.is_file()),
                            "wanted": json.loads(wanted.read_text()), "credential": credential,
                            "meter": meter, "image": image, "root": root})
        return self._beside(name, root)

    def open_explainer(self, *, spec, disagreements, answer_format, credential, on_start, meter=None, image=None):
        """What the real explainer sandbox holds, as a folder standing for /sandbox: the spec, the cases that did not
        agree and the format. A round's function is handed that folder, and writes explanation.md in it."""
        if self.fail_open:
            raise SandboxError("openshell sandbox create failed: no capacity")
        name = f"airlock-why-{len(self.opened)}"
        on_start(name)
        root = self.tmp / name
        root.mkdir(parents=True)
        shutil.copytree(spec, root / "spec")
        shutil.copytree(disagreements, root / "disagreements")
        shutil.copyfile(answer_format, root / "answer.schema.json")
        self.opened.append({"name": name, "role": "explainer", "files": sorted(p.name for p in root.iterdir()),
                            "spec": sorted(p.name for p in spec.iterdir()), "credential": credential,
                            "meter": meter, "image": image, "root": root})
        self.alive.add(name)
        return FakeSession(self, name, root)

    def open_reviewer(self, *, bundle, branch, identity, spec, ticket, credential, on_start, meter=None, image=None):
        """A worker's sandbox, with the ticket beside the repository. A round's function is handed the repository, and
        writes ../review.json as the real reviewer writes /sandbox/review.json: `finds` does."""
        session = self.open_worker(bundle=bundle, branch=branch, identity=identity, spec=spec, credential=credential,
                                   on_start=on_start, meter=meter, image=image)
        self.opened[-1].update(role="reviewer", ticket=ticket.read_text(),
                               history=subprocess.run(["git", "log", "--format=%H"], cwd=session.repo, check=True,
                                                      capture_output=True, text=True).stdout.split())
        session.files = self.tmp / f"{session.name}-out"
        session.files.mkdir()
        return session

    def open_drafter(self, *, evidence, credential, on_start, meter=None, image=None):
        """What the real drafter sandbox holds, as a folder standing for /sandbox: the evidence and nothing else. A
        round's function is handed that folder, and writes lessons-draft.md in it."""
        if self.fail_open:
            raise SandboxError("openshell sandbox create failed: no capacity")
        name = f"airlock-draft-{len(self.opened)}"
        on_start(name)
        root = self.tmp / name
        root.mkdir(parents=True)
        shutil.copytree(evidence, root / "evidence")
        self.opened.append({"name": name, "role": "drafter", "files": sorted(p.name for p in root.iterdir()),
                            "credential": credential, "meter": meter, "image": image, "root": root})
        self.alive.add(name)
        return FakeSession(self, name, root)

    def validate(self, *, bundle, build_cmd, built_dir, holdouts, out, label, test_limit, max_mb, on_start,
                 build_image=None, test_image=None, packages=(), build_limit=1800):
        count = len(self.validated)
        # What the build sandbox does inside itself: clone the bundle, without its git data.
        tree = self.tmp / f"build-{count}"
        self.tmp.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "-b", "airlock-build", str(bundle), str(tree)], check=True, capture_output=True)
        self.validated.append({"files": sorted(p.name for p in tree.iterdir() if p.name != ".git"), "label": label,
                               "build_cmd": build_cmd, "built_dir": built_dir, "holdouts": holdouts,
                               "test_limit": test_limit, "max_mb": max_mb, "build_image": build_image,
                               "test_image": test_image, "packages": tuple(packages), "build_limit": build_limit})
        on_start("build", f"airlock-build-{count}")
        out.mkdir(parents=True, exist_ok=True)
        (out / "build.log").write_text("building\ncc: error: no input files\n")
        card = self.cards.pop(0)
        if isinstance(card, BaseException):
            raise card
        on_start("test", f"airlock-test-{count}")
        if isinstance(card, int):
            return card
        (out / "scorecard.json").write_text(json.dumps({"criteria": card, "holdouts_hash": "sha256:abc", "scenarios": [
            {"id": "SCN-secret", "criteria": ["AC-01"], "result": "fail", "step": 2, "reason": "expected 11.70"},
            {"id": "SCN-second", "criteria": ["AC-02"], "result": "pass" if card.get("AC-02") == "met" else "fail",
             "step": None, "reason": None}]}))
        return 0 if all(value == "met" for value in card.values()) else 1

    def trace(self, *, bundle, build_cmd, built_dir, holdouts, out, wanted, tracer, test_limit, max_mb, on_start,
              build_image=None, test_image=None, packages=(), build_limit=1800):
        """Play the hidden tests: what each one ran is what `self.plays` says of its id, or what it raises."""
        asked = json.loads(wanted.read_text())
        self.traced.append({**asked, "bundle": bundle.is_file(), "holdouts": holdouts, "tracer": tracer,
                            "build_cmd": build_cmd, "test_image": test_image})
        on_start("build", f"airlock-build-map-{len(self.traced)}")
        on_start("test", f"airlock-test-map-{len(self.traced)}")
        tests = {}
        for ident in asked["tests"]:
            each = {"result": "pass", "refused": False, "ran": [], **self.plays(ident)}
            if each["ran"] is not None:
                each["ran"] = [asked["places"].index(place) for place in each["ran"] if place in asked["places"]]
            tests[ident] = each
        trial = {"tests": len(asked["trial"]), "changed": 0, "passed": len(asked["trial"]),
                 "traced": len(asked["trial"]), **self.trial} if asked["trial"] else None
        out.mkdir(parents=True, exist_ok=True)
        (out / "trace.json").write_text(json.dumps({"names": self.functions, "tests": tests, "trial": trial}))

    def validate_joint(self, *, parts, holdouts, out, test_image, label, test_limit, on_start):
        self.joined.append({"parts": [(p.name, p.build_cmd, p.built_dir, p.image, p.policy, p.max_mb, p.build_limit)
                                      for p in parts],
                            "bundles": [p.bundle.is_file() for p in parts], "holdouts": holdouts,
                            "test_image": test_image, "label": label, "test_limit": test_limit})
        out.mkdir(parents=True, exist_ok=True)
        card = self.cards.pop(0)
        for index, part in enumerate(parts):
            on_start("build", f"airlock-build-{index}")
            (out / f"build-{part.name}.log").write_text("building\n")
            if isinstance(card, BaseException) and getattr(card, "part", None) == part.name:
                raise card
        if isinstance(card, BaseException):
            raise card
        on_start("test", "airlock-test-0")
        if isinstance(card, int):
            return card
        (out / "scorecard.json").write_text(json.dumps({"criteria": card, "holdouts_hash": "sha256:abc", "scenarios": [
            {"id": "SCN-secret", "criteria": ["AC-01"], "result": "fail", "step": 2, "reason": "expected 11.70"}]}))
        return 0 if all(value == "met" for value in card.values()) else 1

    def delete(self, name: str) -> None:
        self.deleted.append(name)
        self.alive.discard(name)

    def kill(self, name: str, *, timeout: int = 120) -> None:
        """The watchdog's delete of a worker sandbox, bounded by timeout."""
        self.killed.append(name)
        self.kill_timeouts.append(timeout)
        if self.undeletable:
            self.undeletable -= 1             # the delete did not work this time; the sandbox is still listed
            return
        self.alive.discard(name)

    def names(self, *, timeout: int | None = None) -> set[str]:
        self.names_timeouts.append(timeout)
        return set(self.alive)


def ticks_by_hand(monkeypatch):
    """The watchdog ticks once as it starts, as always, and after that only when the test calls what this returns,
    from inside a worker's round: the count of ticks a test makes is exact."""
    from airlock_engine import watchdog
    made: list = []

    class ByHand(watchdog.Watchdog):
        def __init__(self, **given) -> None:
            super().__init__(**given)
            made.append(self)

    monkeypatch.setattr(watchdog, "Watchdog", ByHand)
    monkeypatch.setattr(watchdog, "TICK_S", 3600)
    return lambda: made[-1]._tick()


class FakeMeter:
    """Stands in for the meter's control client."""

    def __init__(self) -> None:
        self.usd = 0.0                 # what the meter has counted for the run, whoever spent it
        self.each: dict[str, float] = {}   # and by sandbox, for those a test gives a figure of their own
        self.today, self.daily = 0.0, None
        self.down = False
        self.asked = 0                 # every ask, answered or not
        self.misses = 0                # asks still to go unanswered, as by a meter that is slow for a moment
        self.beats: list[tuple[str, str]] = []
        self.burn: dict[str, float] = {}   # run key -> dollars an hour over the last two hours
        self.burn_rate: float | None = None
        self.told = False              # whether an engine has been told to tell the owner
        self.stopped: dict[str, str] = {}   # run key -> the reason the meter has stopped that run

    def _up(self) -> None:
        self.asked += 1
        if self.down:
            raise meter_client.MeterDown("ConnectionRefusedError")
        if self.misses:
            self.misses -= 1
            raise meter_client.MeterDown("TimeoutError")

    def status(self) -> dict:
        self._up()
        runs = {key: {"usd": self.usd, "hard_usd": None, "stopped": code} for key, code in self.stopped.items()}
        return {"day": "2026-12-05", "today_usd": self.today, "daily_usd": self.daily, "config_error": False,
                "runs": runs, "by_sandbox": True}

    def total(self, run_key: str, sandbox: str | None = None) -> float:
        self._up()
        return self.usd + sum(self.each.values()) if sandbox is None else self.each.get(sandbox, 0.0)

    def beat(self, sandbox: str, run_key: str) -> None:
        self._up()
        self.beats.append((sandbox, run_key))

    def burning(self) -> dict:
        self._up()
        rate = sum(self.burn.values())
        over, told = self.burn_rate is not None and rate > self.burn_rate, self.told
        self.told = over
        return {"tell": over and not told, "usd_per_hour": rate, "limit": self.burn_rate, "runs": dict(self.burn)}


def drive(ctx, stage: str, iteration: int = 0, **settings):
    """Run one stage the way the runner does: note what it was given, run it, keep its signal and output."""
    node = StageNode(stage, settings)
    ctx.iteration, ctx.seq = iteration, ctx.ledger.next_seq(ctx.run_id)
    given = STAGES[stage].given(ctx, node) if STAGES[stage].given else {}
    ctx.event("stage_started", {"stage": stage, "iteration": iteration, **given})
    signal, output = STAGES[stage].run(ctx, node)
    ctx.event("stage_finished", {"stage": stage, "iteration": iteration, "signal": signal, "output": output,
                                 "duration_s": 1.0, "cost_usd": output.get("cost_usd")})
    ctx.signals[(stage, iteration)], ctx.outputs[(stage, iteration)] = signal, output
    return signal, output


def with_images(project, monkeypatch, *, missing=None):
    """Give the toy lane two image definitions on its base branch and one package host; no image is really built."""
    from airlock_engine import lane_images
    seed = project.parent / "seed"
    (seed / "images").mkdir()
    (seed / "images" / "dev.Dockerfile").write_text("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo dev\n")
    (seed / "images" / "run.Dockerfile").write_text("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "images")
    git(seed, "push", "-q", str(project / "origin.git"), "main")
    text = (project / "lanes.yaml").read_text().replace(
        "    graph:      default\n",
        "    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n"
        "    packages:   [packages.example]\n    graph:      default\n", 1)
    (project / "lanes.yaml").write_text(text)
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: "airlock-layer:dev" if "echo dev" in text else "airlock-layer:run")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: missing)


def committed_on_the_ticket_branch(ctx, files: dict[str, str]) -> str:
    """What a worker's commit looks like to the host: files written on the ticket's branch in the run's clone."""
    prepared = ctx.out("prepare")
    work = ctx.folder / "worker-copy"
    subprocess.run(["git", "clone", "-q", "-b", prepared["branch"], prepared["clone"], str(work)], check=True,
                   capture_output=True)
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text)
    git(work, "add", ".")
    git(work, "-c", "user.name=w", "-c", "user.email=w@example.invalid", "commit", "-q", "-m", "worker")
    git(work, "push", "-q", "origin", f"HEAD:refs/heads/{prepared['branch']}")
    return git(work, "rev-parse", "HEAD")


def renamed_layers(monkeypatch, names: dict[str, str]) -> None:
    """From now on a definition holding a marker (a key) is named so, the first marker that fits; any other keeps its name."""
    from airlock_engine import lane_images
    before = lane_images.layers.tag
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: next(
        (name for marker, name in names.items() if marker in text), None) or before(text, base))


def reviewed(origin: Path, branch: str, state: str) -> None:
    """What a person does to a local pull request: merge it or close it."""
    file = origin / "airlock-pull-requests.json"
    kept = json.loads(file.read_text())
    for each in kept:
        if each["branch"] == branch:
            each["state"] = state
    file.write_text(json.dumps(kept, indent=2))


def _tells_case_apart() -> bool:
    """Whether the temporary folders' file system takes `probe` and `PROBE` for two names."""
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "probe").touch()
        return not (Path(folder) / "PROBE").exists()


# For tests of a path that differs from another only in letter case: real only where that is one folder.
CASELESS = pytest.mark.skipif(_tells_case_apart(), reason="this file system tells letter case apart")


def with_host_images(project, monkeypatch, *, base_arg: str | None = None, missing=None):
    """Give the toy lane two image definitions kept on the host beside the lane file, not in the repository."""
    from airlock_engine import lane_images
    arg = base_arg or "AIRLOCK_BASE"
    (project / "host-images").mkdir()
    (project / "host-images" / "dev.Dockerfile").write_text(f"ARG {arg}\nFROM ${{{arg}}}\nRUN echo dev\n")
    (project / "host-images" / "run.Dockerfile").write_text(f"ARG {arg}\nFROM ${{{arg}}}\n")
    footprint = "{images: host" + (f", base_arg: {base_arg}" if base_arg else "") + "}"
    text = (project / "lanes.yaml").read_text().replace(
        "    graph:      default\n",
        "    images:     {dev: host-images/dev.Dockerfile, run: host-images/run.Dockerfile}\n"
        f"    footprint:  {footprint}\n    graph:      default\n", 1)
    (project / "lanes.yaml").write_text(text)
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: "airlock-layer:dev" if "echo dev" in text else "airlock-layer:run")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: missing)
