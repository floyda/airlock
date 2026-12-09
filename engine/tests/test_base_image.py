"""The lane file's base_image: what it takes, what it wins over, and that it is handed to each thing that needs it,
so nothing goes by the default once it is set and one lane file never changes another's base."""
from pathlib import Path

import pytest

from airlock_sandbox import image, paths

from airlock_engine import checks, control, lane_images, lanes, sandboxes
from airlock_engine.ledger import Ledger
from engine_helpers import LANES, with_images

NAMED = "registry.example.com/owner/airlock-base:2"


@pytest.fixture(autouse=True)
def no_airlock_image(monkeypatch):
    monkeypatch.delenv("AIRLOCK_IMAGE", raising=False)


def with_base(project: Path, name: str, file: str = "lanes.yaml") -> Path:
    (project / file).write_text(LANES.replace("version: 1\n", f"version: 1\nbase_image: {name!r}\n", 1))
    return project / file


def test_a_lane_file_with_no_base_image_keeps_the_default(project):
    config = lanes.load(project / "lanes.yaml")
    assert config.base_image is None and paths.base(config.base_image) == "airlock-base:dev"


@pytest.mark.parametrize("name", [NAMED, "airlock-base:mine@sha256:" + "a" * 64])
def test_a_lane_file_may_name_the_base_image_by_tag_or_by_tag_and_digest(project, name):
    config = lanes.load(with_base(project, name))
    assert config.base_image == name and paths.base(config.base_image) == name


@pytest.mark.parametrize("name", ["airlock-base", "Airlock:1", "-x:1", "x:1 --network host", "x:1@sha256:short"])
def test_a_base_image_that_is_not_an_image_name_is_refused_naming_the_setting(project, name):
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(with_base(project, name))
    assert any(problem.startswith("base_image:") and "not an image name" in problem for problem in caught.value.problems)


def test_the_lane_files_base_image_wins_over_airlock_image(project, monkeypatch):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    assert paths.base(lanes.load(project / "lanes.yaml").base_image) == "from-env:1"
    assert paths.base(lanes.load(with_base(project, NAMED)).base_image) == NAMED


def test_loading_a_second_lane_file_changes_nothing_for_the_first_or_for_the_process(project):
    named = lanes.load(with_base(project, NAMED, "named.yaml"))
    plain = lanes.load(project / "lanes.yaml")
    other = lanes.load(with_base(project, "other/airlock-base:9", "other.yaml"))
    assert paths.base() == "airlock-base:dev"   # loading set nothing: the name is asked with the file's own choice
    assert [paths.base(each.base_image) for each in (named, plain, other)] == [NAMED, "airlock-base:dev",
                                                                                "other/airlock-base:9"]
    assert sandboxes.Real(named.base_image).base == NAMED and sandboxes.Real(plain.base_image).base is None


def test_once_base_image_is_set_no_sandbox_and_no_record_of_the_image_goes_by_the_default_name(project, monkeypatch):
    config = lanes.load(with_base(project, NAMED))
    seen: dict = {}
    monkeypatch.setattr(sandboxes.session, "open_worker", lambda **kwargs: seen.update(worker=kwargs["image"]))
    monkeypatch.setattr(sandboxes.launcher, "validate", lambda **kwargs: seen.update(build=kwargs["image"]) or 0)
    asked: list[str] = []
    monkeypatch.setattr(image, "_ask", lambda name: (asked.append(name) or {"name": name, "id": None, "harness_hash": None}, True))
    real = sandboxes.Real(config.base_image)
    real.open_worker(bundle=Path("b"), branch="t", identity=("n", "e"), spec=Path("s"), credential=None,
                     on_start=lambda name: None)
    real.validate(bundle=Path("b"), build_cmd="sh build.sh", built_dir="out", holdouts=Path("h"), out=Path("o"),
                  label="x", test_limit=60, max_mb=1, on_start=lambda *a: None)
    assert real.image()["name"] == NAMED   # what prepare and gather record
    assert seen == {"worker": NAMED, "build": NAMED} and asked == [NAMED]


def test_a_run_s_context_and_its_sandboxes_carry_the_lane_file_s_base_image(project):
    config = lanes.load(with_base(project, NAMED))
    ledger = Ledger(project / "ledger.db")
    try:
        ctx = control._context(config, "toy", "T-001-1", project / "tickets" / "T-001.md", ledger, None)
    finally:
        ledger.close()
    assert ctx.base_image == NAMED and ctx.services.sandboxes.base == NAMED


def test_check_asks_about_the_lane_file_s_base_image_and_names_each_layer_after_it(project, monkeypatch):
    with_images(project, monkeypatch)
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace(
        "version: 1\n", f"version: 1\nbase_image: {NAMED}\n", 1))
    asked: list = []
    monkeypatch.setattr(image, "stale", lambda name=None: asked.append(("stale", name)))
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: asked.append(("tag", base)) or "airlock-layer:x")
    assert checks.problems(project / "lanes.yaml") == []
    assert asked == [("stale", NAMED), ("tag", NAMED), ("tag", NAMED)]


def test_a_run_names_its_layers_after_the_base_it_was_given(monkeypatch, tmp_path):
    asked: list = []
    monkeypatch.setattr(lane_images.gitio, "show", lambda clone, commit, path: "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: asked.append(base) or "airlock-layer:x")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: None)
    images = lanes.Images(dev="images/dev.Dockerfile", run="images/run.Dockerfile")
    lane_images.for_run(images, tmp_path, "abc", NAMED)
    assert asked == [NAMED, NAMED]
