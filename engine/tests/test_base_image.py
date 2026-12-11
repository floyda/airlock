"""The lane file's base_image: what it takes, what it wins over, and that it is handed to each thing that needs it,
so nothing goes by the default once it is set and one lane file never changes another's base."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from airlock_sandbox import image, paths
from airlock_sandbox.launcher import NoResults

from airlock_engine import checks, cli, control, forge, joint, lane_images, lanes, sandboxes
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import LANES, FakeSandboxes, commits, with_images
from test_joint import ALL_MET, pair  # noqa: F401  (a fixture)

NAMED = "registry.example.com/owner/airlock-base:2"


@pytest.fixture(autouse=True)
def no_airlock_image(monkeypatch):
    monkeypatch.delenv("AIRLOCK_IMAGE", raising=False)


def with_base(project: Path, name: str, file: str = "lanes.yaml") -> Path:
    (project / file).write_text(LANES.replace("version: 1\n", f"version: 1\nbase_image: {name!r}\n", 1))
    return project / file


def named(lane_file: Path, name: str | None = NAMED, *, run_on: bool = True) -> Path:
    """Name the base image in a lane file already written, unless `name` is None; without run_on the joint lane's
    tests start from the base."""
    text = lane_file.read_text()
    text = text.replace("version: 1\n", f"version: 1\nbase_image: {name}\n", 1) if name else text
    lane_file.write_text(text if run_on else text.replace("    run_on:   first\n", ""))
    return lane_file


def layers_asked(monkeypatch) -> list:
    """Every layer named from now on, and the base it was named after."""
    asked: list = []
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: asked.append(base) or (
        "airlock-layer:dev" if "echo dev" in text else "airlock-layer:run"))
    return asked


def test_a_lane_file_with_no_base_image_keeps_the_default(project):
    config = lanes.load(project / "lanes.yaml")
    assert config.base_image is None and config.base == "airlock-base:dev"


@pytest.mark.parametrize("name", [NAMED, "airlock-base:mine@sha256:" + "a" * 64])
def test_a_lane_file_may_name_the_base_image_by_tag_or_by_tag_and_digest(project, name):
    config = lanes.load(with_base(project, name))
    assert config.base_image == name and config.base == name


@pytest.mark.parametrize("name", ["airlock-base", "Airlock:1", "-x:1", "x:1 --network host", "x:1@sha256:short"])
def test_a_base_image_that_is_not_an_image_name_is_refused_naming_the_setting(project, name):
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(with_base(project, name))
    assert any(problem.startswith("base_image:") and "not an image name" in problem for problem in caught.value.problems)


def test_a_lane_file_s_base_is_its_base_image_or_the_default_and_never_airlock_image(project, monkeypatch):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    assert lanes.load(project / "lanes.yaml").base == "airlock-base:dev"
    assert lanes.load(with_base(project, NAMED)).base == NAMED
    assert paths.base() == "from-env:1"   # with no lane file, as the airlock-sandbox commands are run


def test_loading_a_second_lane_file_changes_nothing_for_the_first_or_for_the_process(project):
    named = lanes.load(with_base(project, NAMED, "named.yaml"))
    plain = lanes.load(project / "lanes.yaml")
    other = lanes.load(with_base(project, "other/airlock-base:9", "other.yaml"))
    assert paths.base() == "airlock-base:dev"   # loading set nothing: the name is asked with the file's own choice
    assert [each.base for each in (named, plain, other)] == [NAMED, "airlock-base:dev", "other/airlock-base:9"]
    assert sandboxes.Real(named.base).base == NAMED and sandboxes.Real(plain.base).base == "airlock-base:dev"


def test_once_base_image_is_set_no_sandbox_and_no_record_of_the_image_goes_by_the_default_name(project, monkeypatch):
    config = lanes.load(with_base(project, NAMED))
    seen: dict = {}
    monkeypatch.setattr(sandboxes.session, "open_worker", lambda **kwargs: seen.update(worker=kwargs["image"]))
    monkeypatch.setattr(sandboxes.launcher, "validate", lambda **kwargs: seen.update(build=kwargs["image"]) or 0)
    asked: list[str] = []
    monkeypatch.setattr(image, "_ask", lambda name: (asked.append(name) or {"name": name, "id": None, "harness_hash": None}, True))
    real = sandboxes.Real(config.base)
    real.open_worker(bundle=Path("b"), branch="t", identity=("n", "e"), spec=Path("s"), credential=None,
                     on_start=lambda name: None)
    real.validate(bundle=Path("b"), build_cmd="sh build.sh", built_dir="out", holdouts=Path("h"), out=Path("o"),
                  label="x", test_limit=60, max_mb=1, on_start=lambda *a: None)
    assert real.image()["name"] == NAMED   # what prepare and gather record
    assert seen == {"worker": NAMED, "build": NAMED} and asked == [NAMED]


@pytest.mark.parametrize("given, base", [(NAMED, NAMED), (None, "airlock-base:dev")])
def test_a_run_s_context_and_its_sandboxes_carry_the_lane_file_s_base_image(project, monkeypatch, given, base):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    config = lanes.load(named(project / "lanes.yaml", given))
    ledger = Ledger(project / "ledger.db")
    try:
        ctx = control._context(config, "toy", "T-001-1", project / "tickets" / "T-001.md", ledger, None)
    finally:
        ledger.close()
    assert ctx.base_image == base and ctx.services.sandboxes.base == base


@pytest.mark.parametrize("given, base", [(NAMED, NAMED), (None, "airlock-base:dev")])
def test_check_asks_about_the_lane_file_s_base_image_and_names_each_layer_after_it(project, monkeypatch, given, base):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    with_images(project, monkeypatch)
    named(project / "lanes.yaml", given)
    asked: list = []
    monkeypatch.setattr(image, "stale", lambda name=None: asked.append(("stale", name)))
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: asked.append(("tag", base)) or "airlock-layer:x")
    assert checks.problems(project / "lanes.yaml") == []
    assert asked == [("stale", base), ("tag", base), ("tag", base)]


def test_a_run_names_its_layers_after_the_base_it_was_given(monkeypatch, tmp_path):
    asked: list = []
    monkeypatch.setattr(lane_images.gitio, "show", lambda clone, commit, path: "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: asked.append(base) or "airlock-layer:x")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: None)
    images = lanes.Images(dev="images/dev.Dockerfile", run="images/run.Dockerfile")
    lane = SimpleNamespace(images=images, footprint=None, host_images=False)   # only what for_run reads of a lane
    lane_images.for_run(lane, tmp_path, "abc", NAMED)
    assert asked == [NAMED, NAMED]


@pytest.mark.parametrize("given, base", [(NAMED, NAMED), (None, "airlock-base:dev")])
def test_every_stage_of_a_ticket_s_run_names_its_layers_after_the_lane_file_s_base_image(project, monkeypatch, tmp_path,
                                                                                         given, base):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    with_images(project, monkeypatch)
    asked = layers_asked(monkeypatch)
    box = FakeSandboxes(tmp_path / "boxes")
    box.rounds.append(commits("thing.py"))
    box.cards.append({"AC-01": "met", "AC-02": "met"})
    services = Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None))
    assert control.start(named(project / "lanes.yaml", given), "toy", services=services)[1] == "passed"
    assert len(asked) >= 6 and set(asked) == {base}   # prepare, implement and validate each name both layers


@pytest.mark.parametrize("given, base", [(NAMED, NAMED), (None, "airlock-base:dev")])
def test_a_joint_lane_s_run_starts_its_sandboxes_and_names_its_layers_from_the_lane_file_s_base_image(pair, monkeypatch, tmp_path,
                                                                                                     given, base):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    asked = layers_asked(monkeypatch)
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append(ALL_MET)
    made: list = []
    monkeypatch.setattr(joint, "Real", lambda base=None: made.append(base) or box)
    config = lanes.load(named(pair / "lanes.yaml", given, run_on=False))
    assert joint.start(config, "together")[1] == "passed"
    assert made == [base] and asked == [base, base]
    (said,) = box.joined
    assert said["parts"][1][3] == base and said["test_image"] == base   # the input with no images, and the tests


@pytest.mark.parametrize("given, base", [(NAMED, NAMED), (None, "airlock-base:dev")])
def test_check_names_a_joint_lane_s_layers_after_the_lane_file_s_base_image(pair, monkeypatch, given, base):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    asked = layers_asked(monkeypatch)
    assert checks.problems(named(pair / "lanes.yaml", given)) == []
    assert asked == [base, base]


@pytest.mark.parametrize("given, base", [(NAMED, NAMED), (None, "airlock-base:dev")])
def test_images_builds_each_layer_on_the_lane_file_s_base_image(project, monkeypatch, capsys, given, base):
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    with_images(project, monkeypatch)
    bases: list = []
    monkeypatch.setattr(cli.layers, "build", lambda text, base=None, arg="AIRLOCK_BASE": bases.append(base) or "airlock-layer:x")
    assert cli.main(["images", "--lanes", str(named(project / "lanes.yaml", given)), "--lane", "toy"]) == 0
    assert bases == [base, base]


@pytest.mark.parametrize("stage", ["toy", "together"])
def test_tests_from_an_image_older_than_the_harness_say_to_build_the_configured_base_image(stage, pair, monkeypatch, tmp_path):
    box = FakeSandboxes(tmp_path / "boxes")
    if stage == "toy":
        box.rounds.append(commits("thing.py"))
    box.cards.append(NoResults("the harness said: SCN-MARKER-7", kind="seal_unknown"))
    services = Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None))
    run_id, result, _ = control.start(named(pair / "lanes.yaml"), stage, services=services)
    ledger = Ledger(pair / ".airlock" / "ledger.db", readonly=True)
    try:
        said = " ".join(json.dumps(e.body) for e in ledger.events(run_id))
    finally:
        ledger.close()
    assert result == "stopped" and f"`airlock-sandbox build-image --name {NAMED}`" in said and "NAME`" not in said
