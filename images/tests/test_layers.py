"""A lane's own image: the shape its definition must have, how it is named, and that a changed harness is refused."""
import subprocess

import pytest

from airlock_sandbox import image, layers

GOOD = "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo tool > /usr/local/bin/tool\n"
BASE = {"name": "airlock-base:dev", "id": "sha256:aaaa", "harness_hash": "sha256:cafe"}


@pytest.fixture(autouse=True)
def a_known_base_image(monkeypatch):
    monkeypatch.setattr(image, "inspect", lambda name=None: dict(BASE))
    monkeypatch.setattr(image, "harness_hash", lambda package=None: "sha256:cafe")
    monkeypatch.setattr(image, "stale", lambda name=None: None)


def test_a_definition_that_starts_from_the_airlock_base_has_nothing_wrong():
    assert layers.problems(GOOD) == []
    assert layers.problems("# a comment\n\nARG AIRLOCK_BASE\nFROM $AIRLOCK_BASE\nRUN a \\\n  && b\n") == []


@pytest.mark.parametrize("text, says", [
    ("", "must begin with `ARG AIRLOCK_BASE`"),
    ("FROM ubuntu:24.04\n", "must begin with `ARG AIRLOCK_BASE`"),
    ("ARG AIRLOCK_BASE=ubuntu\nFROM ${AIRLOCK_BASE}\n", "must begin with `ARG AIRLOCK_BASE`"),
    ("ARG AIRLOCK_BASE\nRUN true\nFROM ${AIRLOCK_BASE}\n", "second instruction must be `FROM ${AIRLOCK_BASE}`"),
    ("ARG AIRLOCK_BASE\nFROM ubuntu:24.04\n", "second instruction must be `FROM ${AIRLOCK_BASE}`"),
    ("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE} AS one\n", "second instruction must be `FROM ${AIRLOCK_BASE}`"),
    (GOOD + "FROM ubuntu:24.04\n", "only one FROM"),
    (GOOD + "COPY tool /usr/local/bin/tool\n", "COPY has no files to copy"),
    (GOOD + "ADD https://example.invalid/x /x\n", "ADD has no files to copy"),
])
def test_a_definition_of_another_shape_is_refused_saying_why(text, says):
    assert any(says in each for each in layers.problems(text)), layers.problems(text)


def test_copying_from_another_image_is_allowed():
    assert layers.problems(GOOD + "COPY --from=tools.example/tool:1 /tool /usr/local/bin/tool\n") == []


def test_the_tag_follows_the_definition_the_base_image_and_the_harness(monkeypatch):
    first = layers.tag(GOOD)
    assert first.startswith("airlock-layer:") and len(first) == len("airlock-layer:") + 20
    assert layers.tag(GOOD) == first and layers.tag(GOOD + "RUN true\n") != first
    monkeypatch.setattr(image, "inspect", lambda name=None: dict(BASE, id="sha256:bbbb"))
    rebased = layers.tag(GOOD)
    assert rebased != first
    monkeypatch.setattr(image, "harness_hash", lambda package=None: "sha256:beef")
    assert layers.tag(GOOD) not in (first, rebased)


def docker(script: list[tuple[int, bytes]]):
    """A stand-in for subprocess.run: answers each docker call in turn, and keeps the calls."""
    calls: list[tuple[list[str], dict]] = []

    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        code, out = script[len(calls) - 1] if len(calls) <= len(script) else (0, b"")
        return subprocess.CompletedProcess(argv, code, out, b"")

    return run, calls


def test_a_build_feeds_the_definition_on_standard_input_with_no_context_and_checks_the_harness_inside(monkeypatch):
    run, calls = docker([(0, b""), (0, b"sha256:cafe\n")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    name = layers.build(GOOD)
    assert name == layers.tag(GOOD)
    (build, given), (inside, _) = calls
    assert build == ["docker", "build", "-t", name, "--build-arg", "AIRLOCK_BASE=airlock-base:dev", "-"]
    assert given["input"] == GOOD.encode()
    assert inside[:6] == ["docker", "run", "--rm", "--network", "none", "--entrypoint"] and name in inside


def test_an_image_whose_harness_differs_is_removed_and_refused(monkeypatch):
    run, calls = docker([(0, b""), (0, b"sha256:0000\n"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="harness"):
        layers.build(GOOD)
    assert calls[2][0] == ["docker", "image", "rm", "-f", layers.tag(GOOD)]


def test_a_failed_build_a_bad_definition_and_a_stale_base_are_each_refused_before_anything_is_kept(monkeypatch):
    run, calls = docker([(1, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="exit status 1"):
        layers.build(GOOD)
    with pytest.raises(layers.LayerError, match="AIRLOCK_BASE"):
        layers.build("FROM ubuntu\n")
    monkeypatch.setattr(image, "stale", lambda name=None: "the sandbox image airlock-base:dev is not built")
    with pytest.raises(layers.LayerError, match="not built"):
        layers.build(GOOD)
    assert len(calls) == 1   # only the first reached docker


def test_an_image_is_missing_until_it_is_built_on_this_checkout_s_harness(monkeypatch):
    answers = {"id": None, "harness_hash": None}
    monkeypatch.setattr(image, "_ask", lambda name: (dict(answers, name=name), True))
    assert layers.missing("airlock-layer:abc") == "the image airlock-layer:abc is not built"
    answers.update(id="sha256:1", harness_hash="sha256:old")
    assert "older harness" in layers.missing("airlock-layer:abc")
    answers.update(harness_hash="sha256:cafe")
    assert layers.missing("airlock-layer:abc") is None
    monkeypatch.setattr(image, "_ask", lambda name: ({"name": name, "id": None, "harness_hash": None}, False))
    assert "cannot ask Docker" in layers.missing("airlock-layer:abc")
