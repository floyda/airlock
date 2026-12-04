from airlock_harness.compare import matches
from airlock_harness.models import Match

NOWHERE: dict[str, bytes] = {}


def m(**form) -> Match:
    return Match.model_validate(form)


def test_exact_compares_bytes():
    assert matches(m(exact="a\n"), b"a\n", NOWHERE) is None
    assert matches(m(exact="a\n"), b"a", NOWHERE) == "differs from the expected text"


def test_json_ignores_member_order_and_whitespace():
    want = m(json={"a": 1, "b": [1, 2, {"c": None}]})
    assert matches(want, b'{ "b": [1, 2, {"c": null}],\n "a": 1 }\n', NOWHERE) is None
    assert matches(want, b'{"a": 1, "b": [2, 1, {"c": null}]}', NOWHERE) == "differs from the expected JSON"


def test_json_keeps_types_apart():
    assert matches(m(json={"n": 1}), b'{"n": true}', NOWHERE)
    assert matches(m(json={"n": "1"}), b'{"n": 1}', NOWHERE)
    assert matches(m(json={"n": None}), b'{"n": 0}', NOWHERE)
    assert matches(m(json={"n": 1}), b'{"n": 1.0}', NOWHERE) is None


def test_output_that_is_not_json_fails_with_a_reason():
    for actual in (b"\xff\xfe", b"", b"not json", b"[" * 200_000):
        assert matches(m(json={}), actual, NOWHERE) == "is not JSON"


def test_deeply_nested_json_fails_with_a_reason_and_does_not_raise():
    assert matches(m(json={}), b"[" * 5_000 + b"]" * 5_000, NOWHERE) == "differs from the expected JSON"


def test_bytes_that_are_not_text_fail_an_exact_match_without_raising():
    assert matches(m(exact="a"), b"\xff", NOWHERE) == "differs from the expected text"


def test_file_compares_with_the_fixture():
    fixtures = {"want.bin": b"\x00\x01"}
    assert matches(m(file="want.bin"), b"\x00\x01", fixtures) is None
    assert matches(m(file="want.bin"), b"\x00", fixtures) == "differs from the expected file"


def test_nan_infinity_and_repeated_keys_are_not_json():
    for actual in (b"NaN", b'{"n": Infinity}', b"[-Infinity]", b'{"a": 1, "a": 1}', b'{"x": {"a": 1, "a": 2}}'):
        assert matches(m(json={"a": 1}), actual, NOWHERE) == "is not JSON", actual


def test_not_empty_matches_any_output_at_all():
    assert matches(m(not_empty=True), b"usage: x\n", NOWHERE) is None
    assert matches(m(not_empty=True), b"\xff", NOWHERE) is None
    assert matches(m(not_empty=True), b"", NOWHERE) == "is empty"
