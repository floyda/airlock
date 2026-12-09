"""The lane file's base_image: what it takes, what it wins over, and that nothing goes by the default once it is set."""
from pathlib import Path

import pytest

from airlock_sandbox import image, paths

from airlock_engine import lanes, sandboxes
from engine_helpers import LANES

NAMED = "registry.example.com/owner/airlock-base:2"


def with_base(project: Path, name: str) -> Path:
    (project / "lanes.yaml").write_text(LANES.replace("version: 1\n", f"version: 1\nbase_image: {name!r}\n", 1))
    return project / "lanes.yaml"


def test_a_lane_file_with_no_base_image_keeps_the_default(project):
    config = lanes.load(project / "lanes.yaml")
    assert config.base_image is None and paths.base() == "airlock-base:dev"


@pytest.mark.parametrize("name", [NAMED, "airlock-base:mine@sha256:" + "a" * 64])
def test_a_lane_file_may_name_the_base_image_by_tag_or_by_tag_and_digest(project, name):
    config = lanes.load(with_base(project, name))
    assert config.base_image == name and paths.base() == name


@pytest.mark.parametrize("name", ["airlock-base", "Airlock:1", "-x:1", "x:1 --network host", "x:1@sha256:short"])
def test_a_base_image_that_is_not_an_image_name_is_refused_naming_the_setting(project, name):
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(with_base(project, name))
    assert any(problem.startswith("base_image:") and "not an image name" in problem for problem in caught.value.problems)
    assert paths.base() == "airlock-base:dev"


def test_the_lane_files_base_image_wins_over_airlock_image(project, monkeypatch):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    lanes.load(project / "lanes.yaml")
    assert paths.base() == "from-env:1"
    lanes.load(with_base(project, NAMED))
    assert paths.base() == NAMED


def test_loading_a_lane_file_with_no_base_image_puts_back_airlock_image_or_the_default(project, monkeypatch):
    lanes.load(with_base(project, NAMED))
    (project / "lanes.yaml").write_text(LANES)
    lanes.load(project / "lanes.yaml")
    assert paths.base() == "airlock-base:dev"
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    assert paths.base() == "from-env:1"


def test_once_base_image_is_set_no_sandbox_and_no_record_of_the_image_goes_by_the_default_name(project, monkeypatch):
    lanes.load(with_base(project, NAMED))
    seen: dict = {}
    monkeypatch.setattr(sandboxes.session, "open_worker", lambda **kwargs: seen.update(worker=kwargs["image"]))
    monkeypatch.setattr(sandboxes.launcher, "validate", lambda **kwargs: seen.update(build=kwargs["image"]) or 0)
    asked: list[str] = []
    monkeypatch.setattr(image, "_ask", lambda name: (asked.append(name) or {"name": name, "id": None, "harness_hash": None}, True))
    real = sandboxes.Real()
    real.open_worker(bundle=Path("b"), branch="t", identity=("n", "e"), spec=Path("s"), credential=None,
                     on_start=lambda name: None)
    real.validate(bundle=Path("b"), build_cmd="sh build.sh", built_dir="out", holdouts=Path("h"), out=Path("o"),
                  label="x", test_limit=60, max_mb=1, on_start=lambda *a: None)
    assert real.image()["name"] == NAMED   # what prepare and gather record
    assert seen == {"worker": NAMED, "build": NAMED} and asked == [NAMED]
