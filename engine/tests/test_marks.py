"""The marks of a change to the rules: the change is cut into edits, each with a name of its own, and the marks must
have an entry for every one."""
import json

import pytest
from airlock_engine import marks

BEFORE = b"# Rules\n\nA job waits two hours.\n\nA job costs five.\n\nThe end.\n"


def names(found):
    return [each.name for each in found]


def test_each_unbroken_passage_of_changed_lines_is_one_edit_with_its_first_words():
    after = BEFORE.replace(b"two hours", b"three hours").replace(b"The end.", b"The end.\nTruly.\nYes.")
    found = marks.edits({"SPEC.md": BEFORE}, {"SPEC.md": after})
    assert [each.words for each in found] == ["A job waits three hours.", "Truly. Yes."]
    assert all(marks.NAME.fullmatch(each) for each in names(found)) and len(set(names(found))) == 2


def test_an_edit_keeps_its_name_when_another_part_of_the_file_changes_and_loses_it_when_its_own_words_do():
    one = marks.edits({"SPEC.md": BEFORE}, {"SPEC.md": BEFORE.replace(b"five", b"six")})
    both = marks.edits({"SPEC.md": BEFORE}, {"SPEC.md": b"New first line.\n" + BEFORE.replace(b"five", b"six")})
    other = marks.edits({"SPEC.md": BEFORE}, {"SPEC.md": BEFORE.replace(b"five", b"seven")})
    assert names(one)[0] in names(both) and names(one) != names(other)


def test_blank_lines_and_spaces_are_no_edit():
    after = BEFORE.replace(b"\n\nA job costs", b"\n\n\nA  job   costs")
    assert marks.edits({"SPEC.md": BEFORE}, {"SPEC.md": after}) == []


def test_the_same_words_changed_twice_have_two_names():
    was = b"a\nold\nb\nold\nc\n"
    found = names(marks.edits({"S": was}, {"S": was.replace(b"old", b"new")}))
    assert len(found) == 2 and found[1] == f"{found[0]}-2"


def test_a_removed_passage_a_new_file_a_removed_one_and_one_that_is_not_text_are_edits():
    found = marks.edits({"SPEC.md": BEFORE, "gone.md": b"words\n", "pic": b"\xff\x00"},
                        {"SPEC.md": BEFORE.replace(b"A job costs five.\n", b""), "new.md": b"more\n", "pic": b"\xff\x01"})
    assert [(each.where, each.words) for each in found] == [
        ("SPEC.md", "A job costs five."), ("gone.md", "words"), ("new.md", "more"), ("pic", "a file that is not text")]


def test_a_changed_answer_format_is_one_edit():
    found, = marks.format_edit(b"added: properties/wage\n")
    assert found.where == marks.FORMAT and marks.format_edit(b"") == []


def write(tmp_path, said):
    path = tmp_path / marks.FILE
    path.write_text(said if isinstance(said, str) else json.dumps(said))
    return path


def entry(**said):
    return {"edits": [{"edit": "3f9a1c", "places": ["moments:wageOf"], "why": "pay", **said}], "refused_inputs": False}


def test_marks_that_are_not_there_are_none_and_good_ones_give_their_places(tmp_path):
    assert marks.load(tmp_path / marks.FILE) is None
    found = marks.load(write(tmp_path, entry()))
    edit = marks.Edit("3f9a1c", "SPEC.md", "x")
    other = marks.Edit("aaaaaa", "SPEC.md", "y")
    assert found.places([edit]) == ["moments:wageOf"] and found.missing([edit, other]) == [other]
    assert found.places([other]) == []   # an entry for an edit that is not in the change is not used


@pytest.mark.parametrize("said, words", [
    ("not json", "not JSON"),
    ([], "not of this form"),
    ({"edits": []}, "not of this form"),
    ({"edits": [], "refused_inputs": "no"}, "true or false"),
    (entry(places=[]) | {}, None),
    (entry(places=[], why=" "), "no place"),
    (entry(places=["wageOf"]), "file:function"),
    (entry(places="moments:wageOf"), "places is a list"),
    (entry(edit="wage"), "the name airlock check gives it"),
    (entry(extra=1), "each entry has"),
    ({"edits": entry()["edits"] * 2, "refused_inputs": False}, "two entries"),
])
def test_marks_of_another_form_are_refused_in_words(tmp_path, said, words):
    path = write(tmp_path, said)
    if words is None:
        assert marks.load(path) is not None   # no place, and a reason
        return
    with pytest.raises(marks.MarksError, match=words):
        marks.load(path)
