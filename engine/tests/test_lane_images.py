"""Which images a lane's sandboxes start from, read from the base branch, and what stops them being used."""
import pytest

from airlock_engine import lane_images, lanes

GOOD = "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n"
IMAGES = lanes.Images(dev="images/dev.Dockerfile", run="images/run.Dockerfile")


@pytest.fixture
def built(monkeypatch):
    """Every layer is named after its text and counts as built, unless the test says otherwise."""
    absent: set[str] = set()
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: f"airlock-layer:{abs(hash(text)) % 10**8:08d}")
    monkeypatch.setattr(lane_images.layers, "missing",
                        lambda name: f"the image {name} is not built" if name in absent else None)
    return absent


def test_a_lane_without_images_uses_the_airlock_base_and_reads_nothing(built):
    def read(path):
        raise AssertionError("nothing should be read")
    assert lane_images.resolve("lane toy", None, read) == ({"dev": None, "run": None}, [])


def test_each_definition_on_the_base_branch_names_its_image(built):
    files = {"images/dev.Dockerfile": GOOD + "RUN echo dev\n", "images/run.Dockerfile": GOOD}
    tags, problems = lane_images.resolve("lane toy", IMAGES, files.get)
    assert problems == [] and tags["dev"] != tags["run"]
    assert tags == {"dev": lane_images.layers.tag(files["images/dev.Dockerfile"]),
                    "run": lane_images.layers.tag(GOOD)}


def test_a_definition_that_is_absent_malformed_unbuilt_or_unreadable_is_a_problem_naming_the_lane_and_the_role(built):
    def unreadable(path):
        raise RuntimeError("secret text")
    files = {"images/dev.Dockerfile": "FROM ubuntu\n", "images/run.Dockerfile": GOOD}
    built.add(lane_images.layers.tag(GOOD))
    _, problems = lane_images.resolve("lane toy", IMAGES, files.get)
    assert problems == [
        "lane toy: images.dev: images/dev.Dockerfile: must begin with `ARG AIRLOCK_BASE`, with no default",
        f"lane toy: images.run: the image {lane_images.layers.tag(GOOD)} is not built for the base branch's "
        "images/run.Dockerfile; run `airlock images --lane NAME`",
    ]
    _, problems = lane_images.resolve("lane toy", IMAGES, {}.get)
    assert problems == ["lane toy: images.dev: images/dev.Dockerfile is not on the base branch",
                        "lane toy: images.run: images/run.Dockerfile is not on the base branch"]
    _, problems = lane_images.resolve("lane toy", IMAGES, unreadable)
    assert problems[0] == "lane toy: images.dev: images/dev.Dockerfile could not be read from the base branch (RuntimeError)"
    assert "secret text" not in " ".join(problems)


def test_a_base_image_that_cannot_be_asked_about_is_a_problem_and_not_a_crash(monkeypatch):
    def cannot(text, base=None):
        raise lane_images.layers.LayerError("the base image cannot be asked about")
    monkeypatch.setattr(lane_images.layers, "tag", cannot)
    _, problems = lane_images.resolve("lane toy", IMAGES, lambda path: GOOD)
    assert problems[0] == "lane toy: images.dev: the base image cannot be asked about"


def test_a_lane_s_base_arg_is_the_one_its_definitions_must_begin_with(built):
    files = {"images/dev.Dockerfile": GOOD, "images/run.Dockerfile": "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n"}
    _, problems = lane_images.resolve("lane toy", IMAGES, files.get, base_arg="BASE_IMAGE")
    assert problems == ["lane toy: images.dev: images/dev.Dockerfile: must begin with `ARG BASE_IMAGE`, with no default"]


def test_a_definition_kept_on_the_host_that_is_absent_says_it_is_not_on_the_host(built):
    _, problems = lane_images.resolve("lane toy", IMAGES, {}.get, host=True)
    assert problems == ["lane toy: images.dev: images/dev.Dockerfile is not on the host",
                        "lane toy: images.run: images/run.Dockerfile is not on the host"]


def test_host_images_are_read_from_the_host_and_named_as_before(project, monkeypatch):
    from engine_helpers import with_host_images
    with_host_images(project, monkeypatch)
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    clone = project / "no-such-clone"   # nothing is read from the repository
    assert lane_images.for_run(lane, clone, "0" * 40) == {"dev": "airlock-layer:dev", "run": "airlock-layer:run"}
