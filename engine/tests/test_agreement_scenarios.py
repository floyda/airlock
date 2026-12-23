"""An agreement lane with `scenarios`: its last stage writes each agreed chunk's hidden-test scenarios on the host,
from the owner's template, with no model; and no build is judged on scenarios written from two readings of the spec."""
import json

import pytest

from airlock_engine import checks, control, forge, lanes
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import FakeSandboxes, answers
from test_agreement_lanes import AGREE, with_agree
from test_joint import pair  # noqa: F401  (a fixture)

SCENARIOS = AGREE.replace("      readers:", "      scenarios: {template: scenarios.yaml, holdouts: holdouts}\n      readers:")
TEMPLATE = """\
id: "{chunk}-{stem}"
criteria: {from: case, member: clause, map: {"one": [AC-01], "two": [AC-02]}}
rules:
  - when: {exit: 0}
    steps:
      - run: thing
        args: {from: case, member: args}
        expect: {exit: 0, stdout: {json: {from: answer, member: stdout}}}
  - when: {exit: 2}
    steps:
      - run: thing
        args: {from: case, member: args}
        expect: {exit: 2, stderr: {not_empty: true}}
"""
MARKER = "CASE-MARKER-5e1f"
AGREED = {"case-1.json": '{"exit": 0, "stdout": {"n": 1}}', "case-2.json": '{"exit": 2, "stdout": null}'}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def project_with(project, *, text: str = SCENARIOS, chunks=("chunk-01",), template: str = TEMPLATE):
    with_agree(project, text)
    (project / "cases" / "answer.schema.json").write_text("{}")
    (project / "scenarios.yaml").write_text(template)
    for chunk in chunks:
        (project / "cases" / chunk).mkdir(exist_ok=True)
        (project / "cases" / chunk / "case-1.json").write_text(json.dumps({"args": ["1", MARKER], "clause": "one"}))
        (project / "cases" / chunk / "case-2.json").write_text(json.dumps({"args": ["-x"], "clause": "two"}))
    return project / "lanes.yaml"


def run(path, box, chunk=None):
    return control.start(path, "agree-tests", chunk, services=Services(sandboxes=box, forge=forge.Local()))


def agree(path, box, chunk=None, said=AGREED):
    box.rounds += [answers(said), answers(said)]
    return run(path, box, chunk)


def written(project) -> dict[str, str]:
    folder = project / "holdouts" / "scenarios"
    # The project fixture's own hidden test is not the stage's.
    return {p.name: p.read_text() for p in sorted(folder.iterdir()) if p.name != "fixture.yaml"} \
        if folder.is_dir() else {}


def events(project, run_id):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return ledger.events(run_id)
    finally:
        ledger.close()


def finished(project, run_id, stage):
    return [e.body for e in events(project, run_id) if e.kind == "stage_finished" and e.body["stage"] == stage]


# The lane file and `check`

def test_a_lane_with_scenarios_takes_a_template_and_a_hidden_tests_folder(project):
    project_with(project)
    lane = lanes.load(project / "lanes.yaml").agree["agree-tests"]
    here = project.resolve()
    assert (lane.agree.scenarios.template, lane.agree.scenarios.holdouts) == (here / "scenarios.yaml", here / "holdouts")
    assert checks.problems(project / "lanes.yaml") == []


def test_a_lane_with_no_scenarios_setting_keeps_its_graph_hash(project):
    before = with_agree(project).agree_hash("agree-tests")
    from airlock_engine import agreement
    assert agreement.graph(2) == agreement.graph(2, False)
    assert with_agree(project).agree_hash("agree-tests") == before
    assert project_with(project) and lanes.load(project / "lanes.yaml").agree_hash("agree-tests") != before


def test_a_missing_template_or_a_folder_with_no_manifest_is_a_problem(project):
    project_with(project, text=SCENARIOS.replace("holdouts: holdouts}", "holdouts: elsewhere}"))
    (project / "scenarios.yaml").unlink()
    found = checks.problems(project / "lanes.yaml")
    assert any("scenarios.template is not a file" in each for each in found), found
    assert any("scenarios.holdouts has no airlock.yaml" in each for each in found), found


@pytest.mark.parametrize("where, says", [
    ("holdouts/scenarios.yaml", "scenarios.template is inside, or holds, hidden tests"),
    ("tickets/scenarios.yaml", "scenarios.template is inside, or holds, a tickets folder"),
    (".airlock/scenarios.yaml", "scenarios.template is inside, or holds, airlock's own run records"),
    ("spec/scenarios.yaml", "spec holds an agreement lane's scenarios template"),
])
def test_a_template_among_hidden_tests_tickets_run_records_or_a_spec_is_refused(project, where, says):
    project_with(project, text=SCENARIOS.replace("template: scenarios.yaml", f"template: {where}"))
    (project / where).parent.mkdir(exist_ok=True)
    (project / where).write_text(TEMPLATE)
    found = checks.problems(project / "lanes.yaml")
    assert any(says in each for each in found), found


@pytest.mark.parametrize("where", ["spec", "cases/held", "answers/held"])
def test_a_scenarios_folder_inside_the_spec_cases_or_answers_is_refused(project, where):
    project_with(project, text=SCENARIOS.replace("holdouts: holdouts}", f"holdouts: {where}}}"))
    (project / where).mkdir(exist_ok=True)
    (project / where / "airlock.yaml").write_text((project / "holdouts" / "airlock.yaml").read_text())
    found = checks.problems(project / "lanes.yaml")
    assert any("scenarios.holdouts is inside, or holds" in each or "hidden tests" in each for each in found), found


def test_a_template_that_cannot_be_used_or_a_chunk_name_with_two_dashes_is_refused(project):
    project_with(project, template="id: x\ncriteria: [AC-01]\nrules: []\n", chunks=("chunk--01",))
    found = checks.problems(project / "lanes.yaml")
    assert "lane agree-tests: scenarios.template: the template's rules are a list of at least one rule" in found
    assert "lane agree-tests: chunk chunk--01: a chunk's name may not hold -- when its scenarios are written" in found


# The stage

def test_an_agreed_chunk_ends_with_its_scenarios_written(project, box):
    path = project_with(project)
    run_id, result, reason = agree(path, box)
    assert (result, reason) == ("passed", "")
    files = written(project)
    assert sorted(files) == ["answers--chunk-01--case-1.yaml", "answers--chunk-01--case-2.yaml"]
    first = files["answers--chunk-01--case-1.yaml"].splitlines()[0]
    assert first.startswith(f"# Written by airlock from chunk-01/{run_id}, spec ")
    (done,) = finished(project, run_id, "scenarios")
    assert done["signal"] == "written" and done["output"] == {"written": 2, "removed": 0}
    assert done["cost_usd"] == 0
    assert [each["role"] for each in box.opened] == ["reader", "reader"]   # no sandbox, no model


def test_a_chunk_handed_back_writes_no_scenarios(project, box):
    path = project_with(project)
    box.rounds += [answers(AGREED), answers({**AGREED, "case-2.json": '{"exit": 1, "stdout": null}'})]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert written(project) == {} and finished(project, run_id, "scenarios") == []


def test_a_lane_without_scenarios_ends_at_compare_as_before(project, box):
    path = project_with(project, text=AGREE)
    run_id, result, _ = agree(path, box)
    assert result == "passed" and written(project) == {}
    stages = [e.body["stage"] for e in events(project, run_id) if e.kind == "stage_finished"]
    assert sorted(stages[:2]) == ["read-1", "read-2"] and stages[2:] == ["compare"]


def test_agreeing_a_chunk_again_rewrites_its_scenarios(project, box):
    path = project_with(project)
    agree(path, box)
    again, result, _ = agree(path, box, "chunk-01", {**AGREED, "case-1.json": '{"exit": 0, "stdout": {"n": 7}}'})
    assert result == "passed"
    files = written(project)
    assert files["answers--chunk-01--case-1.yaml"].startswith(f"# Written by airlock from chunk-01/{again},")
    assert "n: 7" in files["answers--chunk-01--case-1.yaml"]
    assert finished(project, again, "scenarios")[0]["output"] == {"written": 2, "removed": 2}


def test_a_folder_that_does_not_validate_after_writing_fails_the_run_as_scenarios_invalid_and_is_put_back(project, box):
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    agree(path, box, "chunk-01")
    before = written(project)
    (project / "scenarios.yaml").write_text(TEMPLATE.replace("[AC-02]", "[AC-09]"))   # not in the manifest
    run_id, result, reason = agree(path, box, "chunk-01")
    assert (result, reason) == ("failed", "scenarios_invalid: the hidden tests did not validate; they were put back; "
                                          "see scenarios-problems.txt in the run's folder")
    assert written(project) == before
    kept = (project / ".airlock" / "runs" / run_id / "scenarios-problems.txt").read_text()
    assert "unknown criterion AC-09" in kept


def test_the_agreed_answers_stay_when_the_stage_fails(project, box):
    path = project_with(project, template=TEMPLATE.replace("{exit: 2}", "{exit: 3}"))
    run_id, result, _ = agree(path, box)
    assert result == "failed"
    agreed = json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())
    assert set(agreed["answers"]) == {"case-1.json", "case-2.json"}
    assert (project / "answers" / "chunk-01" / "latest").read_text() == run_id + "\n"


def test_a_failing_case_is_named_only_in_the_runs_folder(project, box):
    path = project_with(project, template=TEMPLATE.replace("{exit: 2}", "{exit: 3}"))
    run_id, result, reason = agree(path, box)
    assert result == "failed" and "case-2" not in reason
    kept = (project / ".airlock" / "runs" / run_id / "scenarios-problems.txt").read_text()
    assert kept == "case-2.json: no rule's when holds for the answer\n"
    ledger = (project / ".airlock" / "ledger.db").read_bytes()
    assert b"case-2" not in ledger and b"case-1" not in ledger


def test_a_stray_file_named_like_the_stages_stops_it_and_nothing_is_removed(project, box):
    path = project_with(project)
    (project / "holdouts" / "scenarios").mkdir(exist_ok=True)
    (project / "holdouts" / "scenarios" / "answers--chunk-01--mine.yaml").write_text("id: mine\n")
    run_id, result, reason = agree(path, box)
    assert (result, reason.split(":")[0]) == ("failed", "scenarios_invalid")
    assert list(written(project)) == ["answers--chunk-01--mine.yaml"]


def test_the_ledger_of_a_run_with_scenarios_holds_no_case_id_input_answer_or_scenario(project, box):
    path = project_with(project)
    run_id, result, _ = agree(path, box)
    assert result == "passed"
    for each in events(project, run_id):
        text = json.dumps(each.body)
        assert MARKER not in text and "case-1" not in text and '"n": 1' not in text and "answers--" not in text


# No build judged on two readings of the spec

def spec_changed(project):
    (project / "spec" / "SPEC.md").write_text("# The thing, as it now reads\n")


def test_check_refuses_hidden_tests_whose_written_scenarios_name_two_specs_naming_the_chunks(project, box):
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    agree(path, box, "chunk-01")
    spec_changed(project)
    agree(path, box, "chunk-02")
    found = checks.problems(path)
    assert any(each.startswith("lane toy: the hidden tests hold scenarios written from 2 specs") and "chunk-01" in each
               and "chunk-02" in each for each in found), found
    assert any(each.startswith("lane agree-tests: the hidden tests hold scenarios written from 2 specs")
               for each in found), found


def test_check_refuses_an_agreement_lane_whose_scenarios_name_a_spec_that_has_since_changed(project, box):
    path = project_with(project)
    agree(path, box)
    assert checks.problems(path) == []
    spec_changed(project)
    found = checks.problems(path)
    assert any(each.startswith("lane agree-tests: the hidden tests hold scenarios written from spec sha256:")
               and "agree again: chunk-01 (" in each for each in found), found


def test_agreeing_a_chunk_again_is_never_refused_for_a_changed_spec(project, box):
    path = project_with(project)
    agree(path, box)
    spec_changed(project)
    run_id, result, _ = agree(path, box, "chunk-01")
    assert result == "passed" and checks.problems(path) == []


def test_a_ticket_lane_whose_hidden_tests_name_two_specs_refuses_to_start(project, box):
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    agree(path, box, "chunk-01")
    spec_changed(project)
    agree(path, box, "chunk-02")
    with pytest.raises(control.CannotStart) as refused:
        control.start(path, "toy", services=Services(sandboxes=box, forge=forge.Local()))
    assert refused.value.code == "lane_file"
    assert "2 specs" in refused.value.problems[0]


def test_a_ticket_lane_whose_scenarios_name_a_spec_that_has_since_changed_refuses_to_start(project, box):
    path = project_with(project)
    agree(path, box)
    spec_changed(project)
    with pytest.raises(control.CannotStart) as refused:
        control.start(path, "toy", services=Services(sandboxes=box, forge=forge.Local()))
    assert refused.value.code == "lane_file"
    assert "which is not the spec folder as it is now" in refused.value.problems[0]


def two_specs(holdouts):
    """Scenarios as the stage writes them, for two chunks agreed on two readings of the spec."""
    from airlock_engine import scenarios
    scenario = {"id": "x", "criteria": ["AC-01"], "steps": [{"run": "thing", "expect": {"exit": 0}}]}
    scenarios.write_chunk(holdouts, "chunk-01", "chunk-01-1", "sha256:" + "a" * 64, {"a.json": scenario})
    scenarios.write_chunk(holdouts, "chunk-02", "chunk-02-1", "sha256:" + "b" * 64,
                          {"a.json": {**scenario, "id": "y"}})


def test_resuming_a_ticket_run_whose_hidden_tests_now_name_two_specs_is_refused(project, box):
    from engine_helpers import commits
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed")]
    with pytest.raises(RuntimeError):
        control.start(project / "lanes.yaml", "toy", services=Services(sandboxes=box, forge=forge.Local()))
    two_specs(project / "holdouts")
    with pytest.raises(control.CannotStart) as refused:
        control.resume(project / "lanes.yaml", "T-001-1", services=Services(sandboxes=box, forge=forge.Local()))
    assert refused.value.code == "lane_file" and "2 specs" in refused.value.problems[0]


def test_a_joint_lane_whose_hidden_tests_name_two_specs_refuses_to_start(pair, box):
    two_specs(pair / "together")
    found = checks.spec_problems(lanes.load(pair / "lanes.yaml"), "together")
    assert len(found) == 1 and found[0].startswith("lane together: the hidden tests hold scenarios written from 2 specs")
    with pytest.raises(control.CannotStart) as refused:
        control.start(pair / "lanes.yaml", "together", services=Services(sandboxes=box, forge=forge.Local()))
    assert refused.value.code == "lane_file" and refused.value.problems == found


# The dashboard and the replay

def test_the_scenarios_stages_counts_reach_the_dashboard_and_the_replay(project, box):
    from airlock_engine import replay
    path = project_with(project)
    run_id, result, _ = agree(path, box)
    config = lanes.load(path)
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        reader = replay.Reader(config, ledger, ledger.run(run_id))
        made = reader.export()
        live = [item for _, item in reader.items_after(0, room=None)]
    finally:
        ledger.close()
    for items in (made["items"], live):
        (done,) = [each for each in items if each["kind"] == "stage_finished" and each["stage"] == "scenarios"]
        assert (done["signal"], done["written"], done["removed"]) == ("written", 2, 0)
    assert "scenarios" in json.dumps(made["graph"])


def test_no_scenario_case_or_answer_reaches_an_export_of_a_run_with_scenarios(project, box, tmp_path):
    from airlock_engine import cli
    path = project_with(project)
    (project / "token").write_text("made-up-token-0123456789\n")   # read only to scan the export for it
    run_id, result, _ = agree(path, box)
    for name, more in (("run.json", ()), ("run.html", ("--html",))):
        assert cli.main(["export", "--lanes", str(path), run_id, "--out", str(tmp_path / name), *more]) == 0
        text = (tmp_path / name).read_text()
        for marker in (MARKER, "case-1", "answers--", "Written by airlock", "AC-01", str(project)):
            assert marker not in text, (name, marker)


def test_feedback_to_a_ticket_run_whose_hidden_tests_name_two_specs_is_refused(project, box):
    from test_feedback import HANDING, give, handed_back
    (project / "lanes.yaml").write_text(HANDING)
    handed_back(project, box)
    two_specs(project / "holdouts")
    with pytest.raises(control.CannotStart) as refused:
        give(project, box)
    assert refused.value.code == "lane_file" and "2 specs" in refused.value.problems[0]


def test_a_spec_in_a_checkout_is_named_by_its_files_so_a_commit_elsewhere_changes_nothing(project, box):
    from engine_helpers import git
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.email", "x@example.invalid")
    git(project, "config", "user.name", "x")
    git(project, "add", "spec")
    git(project, "commit", "-q", "-m", "spec")
    agree(path, box, "chunk-01")
    (project / "other.txt").write_text("not the spec\n")
    git(project, "add", "other.txt")
    git(project, "commit", "-q", "-m", "elsewhere")
    (project / "spec" / "NOTES.md").write_text("an edit\n")      # agreed while the spec has an uncommitted edit...
    (project / "spec" / "NOTES.md").unlink()                     # ...taken back: the same files as before
    agree(path, box, "chunk-02")
    assert checks.spec_problems(lanes.load(path)) == []
    line = written(project)["answers--chunk-01--case-1.yaml"].splitlines()[0]
    assert ", spec sha256:" in line


def loose_notes(path) -> list[str]:
    return [note for note in checks.notes(path, actions=lambda name: False) if "not marked hand-written" in note]


def test_a_hidden_test_not_written_from_agreed_answers_and_not_marked_gets_a_note(project, box):
    path = project_with(project)
    assert agree(path, box)[1] == "passed"
    assert loose_notes(path) == []
    (project / "holdouts" / "scenarios" / "ac08-by-hand.yaml").write_text("name: by hand\n")
    (note,) = loose_notes(path)
    assert "1 hidden test" in note and "(ac08-by-hand.yaml)" in note and "# hand-written: <why>" in note


def test_a_hidden_test_marked_hand_written_with_a_reason_gets_no_note(project, box):
    path = project_with(project)
    (project / "holdouts" / "scenarios").mkdir(parents=True, exist_ok=True)
    (project / "holdouts" / "scenarios" / "ac08.yaml").write_text("# hand-written: the reference is random\nname: x\n")
    assert loose_notes(path) == []
    (project / "holdouts" / "scenarios" / "ac08.yaml").write_text("# hand-written:\nname: x\n")
    assert len(loose_notes(path)) == 1   # a mark with no reason is no mark
