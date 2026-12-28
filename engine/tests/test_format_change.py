"""What changed between two answer formats, as the short list a checker is handed."""
from airlock_engine.format_change import listed


def thing(kind, required=("kind",), **fields):
    return {"type": "object", "properties": {"kind": {"const": kind}, **fields}, "required": list(required)}


def test_a_new_field_is_named_with_its_place_and_what_it_holds():
    before = {"properties": {"items": {"oneOf": [thing("ball"), thing("hoop")]}}}
    after = {"properties": {"items": {"oneOf": [thing("hoop"), thing("ball", size={"type": "integer"})]}}}
    assert listed(before, after) == '/properties/items/oneOf[{"kind": "ball"}]/properties/size\n    new: {"type": "integer"}\n'


def test_the_same_change_in_several_places_is_one_entry_that_names_them_all():
    before = {"in": {"enum": ["red", "blue"]}, "out": {"enum": ["red", "blue"]}}
    after = {"in": {"enum": ["red", "blue", "green"]}, "out": {"enum": ["green", "red", "blue"]}}
    assert listed(before, after) == '/in/enum\n/out/enum\n    new among them: "green"\n'


def test_a_large_new_object_is_given_by_its_fields_and_those_it_need_not_have_are_marked():
    added = thing("ball", ("kind", "size"), size={"type": "integer", "description": "how wide it is, " * 12}, note={})
    assert listed({"oneOf": []}, {"oneOf": [added]}) == (
        '/oneOf\n    new among them: an object with {"kind": "ball"}, its fields: kind, size, note?\n')


def test_a_field_taken_away_a_changed_limit_and_a_field_now_required_are_each_named():
    before = {"properties": {"a": {"maximum": 5}, "b": {}}, "required": ["b"]}
    after = {"properties": {"a": {"maximum": 9}}, "required": ["a"]}
    assert listed(before, after) == ("/properties/a/maximum\n    was 5, is now 9\n/properties/b\n    taken away: {}\n"
                                     '/required\n    no longer among them: "b"\n/required\n    new among them: "a"\n')


def test_no_difference_is_left_out_of_the_list():
    before = {"a": 1, "b": [1, 2], "c": {"enum": ["x", "y"]}, "d": "word " * 100, "e": True, "f": {"g": None}}
    for key, value in {"a": 1.0, "b": [2, 1], "c": {"enum": ["y", "x"]}, "d": "word " * 100 + "end", "e": 1,
                       "f": {"g": False}}.items():
        assert listed(before, before | {key: value}).startswith(f"/{key}"), key
    assert listed(before, dict(reversed(before.items()))) == ""
