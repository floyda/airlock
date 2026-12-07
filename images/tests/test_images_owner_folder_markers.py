import os
import subprocess
import sys
from pathlib import Path

INNER = """
import os
import pytest

@pytest.mark.sandbox
def test_sandbox_keeps_the_machines_folder():
    assert os.environ["AIRLOCK_STATE"] == "machine"

@pytest.mark.meter
def test_meter_keeps_the_machines_folder():
    assert os.environ["AIRLOCK_STATE"] == "machine"

@pytest.mark.real
def test_real_keeps_the_machines_folder():
    assert os.environ["AIRLOCK_STATE"] == "machine"

def test_an_unmarked_test_gets_a_temporary_folder():
    assert os.environ["AIRLOCK_STATE"] != "machine"
"""


def test_only_tests_without_a_sandbox_meter_or_real_marker_get_a_temporary_owners_folder(tmp_path):
    text = (Path(__file__).parent / "conftest.py").read_text()
    fixture = text[text.index("@pytest.fixture(autouse=True)\ndef owner_files"):]
    (tmp_path / "conftest.py").write_text("import pytest\n\n\n" + fixture)
    (tmp_path / "test_inner.py").write_text(INNER)
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "", str(tmp_path)],
                          capture_output=True, text=True, cwd=tmp_path, env={**os.environ, "AIRLOCK_STATE": "machine"})
    assert "4 passed" in done.stdout, done.stdout
