"""Done-when 1: the toy's hidden tests pass on the good build and every broken build fails, in a validator sandbox."""
import json
import shutil
from pathlib import Path

import pytest

from airlock_sandbox import launcher, openshell

pytestmark = pytest.mark.sandbox

TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"


def validate(tmp_path, **over):
    args = dict(source=TOY / "product", build_cmd="sh build.sh", built_dir="out",
                holdouts=TOY / "holdouts", out=tmp_path / "result", label="toy", mutants=True)
    return launcher.validate(**(args | over))


def no_sandboxes_left() -> bool:
    return "airlock-build" not in (listing := openshell._checked("sandbox", "list").stdout.decode()) \
        and "airlock-test" not in listing


def test_the_toy_passes_and_its_broken_builds_are_caught(tmp_path):
    assert validate(tmp_path) == 0
    card = json.loads((tmp_path / "result" / "scorecard.json").read_text())
    assert set(card["criteria"].values()) == {"met"} and card["build_label"] == "toy"
    report = json.loads((tmp_path / "result" / "mutants.json").read_text())
    assert report["ok"] is True and all(b["caught"] for b in report["broken"])
    assert no_sandboxes_left()


def test_the_build_stage_cannot_see_the_hidden_tests(tmp_path):
    # The build command itself checks: it fails if the hidden tests are present.
    assert validate(tmp_path, build_cmd="test ! -e /sandbox/holdouts && sh build.sh", mutants=False) == 0


def test_a_broken_build_is_not_met_through_the_whole_path(tmp_path):
    source = tmp_path / "product"
    shutil.copytree(TOY / "product", source, ignore=shutil.ignore_patterns("out"))
    text = (source / "src" / "convert.py").read_text().replace("ROUND_HALF_UP", "ROUND_HALF_EVEN")
    (source / "src" / "convert.py").write_text(text)
    assert validate(tmp_path, source=source, mutants=False) == 1
    card = json.loads((tmp_path / "result" / "scorecard.json").read_text())
    assert card["criteria"]["AC-02"] == "not_met"


def test_a_failing_build_command_is_reported_and_cleaned_up(tmp_path):
    with pytest.raises(launcher.BuildFailed):
        validate(tmp_path, build_cmd="exit 5")
    assert not (tmp_path / "result" / "scorecard.json").exists()
    assert no_sandboxes_left()
