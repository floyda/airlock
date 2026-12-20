"""The read stage: one reader, in a fresh sandbox holding the spec, a chunk's cases and the answer format, writes one
answer for each case. Its answers come out one capped file at a time; the ledger holds counts, never a case."""
import json
import os

import pytest

from airlock_engine import crossing, forge, lanes, worker
from airlock_engine.context import Context, Services
from airlock_engine.faults import Fault
from airlock_engine.graph import StageNode
from airlock_engine.ledger import Ledger
from airlock_engine.stages import read
from engine_helpers import answers_each, FakeMeter, FakeSandboxes, Ran, answers, says, unanswered
from test_agreement_lanes import AGREE, with_agree

CASE = "CASE-INPUT-MARKER-7f3a"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def agreement_context(project, box, text: str = AGREE, cases: int = 2) -> Context:
    with_agree(project, text)
    for n in range(1, cases + 1):
        (project / "cases" / "chunk-01" / f"case-{n}").write_text(f"{CASE} number {n}\n")
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    run_id = ledger.new_run("chunk-01", "agree-tests", config.agree_hash("agree-tests"))
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    return Context(run_id=run_id, lane=config.agree["agree-tests"], ticket_path=project / "cases" / "chunk-01",
                   folder=folder, ledger=ledger, services=Services(sandboxes=box, forge=forge.Local()))


@pytest.fixture
def ctx(project, box):
    return agreement_context(project, box)


def reads(ctx, reader: int = 1, iteration: int = 1):
    node = StageNode(f"read-{reader}", {"reader": reader})
    ctx.iteration, ctx.seq = iteration, ctx.ledger.next_seq(ctx.run_id)
    ctx.event("stage_started", {"stage": node.stage, "iteration": iteration})
    signal, output = read.run(ctx, node)
    ctx.event("stage_finished", {"stage": node.stage, "iteration": iteration, "signal": signal, "output": output,
                                 "duration_s": 1.0, "cost_usd": output.get("cost_usd")})
    return signal, output


def ledger_text(ctx) -> str:
    return json.dumps([event.body for event in ctx.ledger.events(ctx.run_id)])


def test_a_reader_s_sandbox_holds_the_spec_the_cases_and_the_format_and_nothing_else(ctx, box, project):
    box.rounds.append(answers({"case-1": "1", "case-2": "2"}))
    signal, output = reads(ctx)
    (opened,) = box.opened
    assert signal == "done" and opened["role"] == "reader"
    assert opened["files"] == ["answer.schema.json", "answers", "cases", "spec"]
    assert opened["cases"] == ["case-1", "case-2"] and opened["spec"] == ["SPEC.md"]
    assert opened["credential"] == ctx.lane.credential and opened["meter"] is None
    assert ctx.session is None and opened["name"] not in box.alive   # the sandbox is closed when the stage ends


def test_a_reader_s_command_has_web_search_and_web_fetch_off_and_names_its_model(ctx, box):
    box.rounds.append(answers_each())
    reads(ctx, reader=2)
    (command,) = box.commands
    assert command[-len(worker.NO_WEB):] == list(worker.NO_WEB)
    assert command[command.index("--model") + 1] == "claude-opus-5-5"


def test_the_reader_prompt_is_fixed_and_round_two_adds_only_the_fixed_sentence(ctx, box):
    ctx.feedback = ((2, "FEEDBACK-MARKER: case-2 is wrong"),)
    box.rounds += [answers_each(), answers_each()]
    reads(ctx)
    ctx.rounds = [1, 2]
    reads(ctx, iteration=2)
    first, second = (command[command.index("-p") + 1] for command in box.commands)
    assert first == crossing.reader_prompt(1) and second == crossing.reader_prompt(2)
    assert crossing.SPEC_CHANGED_FOR_READERS not in first and crossing.SPEC_CHANGED_FOR_READERS in second
    for prompt in (first, second):
        assert "@" not in prompt.replace("@example", "") and "FEEDBACK-MARKER" not in prompt and "case-2" not in prompt
        assert CASE not in prompt


def test_no_case_id_input_or_answer_reaches_the_ledger(ctx, box):
    box.rounds.append(answers({"case-1": '{"answer": "ANSWER-MARKER"}', "case-2": "2"}))
    signal, output = reads(ctx)
    text = ledger_text(ctx)
    for word in (CASE, "ANSWER-MARKER", "case-1", "case-2"):
        assert word not in text
    assert {key: output[key] for key in ("reader", "cases", "taken", "missing", "too_large")} == {
        "reader": 1, "cases": 2, "taken": 2, "missing": 0, "too_large": 0}


def test_answers_are_kept_on_the_host_as_the_bytes_the_reader_wrote(ctx, box):
    box.rounds.append(answers({"case-1": '{"a": 1}', "case-2": "2"}))
    _, output = reads(ctx)
    kept = ctx.folder / output["answers_dir"]
    assert (kept / "case-1.json").read_bytes() == b'{"a": 1}' and (kept / "case-2.json").read_bytes() == b"2"


def test_a_missing_answer_a_link_a_pipe_or_one_over_the_limit_is_counted_and_not_taken(project, box):
    ctx = agreement_context(project, box, cases=5)

    def strange(root, command):
        folder = root / "answers"
        (folder / "case-1.json").write_text("1")
        os.symlink(root / "spec" / "SPEC.md", folder / "case-2.json")
        os.mkfifo(folder / "case-3.json")
        (folder / "case-4.json").write_bytes(b"1" * (64 * 1024 + 1))
        return says(), worker_ran()

    box.rounds.append(strange)
    _, output = reads(ctx)
    assert (output["taken"], output["missing"], output["too_large"]) == (1, 3, 1)
    kept = ctx.folder / output["answers_dir"]
    assert sorted(p.name for p in kept.iterdir()) == ["case-1.json"]
    assert json.loads((ctx.folder / output["taken_file"]).read_text()) == {
        "case-1": "taken", "case-2": "missing", "case-3": "missing", "case-4": "too_large", "case-5": "missing"}


def worker_ran():
    from airlock_sandbox.session import Ran
    return Ran(0, b"", b"")


def test_the_spec_and_the_chunk_a_reader_was_given_are_recorded_by_hash(project, box):
    ctx = agreement_context(project, box)
    box.rounds += [answers_each(), answers_each()]
    _, before = reads(ctx)
    (project / "cases" / "chunk-01" / "case-2").write_text("changed\n")
    _, after = reads(ctx, reader=2)
    assert before["spec_hash"] == after["spec_hash"] and before["spec_hash"].startswith("sha256:")
    assert before["chunk_hash"] != after["chunk_hash"] and before["chunk_hash"].startswith("sha256:")
    assert "spec_commit" in before


def test_a_format_over_its_size_stops_the_stage_as_misconfigured_and_opens_nothing(ctx, box, project):
    (project / "cases" / "answer.schema.json").write_text(" " * (1024 * 1024 + 1))
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert caught.value.kind == "misconfigured" and "the format is over 1 MB" in caught.value.detail
    assert box.opened == []


def test_a_chunk_that_cannot_be_handed_over_stops_the_stage_as_misconfigured(ctx, box, project):
    os.symlink(project / "spec" / "SPEC.md", project / "cases" / "chunk-01" / "linked")
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert caught.value.kind == "misconfigured" and "a case is a link" in caught.value.detail and box.opened == []
    assert "linked" not in caught.value.detail   # a fault's detail is kept in the ledger, which never holds a case id


def test_a_case_that_changes_size_after_the_check_is_refused_without_its_name(ctx, box, project, monkeypatch):
    from airlock_engine import agreement_files
    real = agreement_files.case_files
    monkeypatch.setattr(read.agreement_files, "case_files", lambda cases, chunk, *limit: real(cases, chunk))
    (project / "cases" / "chunk-01" / "case-2").write_bytes(b"x")
    listed = real(project / "cases", "chunk-01")
    monkeypatch.setattr(read.agreement_files, "case_files", lambda cases, chunk, *limit: listed)
    (project / "cases" / "chunk-01" / "case-2").write_bytes(b"x" * (64 * 1024 + 1))
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert "case-2" not in caught.value.detail and "a case is over 64 KB" in caught.value.detail


def max_turns(command) -> int:
    return int(command[command.index("--max-turns") + 1])


def test_a_reader_is_given_one_more_turn_for_each_32_kb_of_cases_it_is_handed(project, box):
    text = AGREE.replace("      answers: answers\n", "      answers: answers\n      case_kb: 128\n")
    ctx = agreement_context(project, box, text)
    box.rounds.append(answers_each())
    reads(ctx)
    assert max_turns(box.commands[-1]) == 60 + 2 * 2   # two small cases: no more turns than before
    (project / "cases" / "chunk-01" / "case-2").write_bytes(b"x" * (128 * 1024))
    box.rounds.append(answers_each())
    reads(ctx)
    assert max_turns(box.commands[-1]) == 60 + 2 * 2 + 4
    assert read.turns(2, 128 * 1024) == 68


def test_a_case_of_128_kb_is_handed_to_a_reader_when_the_lane_sets_case_kb_to_128(project, box):
    text = AGREE.replace("      answers: answers\n", "      answers: answers\n      case_kb: 128\n")
    ctx = agreement_context(project, box, text)
    (project / "cases" / "chunk-01" / "case-2").write_bytes(b"x" * (128 * 1024))
    box.rounds.append(answers({"case-1": "1", "case-2": "2"}))
    signal, _ = reads(ctx)
    assert signal == "done" and box.opened[0]["cases"] == ["case-1", "case-2"]


def test_a_reader_s_cost_is_what_claude_code_reports_and_its_calls_are_recorded(ctx, box):
    box.rounds.append(answers_each(cost=0.37))
    _, output = reads(ctx)
    assert output["cost_usd"] == 0.37
    calls = [event.body for event in ctx.ledger.events(ctx.run_id) if event.kind == "model_call"]
    assert calls and calls[0]["stage"] == "read-1"


def test_a_sandbox_lost_while_the_answers_are_taken_is_worker_lost(ctx, box):
    def then_lost(root, command):
        box.lost = True
        return says(), worker_ran()

    box.rounds.append(then_lost)
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert caught.value.kind in ("worker_lost", "worker_crashed")


METERED = AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}")


def test_a_metered_reader_s_sandbox_is_named_to_the_meter_before_it_exists_and_carries_the_hard_cap(project, box):
    ctx = agreement_context(project, box, METERED)
    ctx.services.meter = meter = FakeMeter()
    ctx.meter_key = "k1"
    box.rounds.append(answers_each())
    reads(ctx)
    (opened,) = box.opened
    assert meter.beats[0] == (opened["name"], "k1:" + ctx.run_id)
    assert opened["meter"] == {"run_key": "k1:" + ctx.run_id, "hard_usd": 3.0, "web_search": False}


def test_a_metered_reader_whose_meter_does_not_answer_is_meter_unreachable(project, box):
    ctx = agreement_context(project, box, METERED)
    ctx.services.meter = meter = FakeMeter()
    meter.down = True
    ctx.meter_key = "k1"
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert caught.value.kind == "meter_unreachable"


def test_the_meter_s_figure_counts_when_it_is_more_than_the_reader_s_own(project, box):
    ctx = agreement_context(project, box, METERED)
    ctx.services.meter = meter = FakeMeter()
    ctx.meter_key = "k1"

    def dear(root, command):
        meter.usd = 1.25
        return answers_each(cost=0.10)(root, command)

    box.rounds.append(dear)
    _, output = reads(ctx)
    assert output["cost_usd"] == 1.25


def named_by_id(given: dict[str, str]):
    """A reader that names each answer by the case id alone, without adding .json."""
    def act(root, command):
        for case, data in given.items():
            (root / "answers" / case).write_text(data)
        return says(), Ran(0, b"", b"")
    return act


def test_an_answer_named_by_a_case_id_that_already_ends_in_json_is_taken(project, box):
    ctx = agreement_context(project, box, cases=0)
    for name in ("c-1.json", "c-2.json"):
        (project / "cases" / "chunk-01" / name).write_text("{}")
    box.rounds.append(named_by_id({"c-1.json": "1", "c-2.json": "2"}))
    _, output = reads(ctx)
    assert (output["taken"], output["missing"], output["bare_names"]) == (2, 0, 2)
    kept = ctx.folder / output["answers_dir"]
    assert (kept / "c-1.json.json").read_bytes() == b"1" and (kept / "c-2.json.json").read_bytes() == b"2"


def test_the_name_the_prompt_gives_wins_when_a_reader_writes_both(project, box):
    ctx = agreement_context(project, box, cases=0)
    (project / "cases" / "chunk-01" / "c-1.json").write_text("{}")

    def both(root, command):
        (root / "answers" / "c-1.json.json").write_text("1")
        (root / "answers" / "c-1.json").write_text("9")
        return says(), Ran(0, b"", b"")
    box.rounds.append(both)
    _, output = reads(ctx)
    assert (ctx.folder / output["answers_dir"] / "c-1.json.json").read_bytes() == b"1"


def test_a_bare_name_that_is_another_cases_own_answer_is_never_taken_for_this_one(project, box):
    ctx = agreement_context(project, box, cases=0)
    for name in ("c-1", "c-1.json"):
        (project / "cases" / "chunk-01" / name).write_text("{}")
    box.rounds.append(answers({"c-1": "1"}))   # writes answers/c-1.json: case c-1's answer, not case c-1.json's
    _, output = reads(ctx)
    assert (output["taken"], output["missing"]) == (1, 1)


def test_a_case_id_with_no_json_ending_is_taken_only_by_the_prompts_name(project, box):
    ctx = agreement_context(project, box, cases=2)

    def one_bare(root, command):
        (root / "answers" / "case-1").write_text("1")          # not the name the prompt gives: not taken
        (root / "answers" / "case-2.json").write_text("2")
        return says(), Ran(0, b"", b"")
    box.rounds.append(one_bare)
    _, output = reads(ctx)
    assert (output["taken"], output["missing"]) == (1, 1)


def test_a_reader_whose_every_model_call_failed_is_model_unreachable_and_the_run_stops(ctx, box):
    box.rounds.append(lambda root, command: (unanswered(), worker_ran()))
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert caught.value.kind == "model_unreachable" and "model's host could not be reached" in caught.value.detail
    from airlock_engine.faults import RESPONSES
    assert RESPONSES["model_unreachable"].action == "stop"
