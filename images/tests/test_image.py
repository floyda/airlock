import json
import re
import subprocess

import pytest

from airlock_harness import scorecard
from airlock_sandbox import image, paths

DOCKERFILE = (paths.HERE / "Dockerfile").read_text()


def test_the_sandbox_package_and_the_harness_agree_on_the_harness_hash():
    assert image.harness_hash() == scorecard.source_hash()


def test_the_base_image_is_named_by_digest_and_every_tool_by_an_exact_version():
    assert re.search(r"^FROM nvcr\.io/nvidia/base/ubuntu:24\.04@sha256:[0-9a-f]{64}$", DOCKERFILE, re.M)
    assert re.search(r"ghcr\.io/astral-sh/uv:0\.12\.13@sha256:[0-9a-f]{64}", DOCKERFILE)
    assert "uv python install 3.14.7" in DOCKERFILE and "claude-code@2.1.314" in DOCKERFILE
    assert "node-v22.11.0-linux-$node_arch.tar.xz" in DOCKERFILE and "linux-arm64" not in DOCKERFILE
    assert re.search(r"arm64\) node_arch=arm64", DOCKERFILE) and re.search(r"amd64\) node_arch=x64", DOCKERFILE)
    assert f"LABEL {image.LABEL}=$HARNESS_HASH" in DOCKERFILE


def docker(answer: dict | None, code: int = 0, said: bytes = b""):
    def run(argv, **kwargs):
        assert argv[:3] == ["docker", "image", "inspect"]
        return subprocess.CompletedProcess(argv, code, json.dumps([answer] if answer else []).encode(), said)
    return run


def test_inspect_gives_the_images_id_and_label_and_nones_when_there_is_no_image(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker({"Id": "sha256:abc", "Config": {"Labels": {image.LABEL: "sha256:old"}}}))
    assert image.inspect("airlock-base:dev") == {"name": "airlock-base:dev", "id": "sha256:abc", "harness_hash": "sha256:old"}
    monkeypatch.setattr(image.subprocess, "run", docker({"Id": "sha256:abc", "Config": {"Labels": None}}))
    assert image.inspect("x")["harness_hash"] is None
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1))
    assert image.inspect("x") == {"name": "x", "id": None, "harness_hash": None}

    def no_docker(argv, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(image.subprocess, "run", no_docker)
    assert image.inspect("x") == {"name": "x", "id": None, "harness_hash": None}


@pytest.mark.parametrize("label, said", [("same", None), ("sha256:old", "older harness"), (None, "no harness label")])
def test_an_image_is_stale_when_its_label_is_not_this_checkouts_harness(monkeypatch, label, said):
    label = image.harness_hash() if label == "same" else label
    monkeypatch.setattr(image.subprocess, "run", docker({"Id": "sha256:abc", "Config": {"Labels": {image.LABEL: label} if label else {}}}))
    found = image.stale("airlock-base:dev")
    assert (found is None) if said is None else (said in found and "airlock-sandbox build-image" in found)


def test_an_image_that_is_not_built_is_stale_too(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Error response from daemon: No such image: x\n"))
    assert "is not on this machine" in image.stale("airlock-base:dev")


def test_a_docker_that_cannot_be_asked_is_not_called_an_unbuilt_image(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Cannot connect to the Docker daemon at unix:///x"))
    found = image.stale("airlock-base:dev")
    assert "cannot ask Docker" in found and "is not on this machine" not in found

    def no_docker(argv, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(image.subprocess, "run", no_docker)
    assert "cannot ask Docker" in image.stale("airlock-base:dev")


def test_build_passes_the_harness_hash_as_a_build_argument(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert image.build("airlock-base:t") == "airlock-base:t"
    (argv,) = seen
    assert argv[:2] == ["docker", "build"] and argv[argv.index("-t") + 1] == "airlock-base:t"
    assert argv[argv.index("--build-arg") + 1] == f"HARNESS_HASH={image.harness_hash()}"


@pytest.mark.parametrize("name", [
    "airlock-base:dev", "registry.example.com/owner/airlock-base:1", "registry.example.com:5000/a/b:v1.2_x",
    "airlock-base:dev@sha256:" + "0" * 64,
])
def test_an_image_name_with_a_tag_and_an_optional_digest_is_taken(name):
    assert paths.image_name_problem(name) is None


@pytest.mark.parametrize("name", [
    "airlock-base", "Airlock:dev", "-airlock:dev", "airlock:-dev", "airlock:dev@sha256:abc", "airlock:dev@md5:" + "0" * 32,
    "air lock:dev", "airlock:dev;rm", "", "registry.example.com:5000/airlock",
])
def test_anything_that_is_not_an_image_name_is_refused(name):
    assert "is not an image name" in paths.image_name_problem(name)


def test_the_base_image_is_the_chosen_one_then_airlock_image_then_the_default(monkeypatch):
    assert paths.base() == "airlock-base:dev"
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    assert paths.base() == "from-env:1"
    paths.use_base("registry.example.com/owner/airlock-base:2")
    assert paths.base() == "registry.example.com/owner/airlock-base:2"
    paths.use_base(None)
    assert paths.base() == "from-env:1"


def test_a_base_image_that_is_not_an_image_name_is_never_chosen():
    with pytest.raises(ValueError, match="not an image name"):
        paths.use_base("not a name")
    assert paths.base() == "airlock-base:dev"


@pytest.mark.parametrize("label, answer", [(None, None), ("sha256:old", None), ("same", None)])
def test_the_stale_messages_name_the_configured_image_and_say_how_to_build_or_pull_it(monkeypatch, label, answer):
    label = image.harness_hash() + "x" if label == "same" else label
    asked: list[str] = []

    def run(argv, **kwargs):
        asked.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, json.dumps([{"Id": "sha256:abc", "Config": {"Labels": {image.LABEL: label} if label else {}}}]).encode(), b"")

    paths.use_base("registry.example.com/owner/airlock-base:2")
    monkeypatch.setattr(image.subprocess, "run", run)
    found = image.stale()
    assert asked == ["registry.example.com/owner/airlock-base:2"]
    assert "the sandbox image registry.example.com/owner/airlock-base:2 " in found
    assert "`airlock-sandbox build-image --name registry.example.com/owner/airlock-base:2`" in found
    assert "`airlock-sandbox check-image registry.example.com/owner/airlock-base:2`" in found and "pull" in found
    assert "build-image`" not in found


def test_an_image_that_is_not_here_names_itself_and_the_command_with_its_name(monkeypatch):
    paths.use_base("registry.example.com/owner/airlock-base:2")
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Error: No such image: x\n"))
    found = image.stale()
    assert found.startswith("the sandbox image registry.example.com/owner/airlock-base:2 is not on this machine")
    assert "build-image --name registry.example.com/owner/airlock-base:2" in found


def test_inspect_with_no_name_asks_about_the_configured_base_image(monkeypatch):
    paths.use_base("registry.example.com/owner/airlock-base:2")
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"No such image"))
    assert image.inspect()["name"] == "registry.example.com/owner/airlock-base:2"


def test_build_names_the_image_it_is_given_and_passes_each_build_argument_unchanged(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert image.build("mine/airlock-base:3", ["BASE=example.invalid/ubuntu:24.04", "EMPTY=", "SPACED=a b=c"]) == "mine/airlock-base:3"
    (argv,) = seen
    assert argv[argv.index("-t") + 1] == "mine/airlock-base:3"
    given = [argv[i + 1] for i, word in enumerate(argv) if word == "--build-arg"]
    assert given == [f"HARNESS_HASH={image.harness_hash()}", "BASE=example.invalid/ubuntu:24.04", "EMPTY=", "SPACED=a b=c"]
    assert argv[-1] == str(paths.HERE.parent)


def test_build_with_no_name_builds_the_configured_base_image(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    paths.use_base("registry.example.com/owner/airlock-base:2")
    assert image.build() == "registry.example.com/owner/airlock-base:2"
    assert seen[0][seen[0].index("-t") + 1] == "registry.example.com/owner/airlock-base:2"


@pytest.mark.parametrize("name, args, says", [
    ("not a name", [], "not an image name"),
    ("mine:1", ["NOEQUALS"], "KEY=VALUE"),
    ("mine:1", ["=x"], "KEY=VALUE"),
    ("mine:1", ["HARNESS_HASH=sha256:forged"], "set by build-image itself"),
])
def test_build_refuses_a_bad_name_a_bad_build_argument_and_the_harness_hash_before_docker_runs(monkeypatch, name, args, says):
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: pytest.fail("docker was run"))
    with pytest.raises(ValueError, match=says):
        image.build(name, args)


def check_docker(label: str | None, inside: str | None, *, found: bool = True):
    """A fake docker for `check`: inspect answers with the label, and running the harness inside prints `inside`."""
    seen: list[list[str]] = []

    def run(argv, **kwargs):
        seen.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            if not found:
                return subprocess.CompletedProcess(argv, 1, b"[]", b"Error: No such image: x\n")
            labels = {image.LABEL: label} if label else {}
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"Id": "sha256:abc", "Config": {"Labels": labels}}]).encode(), b"")
        if argv[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(argv, 0 if inside else 1, (inside or "").encode() + b"\n", b"")
        pytest.fail(f"unexpected docker call {argv}")
    return run, seen


def test_check_image_passes_an_image_whose_label_and_harness_inside_are_both_this_checkouts(monkeypatch):
    ours = image.harness_hash()
    run, seen = check_docker(ours, ours)
    monkeypatch.setattr(image.subprocess, "run", run)
    assert image.check("registry.example.com/owner/airlock-base:2") is None
    (ran,) = [argv for argv in seen if argv[:2] == ["docker", "run"]]
    assert ran[ran.index("--network") + 1] == "none" and "sha256:abc" in ran and image.HARNESS_PYTHON in ran
    assert not any("pull" in argv for argv in seen)


@pytest.mark.parametrize("label, inside, says", [
    (None, "same", "has no harness label"),
    ("sha256:other", "same", "labelled with another harness"),
    ("same", "sha256:other", "although its label says it is"),
    ("same", None, "could not be run"),
])
def test_check_image_finds_a_wrong_label_or_a_harness_inside_that_differs_from_its_label(monkeypatch, label, inside, says):
    ours = image.harness_hash()
    run, _ = check_docker(ours if label == "same" else label, ours if inside == "same" else inside)
    monkeypatch.setattr(image.subprocess, "run", run)
    assert says in image.check("mine:1")


def test_check_image_never_pulls_an_image_that_is_not_here(monkeypatch):
    run, seen = check_docker(None, None, found=False)
    monkeypatch.setattr(image.subprocess, "run", run)
    assert "is not on this machine; airlock never pulls one" in image.check("registry.example.com/owner/airlock-base:2")
    assert all(argv[:3] == ["docker", "image", "inspect"] for argv in seen)


def test_check_image_refuses_what_is_not_an_image_name_without_asking_docker(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: pytest.fail("docker was run"))
    assert "not an image name" in image.check("--help")
