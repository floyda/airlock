"""Comparing readers' answers on the host: parsed strictly, checked against the format in a child process with a
time bound, and equal only as JSON values. Nothing a reader wrote is run."""
import json
import socket
import threading
import time

import pytest

from airlock_engine import compare


def parsed(text: str | bytes | None):
    return compare.parse(text.encode() if isinstance(text, str) else text)


@pytest.mark.parametrize("one, other", [
    ('{"a": 1, "b": [1, 2]}', '{ "b" : [1,2],\n "a":1 }'),
    ('1', '1.0'),
    ('100', '1e2'),
    ('0.1', '0.10'),
    ('{"x": -0}', '{"x": 0}'),
    ('"text"', '"text"'),
    ('null', 'null'),
])
def test_answers_equal_as_json_values_agree_whatever_their_key_order_or_spacing(one, other):
    result = compare.compare({"c1": [parsed(one), parsed(other)]})
    assert json.loads(compare.dumps(result.agreed)) == {"c1": json.loads(one)}
    assert result.disagreed == [] and result.undecided == 0


@pytest.mark.parametrize("one, other", [
    ('true', '1'), ('false', '0'), ('"1"', '1'), ('[1, 2]', '[2, 1]'), ('{"a": null}', '{}'),
    ('0.1', '0.1000000000000000055511151231257827'),
])
def test_answers_that_differ_as_json_values_do_not_agree(one, other):
    result = compare.compare({"c1": [parsed(one), parsed(other)]})
    assert result.agreed is None and [each["case"] for each in result.disagreed] == ["c1"]


def test_every_case_must_agree_across_every_reader():
    result = compare.compare({"c1": [parsed("1"), parsed("1"), parsed("1")],
                              "c2": [parsed("2"), parsed("2"), parsed("3")]})
    assert result.agreed is None
    (only,) = result.disagreed
    assert only["case"] == "c2"
    assert [each.get("answer") for each in only["readers"]] == [2, 2, 3]


@pytest.mark.parametrize("data, reason", [
    (None, "missing"),
    (b"x" * (64 * 1024 + 1), "too_large"),
    (b"{not json", "not_json"),
    (b'{"a": 1, "a": 2}', "not_json"),
    (b"NaN", "not_json"),
    (b'{"a": Infinity}', "not_json"),
    (b"\xff\xfe", "not_json"),
    (b"[" * 100_000 + b"]" * 100_000, "too_large"),
    (b"[" * 30_000 + b"]" * 30_000, "not_json"),
    (b"", "not_json"),
])
def test_an_answer_that_is_missing_too_large_or_not_json_fails_that_case_for_that_reader(data, reason):
    answer = compare.parse(data)
    assert answer == compare.Refused(reason)
    result = compare.compare({"c1": [parsed("1"), answer]})
    assert result.agreed is None
    assert result.disagreed[0]["readers"][1] == {"reader": 2, "refused": reason}


def test_a_case_marked_undecided_does_not_agree_and_its_paragraph_is_kept():
    words = "The specification does not say whether a parcel of exactly 2 kg is light or heavy."
    result = compare.compare({"c1": [parsed(json.dumps({"undecided": words})), parsed("1")],
                              "c2": [parsed(json.dumps({"undecided": "x"})), parsed(json.dumps({"undecided": "x"}))]})
    assert result.agreed is None and result.undecided == 2
    assert result.disagreed[0]["readers"][0] == {"reader": 1, "undecided": words}
    assert [each["case"] for each in result.disagreed] == ["c1", "c2"]


@pytest.mark.parametrize("text", ['{"undecided": ""}', '{"undecided": 3}', '{"undecided": "x", "also": 1}',
                                  json.dumps({"undecided": "x" * 2001})])
def test_anything_but_one_short_undecided_paragraph_is_an_ordinary_answer(text):
    assert isinstance(parsed(text), compare.Value)


SCHEMA = {"type": "object", "required": ["total"], "properties": {"total": {"type": "integer", "minimum": 0}},
          "additionalProperties": False}


def test_an_answer_not_in_the_format_fails_that_case_for_that_reader():
    with compare.FormatChecker(SCHEMA) as checker:
        good, bad = parsed('{"total": 3}'), parsed('{"total": -1}')
        assert checker.check(good) == good
        assert checker.check(bad) == compare.Refused("not_in_format")
        assert checker.check(parsed('{"total": 3.0}')) == parsed('{"total": 3.0}')   # 3.0 is an integer in JSON Schema
        undecided = parsed('{"undecided": "the spec is silent"}')
        assert checker.check(undecided) == undecided   # never held to the format
        assert checker.check(compare.Refused("missing")) == compare.Refused("missing")


def test_a_pattern_that_would_run_too_long_fails_that_case_within_the_time_bound_and_the_next_is_checked():
    slow = {"type": "string", "pattern": "^(a+)+$"}
    with compare.FormatChecker(slow, seconds=1.0) as checker:
        started = time.monotonic()
        assert checker.check(compare.Value("a" * 40 + "!")) == compare.Refused("format_check_ran_over")
        assert time.monotonic() - started < 5
        assert checker.check(compare.Value("aaaa")) == compare.Value("aaaa")
        assert checker.check(compare.Value("b")) == compare.Refused("not_in_format")


def test_the_format_s_references_are_never_fetched():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(3)
    asked: list[bool] = []

    def accept() -> None:
        try:
            listener.accept()
            asked.append(True)
        except OSError:
            pass

    waiting = threading.Thread(target=accept)
    waiting.start()
    outside = {"$ref": f"http://127.0.0.1:{listener.getsockname()[1]}/answer.json"}
    with compare.FormatChecker(outside) as checker:
        assert checker.check(compare.Value(1)) == compare.Refused("not_in_format")
    waiting.join()
    listener.close()
    assert asked == []


def test_the_format_check_is_closed_on_every_way_out():
    checker = compare.FormatChecker(SCHEMA)
    with pytest.raises(RuntimeError):
        with checker:
            process = checker._process
            raise RuntimeError("a stage went wrong")
    assert not process.is_alive()


def test_an_agreed_result_holds_each_case_s_value_as_parsed_and_no_more():
    result = compare.compare({"c2": [parsed('{"n": 1.0}'), parsed('{"n": 1}')], "c1": [parsed('"x"'), parsed('"x"')]})
    assert result.agreed == {"c1": "x", "c2": {"n": 1.0}} and list(result.agreed) == ["c1", "c2"]


def test_a_lone_surrogate_in_an_answer_is_not_json_and_never_reaches_a_file():
    assert parsed('{"x": "\\ud800"}') == compare.Refused("not_json")
    assert parsed('"\\ud83d\\ude00"') == compare.Value("\U0001F600")   # a pair is one character, and is kept


def test_agreed_answers_are_written_exactly_as_the_reader_gave_them_never_through_a_float():
    result = compare.compare({"c1": [parsed("0.10000000000000000001"), parsed("0.100000000000000000010")],
                              "c2": [parsed("1e400"), parsed("1E+400")]})
    written = compare.dumps(result.agreed)
    assert '"c1": 0.10000000000000000001' in written and "Infinity" not in written and "inf" not in written.lower()
    assert json.loads(written, parse_float=str)["c1"] == "0.10000000000000000001"
    assert compare.dumps({"a": [True, None, "x\n", 3]}) == json.dumps({"a": [True, None, "x\n", 3]}, indent=1,
                                                                       ensure_ascii=False)
