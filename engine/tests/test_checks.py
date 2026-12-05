from airlock_engine import checks
from conftest import LANES, TICKET


def test_a_good_project_has_no_problems(project):
    assert checks.problems(project / "lanes.yaml") == []


def test_every_kind_of_problem_is_reported_in_one_go(project):
    text = LANES.replace("holdouts:   holdouts", "holdouts:   nowhere")
    text = text.replace("- {stage: prepare}", "- {stage: polish}")
    text = text.replace("max_turns: 5", "max_turns: none")
    (project / "lanes.yaml").write_text(text)
    found = checks.problems(project / "lanes.yaml")
    assert any("holdouts" in p for p in found)
    assert any("graph default" in p and "unknown stage polish" in p for p in found)
    assert any("graph default" in p and "max_turns" in p for p in found)


def test_a_ticket_is_checked_against_the_hidden_tests(project):
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("T-001", "T-002").replace("AC-02", "AC-09"))
    (project / "tickets" / "T-003.md").write_text("no header\n")
    found = checks.problems(project / "lanes.yaml")
    assert found == ["T-002.md: gate names AC-09, which has no hidden tests",
                     "T-003.md: needs a header between two lines of ---"]


def test_a_file_that_does_not_load_reports_only_that(project):
    (project / "lanes.yaml").write_text(LANES.replace("version: 1", "version: 9"))
    found = checks.problems(project / "lanes.yaml")
    assert len(found) == 1 and "version" in found[0]


def test_a_misshapen_graph_is_reported_with_its_name(project):
    (project / "lanes.yaml").write_text(LANES.replace("      max: iterations\n", "      max: iterations\n      colour: blue\n"))
    found = checks.problems(project / "lanes.yaml")
    assert any(p.startswith("graph default") and "colour" in p for p in found)
