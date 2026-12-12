"""The toy's agreed answers become hidden tests by its scenarios template (examples/toy/agree/scenarios.yaml), as the
agree-tests lane's last stage writes them, and those tests tell the good build from every stub. The answers are
written here by hand, as the toy's spec gives them; no model is asked."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from airlock_engine import agreement_files, scenarios
from airlock_harness import loader, scorecard, stubs

TOY = Path(__file__).resolve().parents[1]
CASES = TOY / "agree" / "cases"
GBP, EUR = "GBP", "EUR"
AGREED = {   # as the toy's spec gives each case of chunk-01
    "args-out-of-order.json": {"exit": 2, "stdout": None, "rates_command_run": False},
    "bad-amount.json": {"exit": 2, "stdout": None, "rates_command_run": False},
    "half-cent-up.json": {"exit": 0, "stdout": {"amount": "0.13", "currency": GBP}, "rates_command_run": True},
    "rate-exponent.json": {"exit": 1, "stdout": {"error": "RATE_UNAVAILABLE"}, "rates_command_run": True},
    "rate-plain.json": {"exit": 0, "stdout": {"amount": "11.70", "currency": EUR}, "rates_command_run": True},
    "rate-small.json": {"exit": 0, "stdout": {"amount": "0.06", "currency": GBP}, "rates_command_run": True},
    "rates-fail.json": {"exit": 1, "stdout": {"error": "RATE_UNAVAILABLE"}, "rates_command_run": True},
    "same-currency.json": {"exit": 0, "stdout": {"amount": "12.30", "currency": EUR}, "rates_command_run": False},
}

USAGE = {"agreed-chunk-01-args-out-of-order", "agreed-chunk-01-bad-amount"}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    source = tmp_path_factory.mktemp("toy") / "product"
    shutil.copytree(TOY / "product", source, ignore=shutil.ignore_patterns("out"))
    subprocess.run(["sh", "build.sh"], cwd=source, check=True)
    return source / "out"


@pytest.fixture(scope="module")
def holdouts(tmp_path_factory):
    """A copy of the toy's hidden tests with only the scenarios written from its agreed answers."""
    folder = tmp_path_factory.mktemp("holdouts") / "holdouts"
    shutil.copytree(TOY / "holdouts", folder)
    shutil.rmtree(folder / "scenarios")
    manifest = yaml.safe_load((folder / "airlock.yaml").read_text())
    # As the toy's own manifest does for its hand-written usage errors: the spec fixes only exit 2 and a message.
    manifest.update(generators=[], may_pass=[{"scenario": each, "stub": "exit-2-stderr"} for each in sorted(USAGE)])
    (folder / "airlock.yaml").write_text(yaml.safe_dump(manifest))
    template = scenarios.load_template(TOY / "agree" / "scenarios.yaml")
    cases = {ident: json.loads(path.read_text()) for ident, path in agreement_files.case_files(CASES, "chunk-01")}
    assert set(cases) == set(AGREED)
    made = {ident: scenarios.render(template, "chunk-01", ident, cases[ident], AGREED[ident]) for ident in cases}
    scenarios.write_chunk(folder, "chunk-01", "chunk-01-1", "sha256:" + "0" * 64, made)
    return loader.load(folder)


def test_the_toys_scenarios_from_its_answers_pass_on_the_good_build_and_fail_every_stub(built, holdouts):
    assert len(holdouts.scenarios) == 8
    # Unsealed, as the scenarios' logic is what is proved here; the seal is proved in the harness's own tests.
    card = scorecard.run_suite(holdouts, built, build_label="good", seed=0, seal=False)
    assert [(s.id, s.result, s.reason) for s in card.scenarios if s.result != "pass"] == [], card.scenarios
    report = stubs.check(holdouts, 0, seal=False)
    assert report["error"] is False and report["ok"] is True
    for stub in report["stubs"]:
        assert len(stub["passed"]) < len(holdouts.scenarios), stub["name"]   # each stub fails some
        assert {each["id"] for each in stub["passed"]} <= USAGE, stub   # only a usage error passes, and only on a stub that exits 2
