"""The toy through the harness on this machine, with no sandbox."""
import shutil
import subprocess
from pathlib import Path

import pytest

from airlock_harness import loader, mutants, scorecard

TOY = Path(__file__).resolve().parents[1]
HOLDOUTS = TOY / "holdouts"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    source = tmp_path_factory.mktemp("toy") / "product"
    shutil.copytree(TOY / "product", source, ignore=shutil.ignore_patterns("out"))
    subprocess.run(["sh", "build.sh"], cwd=source, check=True)
    return source / "out"


def test_the_good_build_meets_every_criterion(built):
    card = scorecard.run_suite(loader.load(HOLDOUTS), built, build_label="good", seed=0)
    failures = [(s.id, s.result, s.reason) for s in card.scenarios if s.result != "pass"]
    assert failures == []
    assert set(card.criteria.values()) == {"met"}
    assert len(card.scenarios) >= 50  # hand-written plus generated


def test_every_broken_build_is_caught(built):
    report = mutants.check(loader.load(HOLDOUTS), built, seed=0)
    assert report["error"] is False
    assert [(b["name"], b["caught"]) for b in report["broken"]] == [("fixed-rate", True), ("half-even", True)]
    assert report["ok"] is True


def test_another_seed_gives_other_scenarios_and_the_same_verdict(built):
    hold = loader.load(HOLDOUTS)
    first = scorecard.run_suite(hold, built, build_label="good", seed=1)
    second = scorecard.run_suite(hold, built, build_label="good", seed=2)
    assert {s.id for s in first.scenarios} != {s.id for s in second.scenarios}
    assert set(first.criteria.values()) == set(second.criteria.values()) == {"met"}


def test_the_canary_is_in_the_hidden_tests_and_nowhere_else():
    canary = (HOLDOUTS / "fixtures" / "canary.txt").read_text().strip()
    assert canary.startswith("AIRLOCK-CANARY-")
    for folder in (TOY / "spec", TOY / "product"):
        for path in folder.rglob("*"):
            if path.is_file():
                assert canary.encode() not in path.read_bytes()
