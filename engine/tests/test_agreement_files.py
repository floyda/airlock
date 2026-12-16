"""An agreement lane's chunks, cases and answer format, as the host reads and checks them."""
import json
import os

import pytest

from airlock_engine import agreement_files as files


def chunk(tmp_path, *names: str, name: str = "chunk-01"):
    folder = tmp_path / "cases" / name
    folder.mkdir(parents=True, exist_ok=True)
    for each in names:
        (folder / each).write_text(f"input of {each}\n")
    return tmp_path / "cases"


def test_the_chunks_are_the_folders_in_the_cases_folder_in_name_order(tmp_path):
    cases = chunk(tmp_path, "a", name="chunk-02")
    chunk(tmp_path, "a", name="chunk-01")
    (cases / "answer.schema.json").write_text("{}")
    os.symlink(cases / "chunk-01", cases / "chunk-00")
    (cases / ".git").mkdir()
    assert files.chunks(cases) == ["chunk-01", "chunk-02"]


def test_a_chunk_s_cases_are_its_files_by_id_in_id_order(tmp_path):
    cases = chunk(tmp_path, "case-2.txt", "case-1.txt")
    assert [ident for ident, _ in files.case_files(cases, "chunk-01")] == ["case-1.txt", "case-2.txt"]


@pytest.mark.parametrize("make, says", [
    (lambda folder: os.symlink(folder / "a", folder / "b"), "chunk chunk-01: b is a link"),
    (lambda folder: (folder / "sub").mkdir(), "chunk chunk-01: sub is not a file; a case is one file, directly in its chunk"),
    (lambda folder: (folder / "a b").write_text("x"), "chunk chunk-01: a case's name is 1 to 64 characters"),
    (lambda folder: (folder / "big").write_bytes(b"x" * (64 * 1024 + 1)), "chunk chunk-01: big is over 64 KB"),
    (lambda folder: os.mkfifo(folder / "pipe"), "chunk chunk-01: pipe is not a file"),
])
def test_a_chunk_with_anything_but_plain_small_well_named_files_is_refused(tmp_path, make, says):
    cases = chunk(tmp_path, "a")
    make(cases / "chunk-01")
    with pytest.raises(files.CasesError) as caught:
        files.case_files(cases, "chunk-01")
    assert str(caught.value).startswith(says)


def test_a_chunk_of_more_than_a_thousand_cases_or_of_none_is_refused(tmp_path):
    cases = chunk(tmp_path, *[f"c{n:04}" for n in range(1001)])
    with pytest.raises(files.CasesError, match="more than 1000 cases"):
        files.case_files(cases, "chunk-01")
    chunk(tmp_path, name="empty")
    with pytest.raises(files.CasesError, match="holds no case"):
        files.case_files(cases, "empty")
    assert len(files.case_files(chunk(tmp_path, *[f"c{n:04}" for n in range(1000)], name="full"), "full")) == 1000


def test_a_case_over_64_kb_is_refused_when_the_lane_sets_no_case_kb(tmp_path):
    cases = chunk(tmp_path)
    (cases / "chunk-01" / "big").write_bytes(b"x" * (64 * 1024 + 1))
    with pytest.raises(files.CasesError) as caught:
        files.case_files(cases, "chunk-01", files.Limits())
    assert caught.value.reason == "chunk chunk-01: a case is over 64 KB" and "big" in str(caught.value)
    (cases / "chunk-01" / "big").write_bytes(b"x" * (64 * 1024))
    assert [ident for ident, _ in files.case_files(cases, "chunk-01")] == ["big"]


def test_a_case_of_128_kb_is_taken_when_the_lane_sets_case_kb_to_128(tmp_path):
    cases = chunk(tmp_path)
    (cases / "chunk-01" / "big").write_bytes(b"x" * (128 * 1024))
    assert [ident for ident, _ in files.case_files(cases, "chunk-01", files.Limits(case_kb=128))] == ["big"]
    (cases / "chunk-01" / "big").write_bytes(b"x" * (128 * 1024 + 1))
    with pytest.raises(files.CasesError, match="big is over 128 KB"):
        files.case_files(cases, "chunk-01", files.Limits(case_kb=128))


def test_a_chunk_whose_cases_come_to_more_than_chunk_kb_is_refused_naming_the_chunk(tmp_path):
    cases = chunk(tmp_path)
    for n in range(3):
        (cases / "chunk-01" / f"c{n}").write_bytes(b"x" * (128 * 1024))
    with pytest.raises(files.CasesError) as caught:
        files.case_files(cases, "chunk-01", files.Limits(case_kb=128, chunk_kb=383))
    assert str(caught.value).startswith("chunk chunk-01: its cases come to over 383 KB together")
    assert caught.value.reason == "chunk chunk-01: its cases come to over 383 KB together"
    assert len(files.case_files(cases, "chunk-01", files.Limits(case_kb=128, chunk_kb=384))) == 3


def test_a_lane_s_limits_are_its_case_kb_and_chunk_kb():
    class Agree:
        case_kb, chunk_kb = 128, 1024
    assert files.limits(Agree()) == files.Limits(128, 1024)
    assert files.Limits() == files.Limits(64, 384)


def test_a_worker_handed_cases_gets_one_more_turn_for_each_32_kb():
    assert [files.extra_turns(size) for size in (0, 32 * 1024 - 1, 32 * 1024, 128 * 1024, 384 * 1024)] == [0, 0, 1, 4, 12]


@pytest.mark.parametrize("name", ["../x", "x y", ""])
def test_a_chunk_named_outside_the_rule_or_missing_is_refused(tmp_path, name):
    with pytest.raises(files.CasesError):
        files.case_files(chunk(tmp_path, "a"), name)
    with pytest.raises(files.CasesError, match="cannot be read"):
        files.case_files(chunk(tmp_path, "a"), "chunk-09")


def schema(tmp_path, value, raw: bytes | None = None):
    path = tmp_path / "answer.schema.json"
    path.write_bytes(raw if raw is not None else json.dumps(value).encode())
    return path


def test_a_self_contained_format_loads(tmp_path):
    value = {"$defs": {"n": {"type": "integer"}}, "type": "object", "properties": {"total": {"$ref": "#/$defs/n"}}}
    assert files.load_format(schema(tmp_path, value)) == value


@pytest.mark.parametrize("value, raw, says", [
    ({"$ref": "https://example.com/s.json"}, None, "the format has a $ref outside itself"),
    ({"properties": {"x": {"$ref": "other.json#/a"}}}, None, "the format has a $ref outside itself"),
    ({"$dynamicRef": "https://example.com/s.json"}, None, "the format has a $ref outside itself"),
    ({"type": "no-such-type"}, None, "the format is not a valid JSON Schema (2020-12)"),
    (None, b"{not json", "the format is not JSON"),
    (None, b"[1, 2]", "the format is not a JSON Schema"),
    (None, b" " * (1024 * 1024 + 1), "the format is over 1 MB"),
])
def test_a_format_that_reaches_outside_itself_is_not_a_schema_or_is_too_large_is_refused(tmp_path, value, raw, says):
    with pytest.raises(files.FormatError) as caught:
        files.load_format(schema(tmp_path, value, raw))
    assert str(caught.value).startswith(says)


def test_a_format_that_is_a_link_is_refused(tmp_path):
    real = schema(tmp_path, {"type": "object"})
    os.symlink(real, tmp_path / "link.json")
    with pytest.raises(files.FormatError, match="not a regular file"):
        files.load_format(tmp_path / "link.json")
