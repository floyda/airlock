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
    assert "is not built" in image.stale("airlock-base:dev")


def test_a_docker_that_cannot_be_asked_is_not_called_an_unbuilt_image(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Cannot connect to the Docker daemon at unix:///x"))
    found = image.stale("airlock-base:dev")
    assert "cannot ask Docker" in found and "is not built" not in found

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
