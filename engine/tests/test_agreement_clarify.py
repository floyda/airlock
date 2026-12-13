"""Feedback on an agreement run becomes part of the specification: the owner's edit and a dated note in
CLARIFICATIONS.md are committed together in the spec's checkout, never pushed, and both readers read the spec again."""
import json

import pytest

from airlock_engine import agreement, clarify, control, forge
from airlock_engine.context import Services
from engine_helpers import FakeSandboxes, answers, edit_spec, git, spec_checkout
from test_agreement import events, project_with

NOTE = "An insured value is written in digits only.\n\nSo 1.0, 1e3 and -0 are not well formed.\n"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box):
    return Services(sandboxes=box, forge=forge.Local())


def handed_back(project, box, *, chunks=("chunk-01",)):
    path = project_with(project, chunks=chunks)
    spec_checkout(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, _ = control.start(path, "agree-tests", "chunk-01", services=services(box))
    assert result == "failed"
    return path, run_id


def noted(project, text: str = NOTE):
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text(text)
    return project.parent / "notes" / "note.md"


def spec_log(project) -> list[str]:
    return git(project / "spec", "log", "--format=%s").splitlines()


def test_feedback_on_an_agreement_run_commits_the_spec_edit_and_the_note_together_and_starts_round_2(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", "Insured values are digits only.")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project), services=services(box)) == ("passed", "")
    assert spec_log(project) == ["An insured value is written in digits only.", "spec"]
    shown = git(project / "spec", "show", "--name-only", "--format=", "HEAD").splitlines()
    assert sorted(shown) == ["CLARIFICATIONS.md", "SPEC.md"]
    assert git(project / "spec", "status", "--porcelain") == ""
    held = (project / "spec" / "CLARIFICATIONS.md").read_text()
    assert held.startswith("# Clarifications\n") and "\n## " in held and held.endswith(NOTE)


def test_the_round_2_readers_are_handed_the_spec_with_the_edit_and_the_note_in_it(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", "Insured values are digits only.")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, noted(project), services=services(box))
    for opened in box.opened[2:]:
        assert "Insured values are digits only." in (opened["root"] / "spec" / "SPEC.md").read_text()
        assert "digits only" in (opened["root"] / "spec" / "CLARIFICATIONS.md").read_text()
        assert not (opened["root"] / "spec" / ".git").exists()


def test_a_second_note_is_added_under_the_first(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    assert control.feedback(path, run_id, noted(project, "First rule.\n"), services=services(box))[0] == "failed"
    edit_spec(project / "spec", "Another rule.")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project, "Second rule.\n"), services=services(box))[0] == "passed"
    held = (project / "spec" / "CLARIFICATIONS.md").read_text()
    assert held.index("First rule.") < held.index("Second rule.") and held.count("\n## ") == 2
    assert spec_log(project) == ["Second rule.", "First rule.", "spec"]


@pytest.mark.parametrize("text", ["case-2 is decided by section 4.\n", "See case-1: it is 3.\n"])
def test_feedback_naming_a_case_id_is_refused_and_changes_nothing(project, box, text):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec")
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, noted(project, text), services=services(box))
    assert "names a case" in caught.value.problems[0]
    assert spec_log(project) == ["spec"] and not (project / "spec" / "CLARIFICATIONS.md").exists()
    assert len(box.opened) == 2


def test_a_case_id_inside_a_longer_word_is_not_a_case_id():
    assert clarify.named_cases("see case-10 and xcase-1", {"case-1"}) == []
    assert clarify.named_cases("as case-1.", {"case-1"}) == ["case-1"]
    assert clarify.named_cases("c02-029 again", {"c02-029.json", "c02-029"}) == ["c02-029"]


def test_feedback_with_no_change_in_the_spec_folder_is_refused_and_changes_nothing(project, box):
    path, run_id = handed_back(project, box)
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, noted(project), services=services(box))
    assert "edit the specification first" in caught.value.problems[0]
    assert spec_log(project) == ["spec"] and len(box.opened) == 2


def test_feedback_on_a_spec_folder_outside_a_git_checkout_is_refused(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "failed"
    edit_spec(project / "spec")
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, noted(project), services=services(box))
    assert "not in a git checkout" in caught.value.problems[0]
    assert not (project / "spec" / "CLARIFICATIONS.md").exists()


def test_feedback_on_a_checkout_that_is_not_on_a_branch_is_refused(project, box):
    path, run_id = handed_back(project, box)
    git(project / "spec", "checkout", "-q", "--detach")
    edit_spec(project / "spec")
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, noted(project), services=services(box))
    assert "not on a branch" in caught.value.problems[0]


def test_changes_outside_the_spec_folder_are_not_in_the_commit(project, box, tmp_path):
    path = project_with(project)
    # The spec is a folder inside a larger checkout, beside a file the owner is also editing.
    repo = project / "spec"
    spec_checkout(repo)
    (repo / "inner").mkdir()
    (repo / "inner" / "SPEC.md").write_text("# inner spec\n")
    (repo / "elsewhere.md").write_text("draft\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "inner")
    text = (project / "lanes.yaml").read_text().replace("spec:    spec", "spec:    spec/inner")
    assert text != (project / "lanes.yaml").read_text()
    (project / "lanes.yaml").write_text(text)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "failed"
    edit_spec(repo / "inner")
    (repo / "elsewhere.md").write_text("draft, changed\n")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, noted(project), services=services(box))
    shown = git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert sorted(shown) == ["inner/CLARIFICATIONS.md", "inner/SPEC.md"]
    assert git(repo, "status", "--porcelain") == "M elsewhere.md"


def test_a_failed_commit_leaves_the_note_file_and_the_owner_s_edit_as_they_were_and_starts_no_round(project, box,
                                                                                                    monkeypatch):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec")
    before = (project / "spec" / "SPEC.md").read_text()
    real = clarify.gitio.git

    def refuses(*args, **kw):
        if args and args[0] == "commit":
            raise clarify.gitio.GitError("git commit failed: refused for the test")
        return real(*args, **kw)

    monkeypatch.setattr(clarify.gitio, "git", refuses)
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, noted(project), services=services(box))
    assert "could not be committed" in caught.value.problems[0]
    assert not (project / "spec" / "CLARIFICATIONS.md").exists()
    assert (project / "spec" / "SPEC.md").read_text() == before
    assert real("diff", "--cached", "--name-only", cwd=project / "spec") == ""
    assert spec_log(project) == ["spec"] and len(box.opened) == 2
    assert not [each for each in events(project, run_id) if each.kind == "feedback"]


def test_the_ledger_records_the_commit_and_the_new_spec_hash(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, noted(project), services=services(box))
    (given,) = [each.body for each in events(project, run_id) if each.kind == "feedback"]
    made = given["clarified"]
    assert made["commit"] == git(project / "spec", "rev-parse", "HEAD")
    assert made["before"] == git(project / "spec", "rev-parse", "HEAD~1")
    assert sorted(made["files"]) == ["CLARIFICATIONS.md", "SPEC.md"]
    agreed = json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())
    assert made["spec_hash"] == agreed["spec_hash"]


def test_feedback_lists_the_chunks_the_new_spec_hash_makes_stale(project, box):
    path = project_with(project, chunks=("chunk-01", "chunk-02", "chunk-03"))
    spec_checkout(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    assert control.start(path, "agree-tests", "chunk-02", services=services(box))[1] == "passed"
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, _ = control.start(path, "agree-tests", "chunk-01", services=services(box))
    assert result == "failed"
    edit_spec(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, noted(project), services=services(box))
    (given,) = [each.body for each in events(project, run_id) if each.kind == "feedback"]
    assert given["clarified"]["stale"] == ["chunk-02"]   # chunk-01 is agreed again; chunk-03 was never agreed


def test_the_commit_message_is_the_note_s_first_line_without_heading_marks():
    assert clarify.subject("\n## Insured values\n\nmore\n") == "Insured values"
    assert clarify.subject("   \n") == clarify.MESSAGE
    assert len(clarify.subject("x" * 200)) == clarify.MAX_SUBJECT


def test_the_date_heading_names_the_day_and_nothing_else():
    assert clarify.date_words(1765584000.0) == "13 December 2025"


def test_stale_chunks_skips_chunks_never_agreed(project):
    lane = type("Lane", (), {"cases": project / "cases", "answers": project / "answers"})()
    (project / "cases" / "chunk-01").mkdir(parents=True)
    assert agreement.stale_chunks(lane, "sha256:00") == []


def test_the_command_prints_the_commit_and_the_stale_chunks_and_says_nothing_was_pushed(project, box, capsys):
    from airlock_engine import cli
    from airlock_engine.ledger import Ledger
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    spec_checkout(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    control.start(path, "agree-tests", "chunk-02", services=services(box))
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, _, _ = control.start(path, "agree-tests", "chunk-01", services=services(box))
    edit_spec(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, noted(project), services=services(box))
    capsys.readouterr()
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        cli._clarified(ledger, run_id)
    finally:
        ledger.close()
    said = capsys.readouterr().out
    assert git(project / "spec", "rev-parse", "HEAD")[:12] in said and "nothing was pushed" in said
    assert said.rstrip().endswith("agree them again: chunk-02")
