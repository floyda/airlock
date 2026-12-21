"""With `recheck`, a sample of the cases the checker carries is read again beside the ones it listed. The readers
are not told which. When every sampled answer is what was agreed before, the carried answers stand; when one
differs, the checker missed a case, and the rest of the chunk is read in the same run."""
import json

import pytest
from airlock_engine import checks, lanes, report
from airlock_engine.ledger import Ledger
from airlock_engine.stages import recheck
from engine_helpers import answers, edit_spec, git, spec_checkout
from test_agreement_recheck import RECHECK, SAMPLED, box, checker, run  # noqa: F401  (box is a fixture)
from test_agreement_scenarios import events, finished, project_with

SEED = 1234
MORE = {f"case-{n}.json": f'{{"exit": 0, "stdout": {{"n": {n}}}}}' for n in range(3, 7)}
AGREED = {"case-1.json": '{"exit": 0, "stdout": {"n": 1}}', "case-2.json": '{"exit": 2, "stdout": null}', **MORE}
CHANGED = {"case-2.json": '{"exit": 0, "stdout": {"n": 2}}'}
CARRIED = ["case-1.json", "case-3.json", "case-4.json", "case-5.json", "case-6.json"]
DRAWN = recheck.draw(CARRIED, 0.10, SEED)


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    monkeypatch.setattr(recheck.secrets, "randbits", lambda bits: SEED)


def six_cases_agreed_then_edited(project, box, text=SAMPLED):
    """chunk-01, with six cases, agreed on the spec as committed; then the spec edited and the edit committed."""
    path = project_with(project, text=text)
    for n in range(3, 7):
        (project / "cases" / "chunk-01" / f"case-{n}.json").write_text(json.dumps({"args": [str(n)], "clause": "one"}))
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED), answers(AGREED)]
    _, result, _ = run(path, box)
    assert result == "passed"
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    return path


def agreed(project, run_id):
    return json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())


def compares(project, run_id):
    return [(each["signal"], each["output"]) for each in finished(project, run_id, "compare")]


def text_of(project, run_id):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()


# The draw

def test_the_draw_takes_a_share_of_the_carried_cases_and_at_least_two():
    cases = [f"c-{n:03}" for n in range(100)]
    assert len(recheck.draw(cases, 0.10, 7)) == 10
    assert len(recheck.draw(cases[:5], 0.10, 7)) == 2
    assert recheck.draw(cases[:1], 0.10, 7) == cases[:1]
    assert recheck.draw(cases, 0, 7) == [] and recheck.draw([], 0.10, 7) == []


def test_the_same_seed_draws_the_same_cases():
    cases = [f"c-{n:03}" for n in range(100)]
    assert recheck.draw(cases, 0.10, 99) == recheck.draw(list(reversed(cases)), 0.10, 99)
    assert recheck.draw(cases, 0.10, 99) != recheck.draw(cases, 0.10, 100)


def test_the_sample_is_drawn_from_the_cases_the_checker_left_off_and_its_seed_is_recorded(project, box):
    path = six_cases_agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    checked, = finished(project, run_id, "recheck")
    said = checked["output"]
    assert (said["touched"], said["sampled"], said["carried"], said["sample_seed"]) == (1, 2, 3, SEED)
    assert "case-2.json" not in DRAWN and len(DRAWN) == 2
    assert json.loads(open(said["sampled_file"]).read()) == DRAWN


# What the readers are given

def test_the_readers_are_handed_the_listed_and_the_drawn_cases_as_one_list(project, box):
    path = six_cases_agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED)]
    run(path, box)
    handed = sorted(["case-2.json", *DRAWN])
    assert [each["cases"] for each in box.opened[3:]] == [handed, handed]
    for each in box.opened[3:]:
        names = [p.name for p in each["root"].rglob("*")]
        assert not any("sample" in name for name in names)
    assert not any("sample" in " ".join(command) for command in box.commands[3:])


# What the sample finds

def test_a_sample_that_matches_leaves_the_carried_answers_standing(project, box):
    path = six_cases_agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [signal for signal, _ in compares(project, run_id)] == ["agreed"]
    (_, output), = compares(project, run_id)
    assert (output["sampled"], output["differed"], output["carried"]) == (2, 0, 3)
    record = agreed(project, run_id)
    assert record["answers"] == {k: json.loads(v) for k, v in (AGREED | CHANGED).items()}
    assert record["sample"] == {"sampled": 2, "differed": 0, "seed": SEED}
    assert len(box.opened) == 2 + 3   # the first run's readers, then a checker and two readers


def test_a_sample_that_differs_reads_the_rest_of_the_chunk_in_the_same_run(project, box):
    path = six_cases_agreed_then_edited(project, box)
    moved = {DRAWN[0]: '{"exit": 0, "stdout": {"n": 99}}'}
    now = AGREED | CHANGED | moved
    box.rounds += [checker(["case-2.json"]), answers(now), answers(now), answers(now), answers(now)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [signal for signal, _ in compares(project, run_id)] == ["sample_differs", "agreed"]
    rest = sorted(set(AGREED) - {"case-2.json", *DRAWN})
    assert [each["cases"] for each in box.opened[5:]] == [rest, rest]
    record = agreed(project, run_id)
    assert record["answers"] == {k: json.loads(v) for k, v in now.items()}
    assert "carried" not in record
    assert record["sample"] == {"sampled": 2, "differed": 1, "read_whole": True}
    (_, output), = compares(project, run_id)[1:]
    assert (output["cases"], output["read_whole"]) == (6, True)


def test_only_counts_reach_the_ledger_and_the_differing_ids_are_kept_in_the_run_s_folder(project, box):
    path = six_cases_agreed_then_edited(project, box)
    moved = {DRAWN[0]: '{"exit": 0, "stdout": {"n": 99}}'}
    now = AGREED | CHANGED | moved
    box.rounds += [checker(["case-2.json"]), answers(now), answers(now), answers(now), answers(now)]
    run_id, _, _ = run(path, box)
    logged = json.dumps([each.body for each in events(project, run_id)])
    for ident in DRAWN:
        assert ident not in logged
    kept, = project.rglob("sample-differs.txt")
    assert kept.read_text() == f"{DRAWN[0]}\n"


def test_a_disagreement_on_a_sampled_case_is_handed_back(project, box):
    path = six_cases_agreed_then_edited(project, box)
    other = {DRAWN[0]: '{"exit": 0, "stdout": {"n": 98}}'}
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED | other)]
    run_id, result, _ = run(path, box)
    assert result == "failed"
    assert {signal for signal, _ in compares(project, run_id)} == {"not_agreed"}
    assert len(box.opened) == 2 + 3   # nothing more is read once the round did not agree


# Turning it off

def test_sample_0_reads_only_the_listed_cases_and_check_says_so(project, box):
    path = six_cases_agreed_then_edited(project, box, text=RECHECK)
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["cases"] for each in box.opened[3:]] == [["case-2.json"]] * 2
    assert "lane agree-tests: recheck has sample: 0, so what recheck carries is never checked" in checks.notes(path)
    assert not any("sample: 0" in note for note in checks.notes(project_with(project, text=SAMPLED)))


def test_check_says_recheck_reads_every_case_while_the_spec_folder_is_not_in_a_git_checkout(project):
    path = project_with(project, text=SAMPLED)
    said = "lane agree-tests: recheck is set, but the spec folder is not in a git checkout"
    assert any(note.startswith(said) for note in checks.notes(path))
    spec_checkout(project / "spec")
    assert not any(note.startswith(said) for note in checks.notes(path))


def test_the_sample_share_is_held_between_0_and_1(project):
    with pytest.raises(lanes.LaneError):
        lanes.load(project_with(project, text=SAMPLED.replace("usd: 0.30}", "usd: 0.30, sample: 1.5}")))


# The report

def test_the_report_says_how_many_carried_cases_were_sampled_and_whether_any_differed(project, box):
    path = six_cases_agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED)]
    run_id, _, _ = run(path, box)
    text = text_of(project, run_id)
    assert "rechecked: 1 cases listed and read again, 3 carried" in text
    assert "sample: 2 cases the checker left out read as well, none differed" in text


def test_the_report_says_every_case_was_read_when_the_sample_differed(project, box):
    path = six_cases_agreed_then_edited(project, box)
    now = AGREED | CHANGED | {DRAWN[0]: '{"exit": 0, "stdout": {"n": 99}}'}
    box.rounds += [checker(["case-2.json"]), answers(now), answers(now), answers(now), answers(now)]
    run_id, _, _ = run(path, box)
    text = text_of(project, run_id)
    assert "rechecked: 1 cases listed and read again, 0 carried" in text
    assert "sample: 2 cases the checker left out read as well, 1 differed, so every case was read" in text


def test_list_gives_an_agreement_lane_s_sample_totals_over_its_runs(project, box):
    path = six_cases_agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(AGREED | CHANGED), answers(AGREED | CHANGED)]
    run(path, box)
    edit_spec(project / "spec", "Another rule.")
    git(project / "spec", "commit", "-q", "-am", "edit again")
    now = AGREED | CHANGED | {DRAWN[0]: '{"exit": 0, "stdout": {"n": 99}}'}
    box.rounds += [checker(["case-2.json"]), answers(now), answers(now), answers(now), answers(now)]
    run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.list_text(lanes.load(path), ledger)
    finally:
        ledger.close()
    assert "  sampled  4 cases the checker left out read as well, 1 differed, 1 chunks read whole\n" in text
