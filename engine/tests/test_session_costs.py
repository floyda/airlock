"""Cheaper model sessions: the five-minute cache, readers offered only the tools they use, readers started from a
reader image with a JSON Schema library, and airlock spend showing where the money went."""
import json
from datetime import UTC, date, datetime

import pytest

from airlock_engine import checks, cli, lane_images, lanes, report, worker
from airlock_engine.faults import Fault
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from engine_helpers import answers_each, FakeSandboxes, answers, commits, drive, make_context
from test_agreement_lanes import AGREE, with_agree
from test_read_stage import agreement_context, reads
from test_stages_worker import IMPLEMENT

SID = "aa4d6655-d2b6-47e7-89bf-abb4d2ffe848"
GOOD = "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN true\n"


def line(obj: dict) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def settings_of(argv: list[str]) -> dict:
    return json.loads(argv[argv.index("--settings") + 1])


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


# The command line

def test_every_worker_asks_for_the_five_minute_cache_unless_told_the_hour():
    assert settings_of(worker.command("do it")) == {"promptCacheTtl": "5m"}
    assert settings_of(worker.command("do it", cache="1h")) == {"promptCacheTtl": "1h"}
    with pytest.raises(ValueError):
        worker.command("do it", cache="2h")


def test_a_footprint_lane_s_worker_is_told_both_the_cache_s_life_and_to_add_no_line_of_its_own():
    said = settings_of(worker.command("do it", attribution=False))
    assert said["promptCacheTtl"] == "5m" and said["attribution"] == {"commit": "", "pr": ""}
    assert said["includeCoAuthoredBy"] is False


def test_a_tools_list_is_one_argument_before_the_turned_off_tools_and_a_ticket_worker_gets_none():
    argv = worker.command("read", tools=worker.READER_TOOLS, web_search=False)
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Write,Edit,Glob,Grep"
    assert argv[-len(worker.NO_WEB):] == list(worker.NO_WEB)
    assert "--tools" not in worker.command("build it")


# The stages

def test_a_reader_is_offered_six_tools_and_the_lane_s_cache_life(project, box):
    ctx = agreement_context(project, box)
    box.rounds.append(answers_each())
    reads(ctx)
    (command,) = box.commands
    assert command[command.index("--tools") + 1] == "Bash,Read,Write,Edit,Glob,Grep"
    assert settings_of(command)["promptCacheTtl"] == "5m"


def test_a_lane_that_keeps_the_hour_passes_it_to_its_readers(project, box):
    ctx = agreement_context(project, box, text=AGREE + "    cache: 1h\n")
    box.rounds.append(answers_each())
    reads(ctx)
    assert settings_of(box.commands[0])["promptCacheTtl"] == "1h"


def test_an_implement_stage_passes_no_tools_list_and_never_starts_from_the_reader_image(project, box):
    ctx = make_context(project, sandboxes=box)
    drive(ctx, "intake")
    drive(ctx, "prepare")
    box.rounds.append(commits("a.txt"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    (command,) = box.commands
    assert "--tools" not in command and settings_of(command)["promptCacheTtl"] == "5m"
    assert box.opened[0]["image"] in (None, ctx.base_image)


def test_a_reader_starts_from_airlock_s_reader_layer_or_the_lane_s_own_layer_on_it(project, box):
    ctx = agreement_context(project, box)
    box.rounds.append(answers_each())
    reads(ctx)
    assert box.opened[-1]["image"] == "airlock-reader:test"
    (project / "readers.Dockerfile").write_text(GOOD)
    ctx = agreement_context(project, box, text=AGREE.replace("      readers:", "      image:   readers.Dockerfile\n"
                                                                              "      readers:"))
    box.rounds.append(answers_each())
    reads(ctx)
    assert box.opened[-1]["image"] == "airlock-layer:readers"


def test_a_reader_whose_image_is_not_built_stops_as_misconfigured_and_opens_nothing(project, box):
    ctx = agreement_context(project, box)
    box.reader_layer = None
    with pytest.raises(Fault) as stopped:
        reads(ctx)
    assert stopped.value.kind == "misconfigured" and box.opened == []


# The lane file

def test_a_cache_life_other_than_5m_or_1h_is_refused_for_both_kinds_of_lane(project):
    with pytest.raises(lanes.LaneError) as refused:
        with_agree(project, AGREE + "    cache: 2h\n")
    assert any(each.startswith("lanes.agree-tests.cache:") for each in refused.value.problems)
    text = (project / "lanes.yaml").read_text().replace("    cache: 2h\n", "").replace(
        "    graph:      default\n", "    graph:      default\n    cache:      2h\n", 1)
    (project / "lanes.yaml").write_text(text)
    with pytest.raises(lanes.LaneError) as refused:
        lanes.load(project / "lanes.yaml")
    assert any(each.startswith("lanes.toy.cache:") for each in refused.value.problems)


def test_a_lane_s_reader_image_is_a_host_path_beside_the_lane_file_and_may_not_sit_in_its_spec(project):
    config = with_agree(project, AGREE.replace("      readers:", "      image:   spec/readers.Dockerfile\n      readers:"))
    lane = config.agree["agree-tests"]
    assert lane.agree.image == project.resolve() / "spec" / "readers.Dockerfile"
    found = lanes.problems(config)
    assert f"lane agree-tests: agree.image is not a file: {lane.agree.image}" in found
    assert "lane agree-tests: agree.image is inside the lane's spec folder" in found


def test_check_reports_a_reader_image_that_does_not_start_from_the_reader_layer_s_build_argument(project):
    (project / "readers.Dockerfile").write_text("FROM ubuntu:24.04\nRUN true\n")
    config = with_agree(project, AGREE.replace("      readers:", "      image:   readers.Dockerfile\n      readers:"))
    _, found = lane_images.readers("lane agree-tests", config.agree["agree-tests"].agree.image)
    assert found == [f"lane agree-tests: agree.image: {project.resolve() / 'readers.Dockerfile'}: must begin with "
                     "`ARG AIRLOCK_BASE`, with no default"]
    assert found[0] in checks.problems(project / "lanes.yaml", files=lambda repo, path: None)


def test_check_reports_a_reader_image_not_built_and_airlock_s_reader_layer_missing(project, monkeypatch):
    (project / "readers.Dockerfile").write_text(GOOD)
    config = with_agree(project, AGREE.replace("      readers:", "      image:   readers.Dockerfile\n      readers:"))
    definition = config.agree["agree-tests"].agree.image
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None, repo="airlock-layer": "airlock-layer:own")
    monkeypatch.setattr(lane_images.layers, "missing",
                        lambda name: None if name == "airlock-reader:test" else f"the image {name} is not built")
    assert lane_images.readers("lane agree-tests", definition)[1] == [
        f"lane agree-tests: agree.image: the image airlock-layer:own is not built for {definition}; run `airlock images --lane NAME`"]
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: f"the image {name} is not built")
    assert lane_images.readers("lane agree-tests", None)[1] == [
        "lane agree-tests: airlock's reader layer: the image airlock-reader:test is not built; build the base image "
        "again with `airlock-sandbox build-image`, which builds the reader layer on it"]


def test_airlock_images_builds_an_agreement_lane_s_own_reader_layer_on_airlock_s(project, monkeypatch, capsys):
    (project / "readers.Dockerfile").write_text(GOOD)
    with_agree(project, AGREE.replace("      readers:", "      image:   readers.Dockerfile\n      readers:"))
    built = []
    monkeypatch.setattr(cli.layers, "build", lambda text, base=None, arg="AIRLOCK_BASE":
                        built.append((text, base)) or "airlock-layer:own")
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "agree-tests"]) == 0
    assert built == [(GOOD, "airlock-reader:test")]
    assert capsys.readouterr().out == "readers: airlock-layer:own\n"


# What the worker's output says of its session

def test_a_tool_result_marked_as_an_error_and_a_call_to_an_unknown_tool_are_counted_in_session_finished(tmp_path):
    use = lambda ident, name: {"type": "tool_use", "id": ident, "name": name, "input": {}}   # noqa: E731
    result = lambda ident, error: {"type": "tool_result", "tool_use_id": ident, "is_error": error,  # noqa: E731
                                   "content": "ModuleNotFoundError: SECRET-WORDS"}
    usage = {"input_tokens": 2, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 5, "output_tokens": 7}
    lines = [
        line({"type": "system", "subtype": "init", "session_id": SID, "tools": ["Bash", "Read", "Write"]}),
        line({"type": "assistant", "session_id": SID, "message": {
            "id": "m-1", "model": "claude-sonnet-5-5", "usage": usage,
            "content": [use("t-1", "Bash"), use("t-2", "bash"), use("t-3", "Read")]}}),
        line({"type": "user", "session_id": SID, "message": {"role": "user", "content": [
            result("t-1", True), result("t-2", True), result("t-3", False)]}}),
        line({"type": "result", "session_id": SID, "num_turns": 2, "duration_api_ms": 4100, "total_cost_usd": 0.02,
              "usage": {"output_tokens": 900}}),
    ]
    calls: list[dict] = []
    reader = worker.Reader(tmp_path / "t.jsonl", calls.append, stage="read-1")
    for each in lines:
        reader.feed(each)
    reader.close()
    assert calls[0]["output"] == 7
    said = reader.finished()
    assert said == {"session": SID, "result": True, "num_turns": 2, "api_ms": 4100, "cost_usd": 0.02, "output": 900,
                    "calls": 1, "tool_calls": 3, "tools": {"Bash": 1, "Read": 1, "bash": 1},
                    "tool_errors": {"Bash": 1, "bash": 1}, "unknown_tools": 1, "reminder": False}
    assert "SECRET-WORDS" not in json.dumps(said)


def test_a_reader_stage_records_session_finished_before_it_finishes(project, box):
    ctx = agreement_context(project, box)
    box.rounds.append(answers_each())
    reads(ctx)
    events = ctx.ledger.events(ctx.run_id)
    kinds = [event.kind for event in events]
    assert kinds.index("session_finished") < kinds.index("stage_finished")
    (finished,) = [event.body for event in events if event.kind == "session_finished"]
    assert finished["stage"] == "read-1" and finished["output"] == 200 and finished["tools"] == {"Bash": 1}


def test_a_session_that_set_a_reminder_has_its_turns_counted_from_its_tool_calls(project, box):
    """Claude Code's num_turns starts again from a reminder: 2 turns for 4 calls here. The report shows 4."""
    ctx = make_context(project, sandboxes=box)
    drive(ctx, "intake")
    drive(ctx, "prepare")

    def act(repo, command):
        from engine_helpers import Ran, _git
        (repo / "a.txt").write_text("x")
        _git(repo, "add", "a.txt")
        _git(repo, "commit", "-q", "-m", "add a")
        usage = {"input_tokens": 2, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 10,
                 "output_tokens": 3}
        made = [line({"type": "system", "subtype": "init", "session_id": SID})]
        for n, name in enumerate(["Bash", "ScheduleWakeup", "Bash", "Bash"]):
            made.append(line({"type": "assistant", "session_id": SID, "message": {
                "id": f"m-{n}", "model": "test-model", "usage": usage,
                "content": [{"type": "tool_use", "id": f"t-{n}", "name": name, "input": {}}]}}))
        made.append(line({"type": "result", "session_id": SID, "num_turns": 2, "total_cost_usd": 0.01,
                          "result": "Done.", "usage": {"output_tokens": 40}}))
        return made, Ran(0, b"", b"")

    box.rounds.append(act)
    drive(ctx, "implement", 1, **IMPLEMENT)
    events = ctx.ledger.events(ctx.run_id)
    (finished,) = [event.body for event in events if event.kind == "session_finished"]
    assert finished["reminder"] is True and finished["num_turns"] == 2 and finished["tool_calls"] == 4
    (row,) = [each for each in summarise(events).rows if each.stage == "implement"]
    assert row.turns == 4


# airlock spend

def spend_ledger(project) -> Ledger:
    """One day of two stages: a Sonnet reader whose writes were all for an hour, an Opus reader whose writes were all
    for five minutes, each with one session and its closing line."""
    (project / ".airlock").mkdir(exist_ok=True)
    ledger = Ledger(project / ".airlock" / "ledger.db", now=lambda: datetime(2026, 12, 13, 12, tzinfo=UTC))
    run_id = ledger.new_run("chunk-01", "agree-tests", "sha256:00")
    for stage, model, hour, session in (("read-1", "claude-sonnet-5-5", 1_000_000, "s-1"),
                                        ("read-2", "claude-opus-5-5", 0, "s-2")):
        ledger.add(run_id, "stage_started", {"stage": stage, "iteration": 1})
        ledger.add(run_id, "model_call", {"stage": stage, "iteration": 1, "session": session, "model": model,
                                          "input": 0, "cache_read": 3_000_000, "cache_write": 1_000_000,
                                          "cache_write_1h": hour, "output": 5})
        ledger.add(run_id, "session_finished", {"stage": stage, "iteration": 1, "session": session,
                                                "output": 100_000, "tool_calls": 10, "unknown_tools": 1,
                                                "tool_errors": {"Bash": 2}, "reminder": False})
        ledger.add(run_id, "stage_finished", {"stage": stage, "iteration": 1, "signal": "done", "cost_usd": 1.0,
                                              "output": {"output_tokens": 100_000}})
    return ledger


def test_spend_breaks_the_last_7_days_down_by_stage_and_model_with_the_right_shares(project):
    ledger = spend_ledger(project)
    try:
        rows = {each["stage"]: each for each in report.breakdown(ledger, today=date(2026, 12, 13))}
        text = report.spend_text(lanes.load(project / "lanes.yaml"), ledger, today=date(2026, 12, 13))
        later = report.breakdown(ledger, today=date(2026, 12, 20))
    finally:
        ledger.close()
    sonnet, opus = rows["read-1"], rows["read-2"]
    # Sonnet: reads 3M at $0.10, writes 1M for an hour at $4, output 100k at $10: $0.30 + $4.00 + $1.00 = $5.30.
    assert sonnet["cost_usd"] == pytest.approx(5.30) and sonnet["writes_share"] == pytest.approx(4.00 / 5.30)
    assert sonnet["hour_share"] == 1.0 and sonnet["hit"] == pytest.approx(0.75) and sonnet["output"] == 100_000
    # Opus: reads 3M at $0.20, writes 1M for five minutes at $5, output 100k at $20: $0.60 + $5.00 + $2.00 = $7.60.
    assert opus["cost_usd"] == pytest.approx(7.60) and opus["writes_share"] == pytest.approx(5.00 / 7.60)
    assert opus["hour_share"] == 0.0
    assert (sonnet["sessions"], sonnet["tool_calls"], sonnet["failed"], sonnet["unknown"]) == (1, 10, 2, 1)
    lines = text.splitlines()
    head = lines.index(next(each for each in lines if each.startswith("stage ")))
    assert lines[head + 1].split()[:7] == ["read-2", "claude-opus-5-5", "1", "$7.60", "75%", "66%", "0%"]
    assert lines[head + 2].split()[:7] == ["read-1", "claude-sonnet-5-5", "1", "$5.30", "75%", "75%", "100%"]
    assert later == []   # a week later, nothing of that day is counted


def test_a_stage_recorded_before_session_finished_existed_gives_its_own_output_tokens(project):
    (project / ".airlock").mkdir(exist_ok=True)
    ledger = Ledger(project / ".airlock" / "ledger.db", now=lambda: datetime(2026, 12, 13, 12, tzinfo=UTC))
    run_id = ledger.new_run("T-001", "toy", "sha256:00")
    ledger.add(run_id, "stage_started", {"stage": "implement", "iteration": 1})
    ledger.add(run_id, "model_call", {"stage": "implement", "iteration": 1, "session": "s", "model": "claude-sonnet-5-5",
                                      "input": 10, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0})
    ledger.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done",
                                          "output": {"output_tokens": 1234}})
    try:
        (row,) = report.breakdown(ledger, today=date(2026, 12, 13))
    finally:
        ledger.close()
    assert row["output"] == 1234 and row["sessions"] == 1 and row["tool_calls"] == 0
