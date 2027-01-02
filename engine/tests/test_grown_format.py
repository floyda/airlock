"""An answer format that has only grown: when every agreed answer of a chunk still fits it, the chunk is checked and
carried as any stale chunk is, so chunks agreed on different formats are read in one pool (airlock-lab design note
2026-12-27-airlock-one-pool-for-every-format-design.md). And what `check` says before such a run is paid for."""
import json

import pytest
from airlock_engine import checks, cli, compare, control, crossing, forge, lanes, report
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import recheck
from engine_helpers import FakeSandboxes, answers, edit_spec, git, spec_checkout
from test_agreement_recheck import CHANGED, RECHECK, agreed, agreed_then_edited, change_parts, checker, run
from test_agreement_scenarios import AGREED, events, finished, project_with

# A member more than the format the chunk was agreed on ("{}"), which its answers need not have.
GROWN = {"type": "object", "required": ["exit"], "additionalProperties": False,
         "properties": {"exit": {"type": "integer"}, "stdout": {}, "note": {"type": "string"}}}
NARROWED = {"type": "object", "properties": {"exit": {"const": 0}}}   # case-2 was agreed with an exit of 2


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def new_format(project, schema, *, history=True):
    """Change the lane's answer format, with the one before it in the history of the cases' checkout."""
    cases = project / "cases"
    if history and not (cases / ".git").exists():
        git(cases, "init", "-q")
    if history:
        git(cases, "add", "-A")
        git(cases, "commit", "-q", "--allow-empty", "-m", "before")
    (cases / "answer.schema.json").write_text(json.dumps(schema))


def lane_notes(path):
    return [each for each in checks.notes(path) if "every case will be read again" in each or "the change to the" in each]


def test_a_chunk_whose_agreed_answers_all_fit_a_changed_format_is_checked_and_only_its_touched_cases_are_read(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["role"] for each in box.opened[2:]] == ["checker", "reader", "reader"]
    assert [each["cases"] for each in box.opened[3:]] == [["case-2.json"], ["case-2.json"]]
    assert agreed(project, run_id)["carried"]["carried_ids"] == ["case-1.json"]


def test_the_agreed_record_of_a_carried_chunk_names_the_format_as_it_is_now(project, box):
    path, first = agreed_then_edited(project, box)
    new_format(project, GROWN)
    box.rounds += [checker([])]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert agreed(project, run_id)["format_hash"] == recheck.format_hash(GROWN) != agreed(project, first)["format_hash"]


def test_a_chunk_with_one_agreed_answer_that_does_not_fit_the_changed_format_is_read_whole(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, NARROWED)
    box.rounds += [answers(CHANGED | {"case-1.json": AGREED["case-1.json"]})] * 2
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"], checked["output"]["reason"]) == ("passed", "whole", "format_changed")
    assert [each["cases"] for each in box.opened[2:]] == [["case-1.json", "case-2.json"]] * 2


def test_the_checker_is_shown_what_changed_in_the_answer_format_and_no_answer(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN)
    check = checker(["case-2.json"])
    box.rounds += [check, answers(CHANGED), answers(CHANGED)]
    run(path, box)
    opened = box.opened[2]
    assert opened["files"] == ["answer.schema.json", "cases", "change", "format-change", "spec"]
    shown = "".join(change_parts(opened["root"], "format-change"))
    assert '"note": {"type": "string"}' in shown
    assert json.loads((opened["root"] / "answer.schema.json").read_text()) == GROWN
    assert crossing.FORMAT_CHANGED_FOR_CHECKERS in check.saw["prompt"]
    assert '"n": 1' not in "".join(p.read_text() for p in opened["root"].rglob("*") if p.is_file())


def test_a_checker_is_told_nothing_of_the_format_when_it_has_not_changed(project, box):
    path, _ = agreed_then_edited(project, box)
    check = checker([])
    box.rounds += [check]
    run(path, box)
    assert box.opened[2]["files"] == ["cases", "change", "spec"]
    assert "format-change" not in check.saw["prompt"]


def test_an_older_format_is_found_after_its_chunk_has_moved_to_another_folder(project, box):
    path, _ = agreed_then_edited(project, box)
    cases = project / "cases"
    git(cases, "init", "-q")
    (cases / "old-lane").mkdir()
    (cases / "answer.schema.json").rename(cases / "old-lane" / "answer.schema.json")
    git(cases, "add", "-A")
    git(cases, "commit", "-q", "-m", "a lane of its own")
    git(cases, "rm", "-q", "-r", "old-lane")
    git(cases, "commit", "-q", "-m", "one lane")
    new_format(project, GROWN)
    assert recheck.uncarried(lanes.load(path).agree["agree-tests"].agree, "chunk-01") is None


def test_a_chunk_whose_older_format_is_in_no_commit_is_read_whole(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN, history=False)
    box.rounds += [answers(CHANGED | {"case-1.json": AGREED["case-1.json"]})] * 2
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"], checked["output"]["reason"]) == ("passed", "whole", "format_gone")


def test_a_change_to_the_format_over_128_kb_reads_the_chunk_whole(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN | {f"x-a-longer-name-{n}": n for n in range(5000)})
    assert recheck.uncarried(lanes.load(path).agree["agree-tests"].agree, "chunk-01") == "too_large"


@pytest.mark.parametrize("broken", ["does not start", "runs over"])
def test_a_format_check_that_fails_or_runs_over_reads_the_chunk_whole(project, box, monkeypatch, broken):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN)
    if broken == "does not start":
        def refuse(self):
            raise RuntimeError("the format checker did not start")
        monkeypatch.setattr(compare.FormatChecker, "__enter__", refuse)
    else:
        monkeypatch.setattr(compare.FormatChecker, "check", lambda self, each: compare.Refused("format_check_ran_over"))
    assert recheck.uncarried(lanes.load(path).agree["agree-tests"].agree, "chunk-01") == "format_changed"
    assert not recheck.carries(lanes.load(path).agree["agree-tests"].agree, "chunk-01")


def test_chunks_agreed_on_different_formats_are_read_in_one_pool(project, box):
    path = project_with(project, text=RECHECK, chunks=("chunk-01", "chunk-02"))
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED)] * 2
    assert run(path, box)[1] == "passed"
    new_format(project, GROWN)
    box.rounds += [answers(AGREED)] * 2
    assert run(path, box, "chunk-02")[1] == "passed"
    edit_spec(project / "spec")
    git(project / "spec", "commit", "-q", "-am", "edit")
    opened = len(box.opened)
    listed = {f"{chunk}/case-2.json": CHANGED["case-2.json"] for chunk in ("chunk-01", "chunk-02")}
    box.rounds += [checker(["case-2.json"]), checker(["case-2.json"]), answers(listed), answers(listed)]
    run_id, result, _ = control.start(path, "agree-tests", None, services=Services(sandboxes=box, forge=forge.Local()))
    assert (run_id, result) == ("pool-1", "passed")
    assert [each["role"] for each in box.opened[opened:]] == ["checker", "checker", "reader", "reader"]
    fitted = {e.body["output"]["chunk"]: e.body["output"].get("format_fits") for e in events(project, run_id)
              if e.kind == "stage_finished" and e.body["stage"].startswith("recheck-")}
    assert fitted == {"chunk-01": 2, "chunk-02": None}   # only chunk-01 was agreed on another format


def test_the_ledger_and_the_report_say_how_many_answers_were_held_to_the_new_format_and_never_a_case(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run_id, _, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert checked["output"]["format_fits"] == 2
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    assert "answer format changed: all 2 agreed answers fit it" in text
    assert "case-1" not in json.dumps([e.body for e in events(project, run_id)])


def test_a_chunk_agreed_on_the_format_as_it_is_now_says_nothing_of_the_format(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker([])]
    run_id, _, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert "format_fits" not in checked["output"]


def test_check_says_how_large_the_change_to_the_specification_is_and_warns_near_the_limit(project, box):
    path, _ = agreed_then_edited(project, box)
    said, = lane_notes(path)
    assert "the change to the specification its checkers will be handed is 0 KB" in said and "limit" not in said
    big = project / "spec" / "BIG.md"
    big.write_text("a line of the specification\n" * 3800)
    said, = lane_notes(path)
    assert "near the limit of 128 KB" in said
    big.write_text("a line of the specification\n" * 6000)
    said, = lane_notes(path)
    assert "over the limit of 128 KB, so every case will be read again" in said


def test_check_names_the_stale_chunks_that_will_be_read_whole_and_why(project, box):
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN)
    assert not any("every case will be read again of" in each for each in lane_notes(path))
    new_format(project, NARROWED)
    said, = lane_notes(path)
    assert "every case will be read again of chunk-01: the answer format has changed" in said and "case-" not in said


def test_check_says_what_the_next_run_will_read_also_when_it_refuses(project, box, monkeypatch, capsys):
    """After a spec edit it always refuses a lane that writes scenarios, until the chunks are agreed again."""
    path, _ = agreed_then_edited(project, box)
    new_format(project, NARROWED)
    (project / "spec" / "BIG.md").write_text("a line of the specification\n" * 3800)
    monkeypatch.setattr(checks, "problems", lambda path: ["the hidden tests hold scenarios written from 2 specs"])
    assert cli.main(["check", "--lanes", str(path)]) == 2
    said = capsys.readouterr()
    assert said.err == "the hidden tests hold scenarios written from 2 specs\n"
    assert "note: lane" in said.out and "every case will be read again of chunk-01" in said.out
    new_format(project, GROWN)
    assert cli.main(["check", "--lanes", str(path)]) == 2
    out, mapped = capsys.readouterr().out.splitlines()
    assert out.startswith("note: lane") and "near the limit of 128 KB" in out
    assert "map: not tried yet" in mapped


def test_check_says_nothing_of_a_change_when_no_chunk_is_stale(project, box):
    path = project_with(project, text=RECHECK)
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED)] * 2
    assert run(path, box)[1] == "passed"
    assert lane_notes(path) == []


def test_many_chunks_looked_at_side_by_side_give_what_each_gives_alone(project, box):
    """One checker is shared by chunks looked at one after another, and one that fails is started again for the next."""
    path, _ = agreed_then_edited(project, box)
    new_format(project, GROWN)
    given = next(iter(lanes.load(path).agree.values())).agree
    kept = given.answers / "chunk-01"
    record = json.loads((kept / (kept / "latest").read_text().strip() / "agreed.json").read_text())
    for number in range(2, 12):
        (given.cases / f"chunk-{number:02d}").mkdir()
        for case in (given.cases / "chunk-01").iterdir():
            (given.cases / f"chunk-{number:02d}" / case.name).write_bytes(case.read_bytes())
        made = given.answers / f"chunk-{number:02d}" / "run-1"
        made.mkdir(parents=True)
        (made.parent / "latest").write_text("run-1")
        changed = {"exit": "no number"} if number % 3 == 0 else {"exit": 0}
        (made / "agreed.json").write_text(json.dumps({**record, "answers": {"case-1.json": changed},
                                                      **({"format_hash": "sha256:gone"} if number == 5 else {})}))
    chunks = [f"chunk-{number:02d}" for number in range(1, 13)]   # the last was never agreed
    found = recheck.uncarried_each(given, chunks)
    assert found == {chunk: recheck.uncarried(given, chunk) for chunk in chunks}
    assert list(found) == chunks
    assert (found["chunk-01"], found["chunk-03"], found["chunk-05"], found["chunk-12"]) == (
        None, "format_changed", "format_gone", "never_agreed")
    assert recheck.uncarried_each(given, []) == {}
