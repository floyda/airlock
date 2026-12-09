"""Layers on the real base image: one is built and a sandbox starts from it; one that changes the harness is
refused and not kept. Needs Docker, the base image and the gateway."""
import subprocess

import pytest

from airlock_sandbox import image, layers, openshell, paths

pytestmark = pytest.mark.sandbox

ADDS_A_TOOL = ("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n"
               "RUN printf '#!/bin/sh\\necho layered\\n' > /usr/local/bin/layer-probe && chmod +x /usr/local/bin/layer-probe\n")
CHANGES_THE_HARNESS = ("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n"
                       "RUN f=$(/opt/airlock/venv/bin/python -c 'import airlock_harness.compare as m; print(m.__file__)') "
                       "&& echo '# changed' >> \"$f\"\n")


def remove(name: str) -> None:
    subprocess.run(["docker", "image", "rm", "-f", name], capture_output=True)


def test_a_layer_is_built_and_a_sandbox_starts_from_it_with_its_tool_on_the_path():
    assert image.stale() is None, "rebuild the base image first: uv run airlock-sandbox build-image"
    name = layers.build(ADDS_A_TOOL)
    try:
        assert layers.missing(name) is None
        with openshell.sandbox("airlock-layer", image=name, policy=paths.POLICIES / "validator.yaml") as sb:
            assert openshell.exec(sb, ["layer-probe"]).stdout.strip() == b"layered"
            assert b"airlock-harness" in openshell.exec(sb, ["airlock-harness", "--version"]).stdout
    finally:
        remove(name)


def test_a_layer_that_changes_the_harness_is_refused_and_not_kept():
    assert image.stale() is None, "rebuild the base image first: uv run airlock-sandbox build-image"
    name = layers.tag(CHANGES_THE_HARNESS)
    try:
        with pytest.raises(layers.LayerError, match="the harness package inside the built image"):
            layers.build(CHANGES_THE_HARNESS)
        assert layers.missing(name) == f"the image {name} is not built"
    finally:
        remove(name)


def test_a_failed_check_on_a_definition_that_adds_nothing_leaves_the_base_image_alone(monkeypatch):
    assert image.stale() is None, "rebuild the base image first: uv run airlock-sandbox build-image"
    monkeypatch.setattr(layers.image, "INSIDE", ["-I", "-c", "print('sha256:wrong')"])
    with pytest.raises(layers.LayerError, match="the harness package inside the built image"):
        layers.build("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    assert image.stale() is None
