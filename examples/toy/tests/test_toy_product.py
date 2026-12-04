import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

TOY = Path(__file__).resolve().parents[1]

RATES = """\
#!/bin/sh
echo "$@" >> "{log}"
case "$1 $2" in
  "GBP EUR") echo 1.17 ;;
  "GBP JPY") echo 190.5 ;;
  "AAA BBB") echo 0.125 ;;
  "CCC DDD") echo 194115029492.145884 ;;
  "USD XXX") echo nonsense ;;
  *) exit 1 ;;
esac
"""


@pytest.fixture(scope="module")
def convert(tmp_path_factory):
    source = tmp_path_factory.mktemp("toy") / "product"
    shutil.copytree(TOY / "product", source, ignore=shutil.ignore_patterns("out"))
    subprocess.run(["sh", "build.sh"], cwd=source, check=True)
    return source / "out" / "bin" / "convert"


@pytest.fixture
def rates(tmp_path):
    script, log = tmp_path / "rates", tmp_path / "rates.log"
    script.write_text(RATES.format(log=log))
    script.chmod(0o755)
    return SimpleNamespace(path=script, calls=lambda: log.read_text().splitlines() if log.exists() else [])


def run(convert, rates, *args, env=None):
    env = {"PATH": os.environ["PATH"], "RATES_CMD": str(rates.path)} if env is None else env
    return subprocess.run([str(convert), *args], capture_output=True, text=True, env=env)


def test_ac01_output_shape(convert, rates):
    proc = run(convert, rates, "--from", "GBP", "--to", "EUR", "10")
    assert proc.returncode == 0 and proc.stdout.count("\n") == 1
    assert json.loads(proc.stdout) == {"amount": "11.70", "currency": "EUR"}


def test_ac02_exact_halves_round_up(convert, rates):
    assert json.loads(run(convert, rates, "--from", "AAA", "--to", "BBB", "1").stdout)["amount"] == "0.13"
    assert json.loads(run(convert, rates, "--from", "AAA", "--to", "BBB", "1.08").stdout)["amount"] == "0.14"
    assert json.loads(run(convert, rates, "--from", "GBP", "--to", "JPY", "0.01").stdout)["amount"] == "1.91"


def test_ac02_exact_at_the_largest_inputs(convert, rates):
    # 32 significant digits: more than Decimal's default precision of 28.
    proc = run(convert, rates, "--from", "CCC", "--to", "DDD", "392491767277.94")
    assert json.loads(proc.stdout)["amount"] == "76188550980581781929984.05"


def test_ac03_same_currency_does_not_ask_for_a_rate(convert, rates):
    proc = run(convert, rates, "--from", "GBP", "--to", "GBP", "5.5")
    assert json.loads(proc.stdout) == {"amount": "5.50", "currency": "GBP"}
    assert rates.calls() == []


def test_ac04_the_rate_is_asked_for_once(convert, rates):
    run(convert, rates, "--from", "GBP", "--to", "EUR", "10")
    assert rates.calls() == ["GBP EUR"]


@pytest.mark.parametrize("args", [
    [], ["--to", "EUR", "--from", "GBP", "10"], ["--from", "GBP", "--to", "EUR"],
    ["--from", "gbp", "--to", "EUR", "10"], ["--from", "GBPX", "--to", "EUR", "10"],
    ["--from", "GBP", "--to", "EUR", "-1"], ["--from", "GBP", "--to", "EUR", "1e3"],
    ["--from", "GBP", "--to", "EUR", "01"], ["--from", "GBP", "--to", "EUR", "1.234"],
    ["--from", "GBP", "--to", "EUR", ".5"], ["--from", "GBP", "--to", "EUR", "1."],
])
def test_ac05_usage_errors(convert, rates, args):
    proc = run(convert, rates, *args)
    assert (proc.returncode, proc.stdout) == (2, "") and proc.stderr != ""
    assert rates.calls() == []


def test_ac05_missing_rates_command_is_a_usage_error(convert, rates):
    proc = run(convert, rates, "--from", "GBP", "--to", "EUR", "10", env={"PATH": os.environ["PATH"]})
    assert (proc.returncode, proc.stdout) == (2, "")


@pytest.mark.parametrize("pair", [("GBP", "USD"), ("USD", "XXX")])
def test_ac06_no_rate(convert, rates, pair):
    proc = run(convert, rates, "--from", pair[0], "--to", pair[1], "10")
    assert proc.returncode == 1 and json.loads(proc.stdout) == {"error": "RATE_UNAVAILABLE"}


def test_each_broken_build_differs_from_the_product(convert):
    good = convert.read_bytes()
    for name in ("fixed-rate", "half-even"):
        broken = TOY / "holdouts" / "broken" / name / "bin" / "convert"
        assert os.access(broken, os.X_OK) and broken.read_bytes() != good
