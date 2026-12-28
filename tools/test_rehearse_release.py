import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("rehearse_release.py")
sys.path.insert(0, str(SCRIPT.parent))
import rehearse_release  # noqa: E402
from check_generic import BANNED  # noqa: E402

from airlock_engine import lanes, lessons, tickets  # noqa: E402
from airlock_engine.ledger import Ledger, broken  # noqa: E402
from airlock_engine.stages import recheck  # noqa: E402
from airlock_harness.loader import load as load_holdouts  # noqa: E402
from airlock_sandbox import gitcheck  # noqa: E402


@pytest.fixture
def folder(tmp_path):
    into = tmp_path / "rehearsal"
    rehearse_release.prepare(into, "someone/convert-rehearsal", "worker@example.com", "r9.9.9", base=False)
    return into


def committed(spec: Path) -> str:
    return subprocess.run(["git", "-C", str(spec), "status", "--porcelain"], capture_output=True, text=True,
                          check=True).stdout


def test_prepare_writes_a_lane_file_airlock_accepts_with_every_rehearsed_setting_on(folder):
    config = lanes.load(folder / "lanes.yaml")
    assert set(config.lanes) == {"toy", "toy-gate"} and set(config.agree) == {"agree-tests", "agree-limit"}
    assert all(lane.graph in config.graphs for lane in config.lanes.values())
    assert config.lanes["toy"].sabotage is not None and config.lanes["toy"].lessons is not None
    assert config.lanes["toy"].quality.review is not None and config.lanes["toy"].quality.size is not None
    assert config.lanes["toy"].repo.base == "rehearsal/r9.9.9"
    assert config.raw["lanes"]["toy-gate"]["repo"].get("pipelines") is None
    assert config.lanes["toy-gate"].repo.pipelines == "gate"
    agree = config.agree["agree-tests"].agree
    assert all(each is not None for each in (agree.scenarios, agree.recheck, agree.relook, agree.explain))


def test_the_lessons_are_ones_airlock_hands_to_a_worker(folder):
    lane = lanes.load(folder / "lanes.yaml").lanes["toy"]
    assert lane.lessons.file.is_file() and lessons.problem(lane) is None


def test_the_lane_that_stops_at_its_limit_can_be_allowed_more_and_shares_no_answers(folder):
    agree = lanes.load(folder / "lanes.yaml").agree
    limit = agree["agree-limit"]
    assert limit.budgets.ticket_usd == rehearse_release.LIMIT_USD and limit.budgets.hard() == 2.00
    assert limit.agree.answers.is_dir() and limit.agree.answers != agree["agree-tests"].agree.answers


def test_tamper_changes_a_copy_s_ledger_so_that_airlock_names_the_row_and_leaves_the_rehearsal_s_whole(folder):
    with pytest.raises(rehearse_release.Refused, match="no ledger"):
        rehearse_release.tamper(folder)
    home = folder / ".airlock"
    home.mkdir()
    kept = Ledger(home / "ledger.db")
    run_id = kept.new_run("T-1", "toy", "h")
    kept.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "output": {},
                                        "duration_s": 1.0, "cost_usd": 0.25})
    kept.close()
    rehearse_release.tamper(folder)
    copy = folder.with_name(folder.name + "-tampered")
    assert run_id in broken(copy / ".airlock" / "ledger.db")
    assert broken(home / "ledger.db") is None
    with pytest.raises(rehearse_release.Refused, match="there already"):
        rehearse_release.tamper(folder)


def test_the_tickets_are_named_after_the_rehearsal_and_the_third_leaves_a_carried_criterion_out(folder):
    loaded = [tickets.load(path) for path in tickets.load_all(folder / "tickets")]
    assert [each.id for each in loaded] == ["r9.9.9-T1", "r9.9.9-T2", "r9.9.9-T3"]
    assert loaded[2].leave_out == ("AC-06",) and loaded[2].because


def test_the_hidden_tests_load_with_ac_07_judged_by_a_person(folder):
    manifest = load_holdouts(folder / "holdouts").manifest
    assert "AC-07" in manifest.criteria and manifest.by_person == ["AC-07"]
    assert not list((folder / "holdouts" / "scenarios").glob("answers--*"))


def test_the_cases_are_split_into_a_chunk_that_should_agree_and_one_the_planted_sentence_splits(folder):
    cases = folder / "agree" / "cases"
    assert sorted(path.name for path in (cases / "chunk-02").iterdir()) == sorted(rehearse_release.SPLIT)
    toy = {path.name for path in (rehearse_release.TOY / "agree/cases/chunk-01").glob("*.json")}
    assert {path.name for path in (cases / "chunk-01").iterdir()} == toy - set(rehearse_release.SPLIT)
    assert [path.name for path in (folder / "agree" / "answers").iterdir()] == [".gitignore"]


def test_the_spec_is_a_committed_git_checkout_holding_the_planted_sentence_and_ac_07(folder):
    text = (folder / "spec" / "SPEC.md").read_text(encoding="utf-8")
    assert rehearse_release.PLANTED in text and "AC-07" in text
    assert committed(folder / "spec") == ""


def test_resolve_takes_the_planted_sentence_out_and_leaves_the_edit_for_feedback_to_commit(folder):
    rehearse_release.resolve(folder)
    assert (folder / "spec" / "SPEC.md").read_text(encoding="utf-8") == rehearse_release.clean_spec() + \
        rehearse_release.AC07
    assert committed(folder / "spec").strip() == "M SPEC.md"
    with pytest.raises(rehearse_release.Refused):
        rehearse_release.resolve(folder)


def test_reword_commits_a_change_of_wording_and_refuses_before_the_ambiguity_is_resolved(folder):
    with pytest.raises(rehearse_release.Refused, match="planted sentence"):
        rehearse_release.reword(folder)
    rehearse_release.resolve(folder)
    with pytest.raises(rehearse_release.Refused, match="uncommitted"):
        rehearse_release.reword(folder)
    subprocess.run(["git", *rehearse_release.WHO, "-C", str(folder / "spec"), "commit", "-qam", "feedback"],
                   check=True)
    rehearse_release.reword(folder)
    assert rehearse_release.REWORD[1] in (folder / "spec" / "SPEC.md").read_text(encoding="utf-8")
    assert committed(folder / "spec") == ""


@pytest.mark.skipif(gitcheck.problem() is not None, reason=str(gitcheck.problem()))
def test_reword_lengthens_the_answer_format_and_the_one_before_is_found_in_its_history(folder):
    form = folder / "agree" / "answer.schema.json"
    before = json.loads(form.read_text(encoding="utf-8"))
    rehearse_release.resolve(folder)
    subprocess.run(["git", *rehearse_release.WHO, "-C", str(folder / "spec"), "commit", "-qam", "feedback"],
                   check=True)
    rehearse_release.reword(folder)
    after = json.loads(form.read_text(encoding="utf-8"))
    assert after["properties"]["exit"]["enum"] == [*before["properties"]["exit"]["enum"], 3]
    assert recheck.old_format(form, recheck.format_hash(before)) == before


def test_prepare_refuses_a_folder_that_is_there_already(folder):
    with pytest.raises(rehearse_release.Refused, match="there already"):
        rehearse_release.prepare(folder, "someone/x", "a@b.c", "r1", base=False)


def test_prepare_refuses_a_repository_that_is_not_owner_slash_name(tmp_path):
    assert rehearse_release.main(["prepare", str(tmp_path / "x"), "--repo", "nothing", "--email", "a@b.c",
                                  "--no-base"]) == 2
    assert not (tmp_path / "x").exists()


def test_the_script_names_no_worked_example():
    assert not BANNED.search(SCRIPT.read_text(encoding="utf-8"))
