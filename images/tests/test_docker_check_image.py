"""check-image on real, small images: one whose harness is this checkout's, and one whose harness differs while its
label says otherwise. Run with `uv run pytest -m docker`; the default run leaves these out."""
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from airlock_sandbox import image

pytestmark = pytest.mark.docker

# A small image with Python 3.14 on it, already on this machine: the test never pulls one.
SMALL = os.environ.get("AIRLOCK_TEST_SMALL_IMAGE", "python:3.14-slim")
DEFINITION = f"""\
FROM {SMALL}
COPY harness /opt/airlock/src/harness
RUN python3 -m venv /opt/airlock/venv && /opt/airlock/venv/bin/pip install --no-cache-dir /opt/airlock/src/harness
"""


@pytest.fixture(scope="module")
def docker_with_small_image():
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    asked = subprocess.run(["docker", "image", "inspect", SMALL], capture_output=True, timeout=60)
    if asked.returncode != 0:
        if b"no such image" in asked.stderr.lower():
            pytest.skip(f"the small image {SMALL} is not on this machine; pull it, or name another in "
                        "AIRLOCK_TEST_SMALL_IMAGE")
        pytest.skip("Docker cannot be asked: " + asked.stderr.decode(errors="replace").strip()[:200])


def build(tmp: Path, harness: Path, label: str) -> str:
    """Build a small image holding `harness` (a folder of the package's source), labelled `label`, and return its
    name. The project around the package is always this checkout's."""
    context = tmp / "context"
    shutil.copytree(image.HARNESS.parents[1], context / "harness", ignore=shutil.ignore_patterns("tests", "__pycache__", ".venv"))
    if harness != image.HARNESS:
        shutil.rmtree(context / "harness" / "src" / "airlock_harness")
        shutil.copytree(harness, context / "harness" / "src" / "airlock_harness")
    (context / "Dockerfile").write_text(DEFINITION)
    name = f"airlock-check-test:{uuid.uuid4().hex[:12]}"
    subprocess.run(["docker", "build", "-q", "-t", name, "--label", f"{image.LABEL}={label}", str(context)],
                   check=True, capture_output=True, timeout=600)
    return name


@pytest.fixture
def built(tmp_path, docker_with_small_image):
    names: list[str] = []

    def make(harness: Path, label: str) -> str:
        names.append(build(tmp_path / str(len(names)), harness, label))
        return names[-1]

    yield make
    for name in names:
        subprocess.run(["docker", "image", "rm", "-f", name], capture_output=True, timeout=60)


def test_an_image_holding_this_checkouts_harness_passes_the_check(built):
    name = built(image.HARNESS, image.harness_hash())
    assert image.check(name) is None


def test_an_image_whose_harness_differs_is_caught_although_its_label_says_it_is_this_checkouts(built, tmp_path):
    changed = tmp_path / "airlock_harness"
    shutil.copytree(image.HARNESS, changed, ignore=shutil.ignore_patterns("__pycache__"))
    (changed / "extra.py").write_text("CHANGED = True\n")
    name = built(changed, image.harness_hash())
    assert "although its label says it is" in image.check(name)
