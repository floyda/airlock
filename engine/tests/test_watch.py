import json
from datetime import timezone

from airlock_engine import watch
from airlock_engine.ledger import Event, Ledger
from engine_helpers import make_context

UTC = timezone.utc


def tool(name, **given):
    return {"type": "assistant", "timestamp": "2026-12-05T10:41:19.000Z",
            "message": {"id": "m", "content": [{"type": "tool_use", "id": "t1", "name": name, "input": given}]}}


def tail(line):
    return line[8:].strip()


def act(obj):
    return watch.action_line(obj, UTC)


def test_a_tool_call_is_shown_by_its_name_and_what_it_was_given():
    assert act(tool("Read", file_path="/sandbox/spec/SPEC.md")) == "10:41:19 > read   /sandbox/spec/SPEC.md"
    assert act(tool("Edit", file_path="/sandbox/repo/src/convert.py")) == "10:41:19 > edit   src/convert.py"
    assert act(tool("Bash", command="sh build.sh\necho done")) == "10:41:19 > bash   sh build.sh"
    assert act(tool("Bash", command="x" * 200)).endswith("x" * 77 + "...")
    assert act(tool("Grep", pattern="rate", path="/sandbox/repo")) == "10:41:19 > grep   rate"
    assert act(tool("TodoWrite", todos=[{"a": 1}])) == "10:41:19 > todowrite"


def test_what_the_worker_says_is_shown_as_its_first_line_only():
    said = {"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "\nDone. All six pass.\nDetails follow."}]}}
    assert act(said) == "         > says   Done. All six pass."


def test_a_tool_that_failed_gets_a_line_and_one_that_worked_does_not():
    def result(is_error):
        return {"type": "user", "timestamp": "2026-12-05T10:41:21Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": is_error, "content": "sh: 1: nope: not found\nmore"}]}}
    assert act(result(True)) == "10:41:21 > failed sh: 1: nope: not found"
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
        assert [tail(line) for line in first] == ["iteration 1  implement (fresh)  started",
                                                                    "> read   /sandbox/spec/SPEC.md"]
        assert follower.poll() == []                       # the half-written line waits
        file.write(json.dumps(tool("Bash", command="sh build.sh")).encode()[40:] + b"\nnot json at all\n")
        file.flush()
        assert [line.split()[1:] for line in follower.poll()] == [[">", "bash", "sh", "build.sh"]]
    with open(trajectory, "ab") as file:
        file.write(json.dumps(tool("Bash", command="git commit -m done")).encode() + b"\n")
    ctx.event("stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "duration_s": 5.0, "cost_usd": 0.1,
                                 "output": {"turns": 3}})
    ctx.event("stage_started", {"stage": "collect", "iteration": 1})
    last = [tail(line) for line in follower.poll()]
    assert last == ["> bash   git commit -m done", "iteration 1  implement  done  5 s  3 turns  $0.10",
                    "iteration 1  collect  started"]
    assert follower.done is False
    ctx.event("graph_result", {"result": "passed", "reason": ""})
    ctx.event("run_closed", {"sandboxes_deleted": []})
    assert [tail(line) for line in follower.poll()] == ["result: passed"] and follower.done is True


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
    assert naps == [0.25, 0.25] and [tail(line) for line in written] == ["prepare  started", "result: passed"]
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
    assert line is not None and line.splitlines() == [line] and line == "         > says   ok"
    for text in ("a\x1b[2Jb\x07\x00c‮d", "x" * 5000):
        line = act(tool("Bash", command=text))
        assert line is not None and len(line) < 120
        assert all(char.isprintable() for char in line)
    hostile = tool("Read\n10:41:07  result: passed" + "n" * 500, file_path="/x")
    line = act(hostile)
    assert line is not None and line.splitlines() == [line] and len(line) < 140
    failed = {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                                         "content": [{"type": "text", "text": "\x1b[31mboom\x1b[0m"}]}]}}
    assert act(failed) == "         > failed  [31mboom [0m"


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
    got = [tail(line) for _ in range(5) for line in follower.poll()]      # a poll reads 1 MiB at most
    assert got[1:] == ["> bash   ls"]


def test_a_graph_result_is_one_short_printable_line():
    line = watch.event_line(ev("graph_result", {"result": "stopped", "reason": "x\n10:41:07  result: passed\x1b[2J" + "y" * 900}), UTC)
    assert line.splitlines() == [line] and line.isprintable() and len(line) < 260
    assert line == "10:41:07  result: stopped: x"
    carriage = watch.event_line(ev("graph_result", {"result": "stopped", "reason": "x\r10:41:07  y"}), UTC)
    assert carriage == "10:41:07  result: stopped: x"


def test_every_field_from_the_ledger_has_a_cap():
    big = "z" * 3000
    for event in (ev("fault", {"stage": "collect", "iteration": 1, "kind": big, "detail": big, "response": big}),
                  ev("repo_refused", {"reason": big}), ev("session_close_failed", {"error": big}),
                  ev("run_started", {"ticket": big, "lane": big}), ev("sandbox_started", {"name": big, "role": big}),
                  ev("stage_started", {"stage": big, "iteration": 1, "mode": big}),
                  ev("stage_finished", {"stage": "deliver", "iteration": 0, "signal": big, "duration_s": 1,
                                        "output": {"url": big}})):
        line = watch.event_line(event, UTC)
        assert len(line) < 520 and line.isprintable(), event.kind
    fault = watch.event_line(ev("fault", {"stage": "c", "iteration": 1, "kind": "k", "detail": big, "response": "stop"}), UTC)
    assert len(fault) < 260


def test_an_action_line_can_never_have_the_shape_of_an_engine_line():
    forged = act(tool("fault in collect:", command="usage_limit: x; stop"))
    assert forged[8:10] == " >" and forged[10] == " "
    for event in (ev("fault", {"stage": "collect", "iteration": 1, "kind": "k", "detail": "d", "response": "stop"}),
                  ev("sandbox_started", {"name": "n", "role": "worker"}), ev("repo_refused", {"reason": "r"}),
                  ev("graph_result", {"result": "passed", "reason": ""}), ev("stage_started", {"stage": "s", "iteration": 0})):
        assert watch.event_line(event, UTC)[8:10] == "  "


def test_a_line_that_nests_too_deep_for_json_is_skipped_not_fatal(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-1.jsonl"})
    (ctx.folder / "trajectory-1.jsonl").write_bytes(b"[" * 200000 + b"\n" + json.dumps(tool("Bash", command="ls")).encode() + b"\n")
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC)
    assert [tail(line) for line in follower.poll()][1:] == ["> bash   ls"]


def test_a_flood_is_read_in_bounded_chunks_and_shown_as_a_count(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-1.jsonl"})
    said = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}}).encode() + b"\n"
    (ctx.folder / "trajectory-1.jsonl").write_bytes(said * 300)
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC)
    lines = follower.poll()
    assert len(lines) == 1 + watch.MAX_ACTIONS + 1 and lines[-1] == " " * 8 + " ~ ... 200 more"
    assert follower.poll() == []
    (ctx.folder / "trajectory-1.jsonl").write_bytes(said * 40000)       # about 3.5 MiB
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC, after=1)
    follower._trajectory = ctx.folder / "trajectory-1.jsonl"
    first = follower.poll()
    shown = int(first[-1].split()[2])
    assert shown + watch.MAX_ACTIONS < 40000 and shown * len(said) <= (1 << 20)
    assert follower.poll() != []                                         # the rest is read on later polls


def test_done_is_true_only_while_the_latest_event_is_the_close(project):
    ctx = make_context(project)
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC)
    ctx.event("graph_result", {"result": "passed", "reason": ""})
    ctx.event("run_closed", {})
    follower.poll()
    assert follower.done is True
    ctx.event("stage_started", {"stage": "prepare", "iteration": 0})
    follower.poll()
    assert follower.done is False


def test_follow_from_past_a_close_ends_at_once(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "prepare", "iteration": 0})
    ctx.event("graph_result", {"result": "passed", "reason": ""})
    ctx.event("run_closed", {})
    got: list[str] = []

    def never(seconds):
        raise AssertionError("it waited")

    watch.follow(ctx.ledger, ctx.run_id, ctx.folder, got.append, sleep=never, zone=UTC, after=3)
    assert got == []


def test_a_shorter_file_is_read_again_from_the_start_and_the_last_line_is_flushed_at_the_close(project):
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-1.jsonl"})
    path = ctx.folder / "trajectory-1.jsonl"
    path.write_text(json.dumps(tool("Bash", command="a" * 60)) + "\n")
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC)
    assert len(follower.poll()) == 2
    path.write_text(json.dumps(tool("Bash", command="b")) + "\n")
    assert [tail(line) for line in follower.poll()] == ["> bash   b"]
    with open(path, "a") as file:
        file.write(json.dumps(tool("Bash", command="last")))              # no newline
    assert follower.poll() == []
    ctx.event("run_closed", {})
    assert [tail(line) for line in follower.poll()] == ["> bash   last"] and follower.done is True


def test_moving_on_from_a_trajectory_not_read_to_its_end_is_marked(project, monkeypatch):
    ctx = make_context(project)
    said = json.dumps(tool("Bash", command="ls")).encode() + b"\n"
    size = len(said)
    monkeypatch.setattr(watch, "MAX_CHUNK", 3 * size)
    for number, lines in ((1, 1), (2, 10), (3, 1)):
        name = f"trajectory-{number}.jsonl"
        ctx.event("stage_started", {"stage": "implement", "iteration": number, "mode": "fresh", "trajectory": name})
        (ctx.folder / name).write_bytes(said * lines)
        ctx.event("stage_finished", {"stage": "implement", "iteration": number, "signal": "done", "duration_s": 1.0,
                                     "output": {}})
    ctx.event("stage_started", {"stage": "collect", "iteration": 3})
    follower = watch.Follower(ctx.ledger, ctx.run_id, ctx.folder, zone=UTC)
    lines = follower.poll()
    notes = [line for line in lines if "not read" in line]
    assert notes == [f"{' ' * 8} ~ trajectory-2.jsonl: {8 * size} bytes not read, its remaining actions are not shown",
                     f"{' ' * 8} ~ trajectory-3.jsonl: {size} bytes not read, its remaining actions are not shown"]
    assert sum("> bash" in line for line in lines) == 3          # one from the first, two from the second


def test_the_view_gives_a_handed_back_run_s_pull_request_address():
    assert lines_for(ev("stage_finished", {"stage": "hand_back", "iteration": 0, "signal": "handed_back", "duration_s": 2.0,
                                           "output": {"url": "https://github.com/o/r/pull/8", "number": 8, "opened": True}})
                     ) == ["10:41:07  hand_back  handed_back  2 s  https://github.com/o/r/pull/8"]


def test_an_action_gives_the_tool_and_what_it_was_given_as_plain_parts():
    made = watch.action(tool("Edit", file_path="/sandbox/repo/src/convert.py"))
    assert made == watch.Action(at="2026-12-05T10:41:19.000Z", tool="edit", text="src/convert.py")
    said = {"type": "assistant", "message": {"content": [{"type": "text", "text": "\nDone.\nMore."}]}}
    assert watch.action(said) == watch.Action(at=None, tool="says", text="Done.")
    failed = {"type": "user", "timestamp": "2026-12-05T10:41:21Z", "message": {"content": [
        {"type": "tool_result", "is_error": True, "content": [{"type": "text", "text": "nope\nmore"}]}]}}
    assert watch.action(failed) == watch.Action(at="2026-12-05T10:41:21Z", tool="failed", text="nope")
    assert watch.action({"type": "system", "subtype": "init"}) is None


def test_an_action_s_text_is_one_plain_capped_line_whatever_the_worker_wrote():
    made = watch.action(tool("Bash", command="\x1b[2Jrm -rf x then\x07" + "y" * 10_000 + "\nsecond line"))
    assert "\x1b" not in made.text and " " not in made.text and "\x07" not in made.text and "\n" not in made.text
    assert len(made.text) <= 80
    assert watch.action(tool("Bash", command="\x1b[31m" + "y" * 10_000)).text.endswith("y" * 70 + "...")
    assert len(watch.action(tool("A" * 500)).tool) <= watch.NAME


def test_an_action_s_time_is_kept_only_when_it_is_a_string():
    odd = tool("Read", file_path="x")
    odd["timestamp"] = {"not": "a time"}
    assert watch.action(odd).at is None


# watch.actions: every block of a message, as the replay page and the live dashboard show it.

def message(role, *blocks, at="2026-12-11T10:00:00Z"):
    return {"type": role, "timestamp": at, "message": {"content": list(blocks)}}


def test_every_block_of_a_message_with_several_is_read_in_order():
    made = watch.actions(message("assistant", {"type": "thinking", "thinking": ""},
                                 {"type": "text", "text": "I will read the spec."},
                                 {"type": "tool_use", "name": "Read", "input": {"file_path": "/sandbox/repo/SPEC.md"}}))
    assert [(each.tool, each.text) for each in made] == [("thinks", ""), ("says", "I will read the spec."),
                                                         ("read", "SPEC.md")]


def test_empty_thinking_is_a_marker_thinking_with_words_keeps_them_and_redacted_thinking_gives_nothing():
    assert [(each.tool, each.text) for each in watch.actions(message("assistant", {"type": "thinking", "thinking": ""}))] \
        == [("thinks", "")]
    assert watch.actions(message("assistant", {"type": "thinking", "thinking": "Maybe the cap is 16."}))[0].text \
        == "Maybe the cap is 16."
    assert watch.actions(message("assistant", {"type": "redacted_thinking", "data": "xyz"})) == []


def test_what_the_worker_says_keeps_its_lines_and_is_cut_at_a_word_past_two_thousand_characters():
    said = "First line.\n\nSecond paragraph " + "word " * 600
    text = watch.actions(message("assistant", {"type": "text", "text": said}))[0].text
    assert text.startswith("First line.\n\nSecond paragraph") and len(text) <= 2000 and text.endswith("…")
    assert text[:-1].endswith("word")


def test_a_tool_call_keeps_its_main_input_whole_up_to_four_hundred_characters():
    script = "cat > a.py <<'EOF'\n" + "x = 1\n" * 30 + "EOF"
    made = watch.actions(message("assistant", {"type": "tool_use", "name": "Bash", "input": {"command": script}}))[0]
    assert (made.tool, made.text) == ("bash", script)
    long = watch.actions(message("assistant", {"type": "tool_use", "name": "Bash",
                                               "input": {"command": "echo " + "y" * 900}}))[0].text
    assert len(long) <= 400 and long.endswith("…")
    for name, given, shown in (("Edit", {"file_path": "/sandbox/repo/src/a.py", "old_string": "S"}, "src/a.py"),
                               ("Write", {"file_path": "/sandbox/repo/b.py", "content": "C"}, "b.py"),
                               ("Grep", {"pattern": "MAX_DEPTH", "path": "src"}, "MAX_DEPTH"),
                               ("Glob", {"pattern": "**/*.py"}, "**/*.py"),
                               ("TodoWrite", {"todos": [{"content": "Read the spec"}, {"content": "Write convert"}]},
                                "1. Read the spec\n2. Write convert")):
        assert watch.actions(message("assistant", {"type": "tool_use", "name": name, "input": given}))[0].text \
            == shown, name


def test_a_result_that_worked_says_ok_and_how_many_lines_and_never_a_word_of_the_output():
    output = "SECRET-OUTPUT-MARKER line\n" * 40
    made = watch.actions(message("user", {"type": "tool_result", "content": output}))
    assert [(each.tool, each.text) for each in made] == [("done", "ok, 40 lines")]
    listed = watch.actions(message("user", {"type": "tool_result", "content": [{"type": "text", "text": "one"}]}))
    assert listed[0].text == "ok, 1 line"
    assert watch.actions(message("user", {"type": "tool_result", "content": ""}))[0].text == "ok, 0 lines"


def test_a_result_that_failed_keeps_up_to_four_hundred_characters_of_its_words():
    made = watch.actions(message("user", {"type": "tool_result", "is_error": True, "content": "no such file\n" * 80}))
    assert made[0].tool == "failed" and made[0].text.startswith("no such file\nno such file") and len(made[0].text) <= 400


def test_the_terminal_view_s_reading_of_a_line_is_unchanged_by_the_page_s():
    line = message("assistant", {"type": "tool_use", "name": "Bash",
                                 "input": {"command": "cd /sandbox/repo; ls\nsecond line"}})
    assert watch.action(line) == watch.Action("2026-12-11T10:00:00Z", "bash", "cd /sandbox/repo; ls")
    assert watch.action_line(line, timezone.utc) == "10:00:00 > bash   cd /sandbox/repo; ls"
    worked = message("user", {"type": "tool_result", "content": "fine"})
    assert watch.action(worked) is None and watch.action_line(worked) is None
    said = message("assistant", {"type": "text", "text": "Line one.\nLine two."})
    assert watch.action_line(said, timezone.utc) == "10:00:00 > says   Line one."
