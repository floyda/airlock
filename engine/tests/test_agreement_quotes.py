"""Feedback on an agreement run may not quote a case's input word for word, in the note or in a line the edit adds to
the spec folder: every later worker reads the specification, and could fit its code to that one case (airlock#39).
The refusal names the file and line, never the case or the text."""
import json

import pytest
from airlock_engine import checks, clarify, control, forge
from airlock_engine.context import Services
from engine_helpers import FakeSandboxes, answers, edit_spec, git, spec_checkout
from test_agreement import project_with

CODE = "ab12x00123"
SPOKEN = "a parcel left with a neighbour"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box):
    return Services(sandboxes=box, forge=forge.Local())


def handed_back(project, box, *, quote_min: int | None = None):
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    if quote_min is not None:
        text = path.read_text()
        assert "      readers:" in text
        path.write_text(text.replace("      readers:", f"      quote_min: {quote_min}\n      readers:", 1))
    cases = project / "cases"
    (cases / "chunk-01" / "case-1").write_text(json.dumps({"code": CODE, "country": "GB", "service": "express"}))
    (cases / "chunk-01" / "case-2").write_text(json.dumps({"code": "zz99", "service": "express"}))
    (cases / "chunk-02" / "case-1").write_text(f"  {SPOKEN}  \nshort\n")
    (project / "spec" / "SPEC.md").write_text((project / "spec" / "SPEC.md").read_text()
                                             + "\nA service is economy, standard or express.\n")
    spec_checkout(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, _ = control.start(path, "agree-tests", "chunk-01", services=services(box))
    assert result == "failed"
    return path, run_id


def noted(project, text: str):
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text(text)
    return project.parent / "notes" / "note.md"


def refused(path, run_id, note, box) -> str:
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, note, services=services(box))
    [said] = caught.value.problems
    return said


def nothing_committed(project, box):
    assert git(project / "spec", "log", "--format=%s").splitlines() == ["spec"]
    assert not (project / "spec" / "CLARIFICATIONS.md").exists()
    assert len(box.opened) == 2


def test_a_note_that_quotes_a_case_s_input_word_for_word_is_refused_naming_the_note_s_line_and_neither_the_case_nor_the_text(
        project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", "A code is ten letters and digits.")
    said = refused(path, run_id, noted(project, f"Codes are refused.\n\nFor example {CODE} is refused.\n"), box)
    assert said.startswith("the note's line 3 quotes a case's input word for word.")
    assert said.endswith("nothing was changed")
    assert CODE not in said and "case-1" not in said and "chunk-01" not in said
    nothing_committed(project, box)
    assert "A code is ten letters and digits." in (project / "spec" / "SPEC.md").read_text()


def test_a_spec_edit_whose_added_line_quotes_a_case_s_input_is_refused_naming_the_file_and_line_and_nothing_is_committed(
        project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", f"The code {CODE} is refused.")
    lines = (project / "spec" / "SPEC.md").read_text().splitlines()
    number = lines.index(f"The code {CODE} is refused.") + 1
    said = refused(path, run_id, noted(project, "Codes are refused.\n"), box)
    assert said.startswith(f"spec/SPEC.md line {number} quotes a case's input word for word.")
    assert CODE not in said and "case-1" not in said
    nothing_committed(project, box)
    assert f"The code {CODE} is refused." in (project / "spec" / "SPEC.md").read_text()
    assert git(project / "spec", "status", "--porcelain") == "M SPEC.md"


def test_a_case_from_another_chunk_counts_as_much_as_the_run_s_own(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", f"When {SPOKEN}, say so.")
    said = refused(path, run_id, noted(project, "Neighbours.\n"), box)
    assert said.startswith("spec/SPEC.md line ") and SPOKEN not in said


def test_a_removed_line_that_quoted_a_case_is_not_refused(project, box):
    path, run_id = handed_back(project, box)
    spec = project / "spec" / "SPEC.md"
    spec.write_text(spec.read_text() + f"\nThe code {CODE} is refused.\n")
    git(project / "spec", "commit", "-q", "-am", "an example")
    spec.write_text(spec.read_text().replace(f"\nThe code {CODE} is refused.\n", "\nA code is refused.\n"))
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project, "No example.\n"), services=services(box))[0] == "passed"


def test_a_new_untracked_spec_file_is_checked_line_by_line(project, box):
    path, run_id = handed_back(project, box)
    (project / "spec" / "rules").mkdir()
    (project / "spec" / "rules" / "codes.md").write_text("# Codes\n\nA code is refused\nunless, say, " + CODE + "\n")
    said = refused(path, run_id, noted(project, "Codes.\n"), box)
    assert said.startswith("spec/rules/codes.md line 4 quotes")
    nothing_committed(project, box)


def test_an_ignored_spec_file_is_checked_too_since_a_worker_is_handed_it(project, box):
    path, run_id = handed_back(project, box)
    (project / "spec" / ".gitignore").write_text("local.md\n")
    (project / "spec" / "local.md").write_text(CODE + "\n")
    said = refused(path, run_id, noted(project, "Codes.\n"), box)
    assert said.startswith("spec/local.md line 1 quotes")


def test_a_spec_file_that_is_not_utf_8_can_neither_hide_a_match_nor_fail_the_check(project, box):
    path, run_id = handed_back(project, box)
    (project / "spec" / "table.bin").write_bytes(b"\xff\xfe" + CODE.encode() + b"\n")
    assert refused(path, run_id, noted(project, "A table.\n"), box).startswith("spec/table.bin line 1 quotes")
    (project / "spec" / "table.bin").write_bytes(b"\xff\xfe\x00 nothing of a case\n")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project, "A table.\n"), services=services(box))[0] == "passed"


def test_a_piece_the_spec_already_held_at_its_last_commit_does_not_count(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", "Only express carries a signature.")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project, "An express parcel.\n"), services=services(box))[0] == "passed"


def test_a_piece_shorter_than_quote_min_does_not_refuse_ordinary_text(project, box):
    path, run_id = handed_back(project, box, quote_min=11)
    edit_spec(project / "spec", f"The code {CODE} is refused; a short one too.")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project, "Codes, short.\n"), services=services(box))[0] == "passed"


@pytest.mark.parametrize("value", [3, 65])
def test_quote_min_outside_4_to_64_is_refused_by_check(project, value):
    path = project_with(project)
    text = path.read_text()
    path.write_text(text.replace("      readers:", f"      quote_min: {value}\n      readers:", 1))
    assert any("quote_min" in each for each in checks.problems(path, ask_meter=False))


def test_a_json_case_gives_its_string_values_and_keys_and_any_other_case_gives_its_trimmed_lines(tmp_path):
    cases = tmp_path / "cases"
    (cases / "chunk-01").mkdir(parents=True)
    (cases / "chunk-01" / "a.json").write_text(json.dumps(
        {"outer": {"inner_key": ["listed value", 12345678, True]}, "top": "plain"}))
    (cases / "chunk-01" / "b").write_text("  first line  \n\tsecond\nab\n")
    assert clarify.case_pieces(cases, 4) == {"outer", "inner_key", "listed value", "plain", "first line", "second"}
    assert clarify.case_pieces(cases, 6) == {"inner_key", "listed value", "first line", "second"}


def test_only_one_case_leaves_out_a_piece_two_cases_share(tmp_path):
    cases = tmp_path / "cases"
    (cases / "chunk-01").mkdir(parents=True)
    (cases / "chunk-01" / "a.json").write_text(json.dumps({"service": "express", "code": CODE}))
    (cases / "chunk-01" / "b.json").write_text(json.dumps({"service": "express"}))
    assert clarify.case_pieces(cases, 6, only_one_case=True) == {CODE}


def test_check_notes_a_spec_folder_that_already_holds_a_case_s_input_and_does_not_refuse_it(project):
    path = project_with(project)
    (project / "cases" / "chunk-01" / "case-1").write_text(json.dumps({"code": CODE}))
    (project / "spec" / "SPEC.md").write_text((project / "spec" / "SPEC.md").read_text() + f"\nSee {CODE}.\n")
    said = [each for each in checks.notes(path) if "quotes a case's input" in each]
    assert len(said) == 1 and said[0].startswith("lane agree-tests: spec/SPEC.md line ")
    assert CODE not in said[0] and "case-1" not in said[0]
    assert not any("quotes a case" in each for each in checks.problems(path, ask_meter=False))


def test_a_feedback_that_quotes_nothing_is_committed_as_today(project, box):
    path, run_id = handed_back(project, box)
    edit_spec(project / "spec", "A code is ten letters and digits.")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, noted(project, "Codes.\n"), services=services(box)) == ("passed", "")
    assert git(project / "spec", "log", "--format=%s").splitlines() == ["Codes.", "spec"]
