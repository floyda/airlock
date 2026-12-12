"""`airlock check` on a lane file with an agreement lane: what it refuses and what it notes. Nothing is started."""
import json

import pytest

from airlock_engine import checks
from engine_helpers import FakeMeter, LANES, git
from test_agreement_lanes import AGREE, with_agree


def ready(project, text: str = AGREE):
    """A lane file with a good agreement lane: one chunk of two cases, a format, an answers folder."""
    with_agree(project, text)
    for name in ("case-1.txt", "case-2.txt"):
        (project / "cases" / "chunk-01" / name).write_text("an input\n")
    return project / "lanes.yaml"


def problems(path, **given) -> list[str]:
    return checks.problems(path, **given)


def test_a_good_agreement_lane_checks_clean(project):
    assert problems(ready(project)) == []


@pytest.mark.parametrize("key, where, says", [
    ("cases", "holdouts/cases", "cases is inside, or holds, hidden tests"),
    ("answers", "holdouts/answers", "answers is inside, or holds, hidden tests"),
    ("cases", "tickets/cases", "cases is inside, or holds, a tickets folder"),
    ("answers", ".airlock/answers", "answers is inside, or holds, airlock's own run records"),
    ("cases", ".", "cases is inside, or holds, hidden tests"),
])
def test_cases_or_answers_among_hidden_tests_tickets_or_run_records_are_refused(project, key, where, says):
    (project / where).mkdir(parents=True, exist_ok=True)
    old = "cases:   cases" if key == "cases" else "answers: answers"
    text = AGREE.replace(old, f"{key}: {where}")
    if key == "cases":
        (project / where / "chunk-01").mkdir(exist_ok=True)
        text = text.replace("format:  cases/answer.schema.json", "format:  answer.schema.json")
        (project / "answer.schema.json").write_text("{}")
    with_agree(project, text)
    found = problems(project / "lanes.yaml")
    assert any(problem.startswith(f"lane agree-tests: {says}") for problem in found), found


def test_cases_inside_a_checkout_of_a_repository_a_lane_names_are_refused(project):
    ready(project)
    git(project / "cases", "init", "-q", "-b", "main")
    git(project / "cases", "remote", "add", "origin", str(project / "origin.git"))
    found = problems(project / "lanes.yaml")
    assert ("lane agree-tests: cases is inside a checkout of a repository a lane runs; keep cases and answers "
            "outside every lane's repository") in found, found
    git(project / "cases", "remote", "set-url", "origin", "https://example.invalid/other.git")
    assert problems(project / "lanes.yaml") == []


@pytest.mark.parametrize("given, says", [
    ({"$ref": "https://example.com/answer.json"}, "the format has a $ref outside itself; a format must be self-contained"),
    ({"type": 12}, "the format is not a valid JSON Schema (2020-12)"),
])
def test_a_format_that_reaches_outside_itself_or_is_not_a_schema_is_refused(project, given, says):
    path = ready(project)
    (project / "cases" / "answer.schema.json").write_text(json.dumps(given))
    assert problems(path) == [f"lane agree-tests: {says}"]


def test_a_format_over_its_size_is_refused(project):
    path = ready(project)
    (project / "cases" / "answer.schema.json").write_text(" " * (1024 * 1024 + 1))
    assert problems(path) == ["lane agree-tests: the format is over 1 MB"]


def test_a_chunk_that_cannot_be_handed_to_a_reader_is_refused_naming_it(project):
    path = ready(project)
    (project / "cases" / "chunk-02").mkdir()
    (project / "cases" / "chunk-02" / "a b").write_text("x")
    assert problems(path) == ["lane agree-tests: chunk chunk-02: a case's name is 1 to 64 characters from "
                              "A-Z a-z 0-9 . _ -"]


def test_a_cases_folder_with_no_chunk_is_refused(project):
    path = ready(project)
    for each in (project / "cases" / "chunk-01").iterdir():
        each.unlink()
    (project / "cases" / "chunk-01").rmdir()
    assert problems(path) == ["lane agree-tests: cases holds no chunk: a chunk is a folder of case files"]


def test_a_reader_model_with_no_price_is_refused(project):
    path = ready(project, AGREE.replace("{model: claude-opus-5-5}", "{model: no-such-model}"))
    assert problems(path) == ["lane agree-tests: model no-such-model has no price; add it to airlock_engine/prices.json"]


def test_a_metered_agreement_lane_with_no_meter_is_a_problem(project):
    path = ready(project, AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))
    meter = FakeMeter()
    assert problems(path, meter=meter) == []
    meter.down = True
    assert problems(path, meter=meter) == [
        "lane agree-tests: cap is meter and the meter is not answering; start it with `airlock meter serve`, or "
        "see docs/meter.md"]


def notes(path) -> list[str]:
    return [note for note in checks.notes(path, actions=lambda name: False) if note.startswith("lane agree-tests")]


def test_check_notes_an_agreement_lane_s_readers_and_its_cost_count(project):
    assert notes(ready(project)) == [
        "lane agree-tests: an agreement lane; 2 readers (claude-sonnet-5-5, claude-opus-5-5) read the spec and each "
        "chunk's cases, with web search off; case inputs cross to them, and nothing else of the hidden tests",
        "lane agree-tests: the engine's own count; a second Claude Code in the sandbox is not counted, and request "
        "bodies are not checked"]


def test_check_notes_two_readers_on_one_model(project):
    path = ready(project, AGREE.replace("claude-opus-5-5", "claude-sonnet-5-5"))
    assert ("lane agree-tests: two readers run claude-sonnet-5-5; readers on one model can share a misreading, so "
            "give each a different model where the account has them") in notes(path)


def test_a_metered_agreement_lane_s_note_gives_its_hard_cap(project):
    path = ready(project, AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))
    assert "lane agree-tests: hard cap at the gateway, $3.00 a run" in notes(path)


def test_an_agreement_lane_beside_a_ticket_lane_changes_none_of_the_ticket_lane_s_problems(project):
    ready(project)
    assert problems(project / "lanes.yaml") == []
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace("iterations: 3", "iterations: 0"))
    found = problems(project / "lanes.yaml")
    assert len(found) == 1 and found[0].startswith("lanes.toy.budgets.iterations")
    assert LANES   # the ticket lane is the helpers' own


@pytest.mark.parametrize("where, says", [("holdouts/answer.schema.json", "hidden tests"),
                                         ("tickets/answer.schema.json", "a tickets folder")])
def test_a_format_among_hidden_tests_or_tickets_is_refused(project, where, says):
    ready(project, AGREE.replace("format:  cases/answer.schema.json", f"format:  {where}"))
    (project / where).write_text("{}")
    found = problems(project / "lanes.yaml")
    assert any(problem.startswith(f"lane agree-tests: format is inside, or holds, {says}") for problem in found), found


def test_an_explainer_model_with_no_price_is_refused(project):
    text = AGREE.replace("readers: [", "explain: {model: no-such-model, usd: 0.50}\n      readers: [")
    assert problems(ready(project, text)) == [
        "lane agree-tests: explainer model no-such-model has no price; add it to airlock_engine/prices.json"]


def test_an_explainer_cap_above_the_runs_cost_limit_is_refused(project):
    text = AGREE.replace("readers: [", "explain: {model: claude-sonnet-5-5, usd: 5.00}\n      readers: [")
    assert problems(ready(project, text)) == [
        "lane agree-tests: explain.usd ($5.00) is above ticket_usd ($2.00); the explainer could never start"]
