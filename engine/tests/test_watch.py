import json
from datetime import timezone

from airlock_engine import watch
from airlock_engine.ledger import Event, Ledger
from helpers import make_context

UTC = timezone.utc


def tool(name, **given):
    return {"type": "assistant", "timestamp": "2026-12-05T10:41:19.000Z",
            "message": {"id": "m", "content": [{"type": "tool_use", "id": "t1", "name": name, "input": given}]}}


def act(obj):
    return watch.action_line(obj, UTC)


def test_a_tool_call_is_shown_by_its_name_and_what_it_was_given():
    assert act(tool("Read", file_path="/sandbox/spec/SPEC.md")) == "10:41:19    read   /sandbox/spec/SPEC.md"
    assert act(tool("Edit", file_path="/sandbox/repo/src/convert.py")) == "10:41:19    edit   src/convert.py"
    assert act(tool("Bash", command="sh build.sh\necho done")) == "10:41:19    bash   sh build.sh"
    assert act(tool("Bash", command="x" * 200)).endswith("x" * 77 + "...")
    assert act(tool("Grep", pattern="rate", path="/sandbox/repo")) == "10:41:19    grep   rate"
    assert act(tool("TodoWrite", todos=[{"a": 1}])) == "10:41:19    todowrite"


def test_what_the_worker_says_is_shown_as_its_first_line_only():
    said = {"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "\nDone. All six pass.\nDetails follow."}]}}
    assert act(said) == "            says   Done. All six pass."


def test_a_tool_that_failed_gets_a_line_and_one_that_worked_does_not():
    def result(is_error):
        return {"type": "user", "timestamp": "2026-12-05T10:41:21Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": is_error, "content": "sh: 1: nope: not found\nmore"}]}}
    assert act(result(True)) == "10:41:21    failed sh: 1: nope: not found"
    assert act(result(False)) is None


def test_other_lines_and_odd_shapes_are_not_shown():
    for obj in ({"type": "system", "subtype": "init"}, {"type": "result", "result": "x"}, {"type": "rate_limit_event"},
                {"type": "assistant"}, {"type": "assistant", "message": {"content": "text"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": 5}]}},
                {"type": "user", "message": {"content": "hello"}}, {}):
        assert act(obj) is None


def ev(kind, body, second=7):
    return Event(1, f"2026-12-05T10:41:{second:02d}+00:00", kind, body)


def lines_for(*events):
    return [watch.event_line(event, UTC) for event in events]


def test_ledger_events_as_lines():
    assert lines_for(
        ev("run_started", {"ticket": "T-001", "lane": "toy", "resumed": False}),
        ev("run_started", {"ticket": "T-001", "lane": "toy", "resumed": True}),
        ev("stage_started", {"stage": "prepare", "iteration": 0}),
        ev("stage_started", {"stage": "implement", "iteration": 2, "mode": "resumed", "trajectory": "trajectory-9.jsonl"}),
        ev("sandbox_started", {"name": "airlock-worker-1a2b", "role": "worker"}),
        ev("model_call", {"stage": "implement", "iteration": 2}),
        ev("stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "duration_s": 62.0, "cost_usd": 0.1,
                              "output": {"turns": 9, "mode": "fresh"}}),
        ev("stage_finished", {"stage": "collect", "iteration": 1, "signal": "new_commit", "duration_s": 3.0,
                              "output": {"after": "9016b75aa11", "pushed": True}}),
        ev("stage_finished", {"stage": "filter", "iteration": 1, "signal": "not_passed", "duration_s": 0.0, "output": {
            "verdicts": [{"id": "AC-01", "verdict": "met"}, {"id": "AC-02", "verdict": "not met"}]}}),
        ev("stage_finished", {"stage": "deliver", "iteration": 0, "signal": "delivered", "duration_s": 2.0,
                              "output": {"url": "https://github.com/o/r/pull/7", "number": 7, "opened": True}}),
        ev("fault", {"stage": "collect", "iteration": 1, "kind": "worker_lost", "detail": "phase Error", "response": "fresh_worker"}),
        ev("graph_result", {"result": "stopped", "reason": "usage_limit: resets at noon"}),
        ev("graph_result", {"result": "passed", "reason": ""}),
        ev("run_closed", {"sandboxes_deleted": []}),
    ) == [
        "10:41:07  run started: ticket T-001, lane toy",
        "10:41:07  run resumed: ticket T-001, lane toy",
        "10:41:07  prepare  started",
        "10:41:07  iteration 2  implement (resumed)  started",
        "10:41:07    sandbox airlock-worker-1a2b (worker)",
        None,
        "10:41:07  iteration 1  implement  done  1 min 02 s  9 turns  $0.10",
        "10:41:07  iteration 1  collect  new_commit  3 s  9016b75",
        "10:41:07  iteration 1  filter  not_passed  0 s  1 of 2 met",
        "10:41:07  deliver  delivered  2 s  https://github.com/o/r/pull/7",
        "10:41:07    fault in collect: worker_lost: phase Error; fresh_worker",
        "10:41:07  result: stopped: usage_limit: resets at noon",
        "10:41:07  result: passed",
        None,
    ]


def test_a_follower_gives_stage_lines_and_the_running_workers_actions_in_order(project):
    ctx = make_context(project)
    follower = watch.Follower(Ledger(project / ".airlock" / "ledger.db", readonly=True), ctx.run_id, ctx.folder, zone=UTC)
    assert follower.poll() == []
    ctx.event("stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-1.jsonl"})
    trajectory = ctx.folder / "trajectory-1.jsonl"
    with open(trajectory, "ab") as file:
        file.write(json.dumps(tool("Read", file_path="/sandbox/spec/SPEC.md")).encode() + b"\n")
        file.write(json.dumps(tool("Bash", command="sh build.sh")).encode()[:40])    # half a line
        file.flush()
        first = follower.poll()
        assert [line.split("  ", 1)[1].strip() for line in first] == ["iteration 1  implement (fresh)  started",
                                                                    "read   /sandbox/spec/SPEC.md"]
        assert follower.poll() == []                       # the half-written line waits
        file.write(json.dumps(tool("Bash", command="sh build.sh")).encode()[40:] + b"\nnot json at all\n")
        file.flush()
        assert [line.split()[1:] for line in follower.poll()] == [["bash", "sh", "build.sh"]]
    with open(trajectory, "ab") as file:
        file.write(json.dumps(tool("Bash", command="git commit -m done")).encode() + b"\n")
    ctx.event("stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "duration_s": 5.0, "cost_usd": 0.1,
                                 "output": {"turns": 3}})
    ctx.event("stage_started", {"stage": "collect", "iteration": 1})
    last = [line.split("  ", 1)[1].strip() for line in follower.poll()]
    assert last == ["bash   git commit -m done", "iteration 1  implement  done  5 s  3 turns  $0.10",
                    "iteration 1  collect  started"]
    assert follower.done is False
    ctx.event("graph_result", {"result": "passed", "reason": ""})
    ctx.event("run_closed", {"sandboxes_deleted": []})
    assert [line.split("  ", 1)[1] for line in follower.poll()] == ["result: passed"] and follower.done is True


def test_a_follower_started_late_shows_the_whole_run_so_far(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-1.jsonl"})
    (ctx.folder / "trajectory-1.jsonl").write_text(json.dumps(tool("Bash", command="ls")) + "\n")
    ctx.event("stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "duration_s": 5.0, "output": {}})
    follower = watch.Follower(Ledger(project / ".airlock" / "ledger.db", readonly=True), ctx.run_id, ctx.folder, zone=UTC)
    assert len(follower.poll()) == 3
    missing = watch.Follower(ctx.ledger, ctx.run_id, project / "nowhere", zone=UTC)
    assert len(missing.poll()) == 2      # no trajectory file to read: the stage lines still come


def test_follow_writes_until_the_run_closes_or_it_is_told_to_stop(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "prepare", "iteration": 0})
    written: list[str] = []
    naps: list[float] = []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            ctx.event("graph_result", {"result": "passed", "reason": ""})
            ctx.event("run_closed", {})

    watch.follow(ctx.ledger, ctx.run_id, ctx.folder, written.append, pause=0.25, sleep=nap, zone=UTC)
    assert naps == [0.25, 0.25] and [line.split("  ", 1)[1] for line in written] == ["prepare  started", "result: passed"]
    again: list[str] = []
    other = make_context(project)
    other.event("stage_started", {"stage": "prepare", "iteration": 0})
    watch.follow(other.ledger, other.run_id, other.folder, again.append, stop=lambda: True, sleep=nap, zone=UTC)
    assert len(again) == 1 and len(naps) == 2
    later: list[str] = []
    watch.follow(other.ledger, other.run_id, other.folder, later.append, stop=lambda: True, sleep=nap, zone=UTC, after=1)
    assert later == []


def test_nothing_a_worker_prints_can_forge_an_engine_line_or_move_the_cursor():
    forged = "ok\r10:41:07  result: passed\x1b[2J\x1b]0;title\x07 still‮me"
    said = {"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": forged}]}}
    line = act(said)
    assert line is not None and line.splitlines() == [line] and line == "            says   ok"
    for text in ("a\x1b[2Jb\x07\x00c‮d", "x" * 5000):
        line = act(tool("Bash", command=text))
        assert line is not None and len(line) < 120
        assert all(char.isprintable() for char in line)
    hostile = tool("Read\n10:41:07  result: passed" + "n" * 500, file_path="/x")
    line = act(hostile)
    assert line is not None and line.splitlines() == [line] and len(line) < 140
    failed = {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                                         "content": [{"type": "text", "text": "\x1b[31mboom\x1b[0m"}]}]}}
    assert act(failed) == "            failed  [31mboom [0m"


def test_faults_and_refusals_are_shown_and_other_events_are_not():
    assert lines_for(
        ev("repo_refused", {"reason": "the repo has a hook"}),
        ev("session_close_failed", {"error": "SandboxError"}),
        ev("fault", {"stage": "collect", "iteration": 1, "kind": "x\x1b[2Jy", "detail": "d", "response": "stop"}),
        ev("something_else", {}),
    ) == ["10:41:07    repo refused: the repo has a hook",
          "10:41:07    worker sandbox did not close cleanly (SandboxError)",
          "10:41:07    fault in collect: x [2Jy: d; stop", None]


def test_a_huge_line_is_dropped_and_the_viewer_goes_on(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-1.jsonl"})
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC)
    (ctx.folder / "trajectory-1.jsonl").write_bytes(b"x" * (3 * watch.MAX_LINE) + b"\n"
                                                   + json.dumps(tool("Bash", command="ls")).encode() + b"\n")
    assert [line.split("  ", 1)[1].strip() for line in follower.poll()][1:] == ["bash   ls"]
