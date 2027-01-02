"""The toy's agreement lane: a chunk of cases a reader can answer from the toy's spec alone, and a format the toy's own
program fits. Nothing here calls a model; the toy's real agreement run is engine/tests/test_real_toy_agree.py."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from airlock_engine import agreement_files, compare, lanes
from airlock_engine.checks import _agreement_problems

TOY = Path(__file__).resolve().parents[1]
CASES = TOY / "agree" / "cases"


def test_the_toy_s_lane_file_has_an_agreement_lane_with_two_readers_on_two_models():
    lane = lanes.load(TOY / "lanes.yaml").agree["agree-tests"]
    models = [each.model for each in lane.agree.readers]
    assert len(models) == 2 and len(set(models)) == 2
    assert lane.agree.spec == TOY / "spec" and lane.agree.cases == CASES


def test_the_toy_s_agreement_lane_has_nothing_check_would_refuse_beyond_a_missing_credential():
    config = lanes.load(TOY / "lanes.yaml")
    assert _agreement_problems(config, None, False) == []
    found = [each for each in lanes.problems(config) if each.startswith("lane agree-tests")]
    assert all("credential file not found" in each for each in found), found


def test_the_toy_s_chunk_and_format_can_be_handed_to_a_reader():
    assert agreement_files.chunks(CASES) == ["chunk-01"]
    assert len(agreement_files.case_files(CASES, "chunk-01")) == 8
    agreement_files.load_format(TOY / "agree" / "answer.schema.json")


def test_every_case_of_the_toy_s_is_in_the_shape_a_case_writer_would_be_given():
    shape = agreement_files.load_format(TOY / "agree" / "case.schema.json")
    cases = [json.loads(path.read_text()) for _, path in agreement_files.case_files(CASES, "chunk-01")]
    assert compare.all_fit(shape, cases) and not compare.all_fit(shape, [{"args": []}])


@pytest.fixture(scope="module")
def convert(tmp_path_factory):
    source = tmp_path_factory.mktemp("toy") / "product"
    shutil.copytree(TOY / "product", source, ignore=shutil.ignore_patterns("out"))
    subprocess.run(["sh", "build.sh"], cwd=source, check=True)
    return source / "out" / "bin" / "convert"


def answer(convert, case: dict, folder: Path) -> dict:
    """What the toy's own program does for a case, in the answer format."""
    said = case["rates_command"]
    log = folder / "asked"
    script = folder / "rates"
    script.write_text(f"#!/bin/sh\necho x >> '{log}'\nprintf %s {json.dumps(said['stdout'])}\nexit {said['exit']}\n")
    script.chmod(0o755)
    ran = subprocess.run([str(convert), *case["args"]], capture_output=True, text=True,
                         env={"PATH": os.environ["PATH"], "RATES_CMD": str(script)})
    return {"exit": ran.returncode, "stdout": json.loads(ran.stdout) if ran.stdout else None,
            "rates_command_run": log.exists()}


def test_the_toy_s_own_program_gives_an_answer_in_the_format_for_every_case(convert, tmp_path):
    schema = agreement_files.load_format(TOY / "agree" / "answer.schema.json")
    exits = set()
    with compare.FormatChecker(schema) as checker:
        for ident, path in agreement_files.case_files(CASES, "chunk-01"):
            folder = tmp_path / ident
            folder.mkdir()
            said = answer(convert, json.loads(path.read_text()), folder)
            exits.add(said["exit"])
            value = compare.Value(said)
            assert checker.check(value) == value, (ident, said)
    assert exits == {0, 1, 2}   # the chunk covers a conversion, no rate, and a usage error
