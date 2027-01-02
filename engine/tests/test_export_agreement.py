"""An agreement run's export: its readers and comparison as counts only. A reader is handed the cases and writes
the answers, so nothing it did or said is exported, and no case or answer is."""
import json

from airlock_engine import cli
from engine_helpers import answers
from test_agreement import box, project_with, run  # noqa: F401  (box is a fixture)

CASE = "CASE-INPUT-MARKER-7e2a"
ANSWER = "READER-ANSWER-MARKER-91c0"
SAID = "READER-SUMMARY-MARKER-55d3"


def an_agreement_run_that_disagrees(project, box):
    path = project_with(project)
    (project / "token").write_text("made-up-token-0123456789\n")   # the lane's credential, read only to scan for it
    (project / "cases" / "chunk-01" / "case-1").write_text(f"input {CASE}\n")
    box.rounds += [answers({"case-1": f'"{ANSWER}"', "case-2": "2"}, text=f"I answered {ANSWER} for {CASE}."),
                   answers({"case-1": '"other"', "case-2": "2"}, text=SAID)]
    run_id, result, reason = run(path, box)
    assert result == "failed"
    return path, run_id


def exported(path, run_id, out, *more):
    code = cli.main(["export", "--lanes", str(path), run_id, "--out", str(out), *more])
    assert code == 0
    return out.read_text()


def test_an_agreement_run_exports_its_readers_and_comparison_as_counts_only(project, box, tmp_path):
    path, run_id = an_agreement_run_that_disagrees(project, box)
    made = json.loads(exported(path, run_id, tmp_path / "run.json"))
    assert made["run"]["readers"] == 2 and made["run"]["ticket"] == "chunk-01"
    finished = [each for each in made["items"] if each["kind"] == "stage_finished"]
    assert sorted(each["stage"] for each in finished[:2]) == ["read-1", "read-2"]   # they end in either order
    assert [each["stage"] for each in finished[2:]] == ["compare"]
    assert sorted(each["reader"] for each in finished[:2]) == [1, 2] and finished[0]["cases"] == 2
    assert (finished[2]["cases"], finished[2]["disagreed"], finished[2]["undecided"]) == (2, 1, 0)
    stages = json.dumps(made["graph"])
    assert "read-1" in stages and "read-2" in stages and "compare" in stages


def test_no_case_answer_or_reader_s_words_are_in_an_agreement_run_s_export(project, box, tmp_path):
    path, run_id = an_agreement_run_that_disagrees(project, box)
    for name, more in (("run.json", ()), ("run.html", ("--html",))):
        text = exported(path, run_id, tmp_path / name, *more)
        for marker in (CASE, ANSWER, SAID, "case-1", "disagreements-", str(project)):
            assert marker not in text, (name, marker)
    made = json.loads((tmp_path / "run.json").read_text())
    assert not [each for each in made["items"] if each["kind"] in ("action", "summary")]


def test_an_export_is_never_written_among_an_agreement_lane_s_cases_or_answers(project, box):
    path, run_id = an_agreement_run_that_disagrees(project, box)
    for folder in (project / "cases", project / "answers"):
        assert cli.main(["export", "--lanes", str(path), run_id, "--out", str(folder / "x.json")]) == 2
        assert not (folder / "x.json").exists()



def test_an_agreement_run_shows_each_reader_s_model_calls_by_stage_and_its_model_turns_and_tool_calls(project, box,
                                                                                                    tmp_path):
    path, run_id = an_agreement_run_that_disagrees(project, box)
    made = json.loads(exported(path, run_id, tmp_path / "run.json"))
    assert made["run"]["models"] == ["claude-sonnet-5-5", "claude-opus-5-5"]
    calls = [each for each in made["items"] if each["kind"] == "model_call"]
    assert sorted(each["stage"] for each in calls) == ["read-1", "read-2"]
    assert all(set(each) == {"kind", "seq", "at", "stage", "iteration", "usd"} for each in calls)
    read = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "read-2"][0]
    assert (read["model"], read["turns"], read["tool_calls"]) == ("claude-opus-5-5", 3, 1)
    roles = [each["role"] for each in made["items"] if each["kind"] == "sandbox_started"]
    assert roles == ["reader", "reader"]
