"""A lane's own images: a definition read from the base branch, built on top of the airlock base image."""
from __future__ import annotations

import hashlib
import subprocess

from . import image, paths

REPO = "airlock-layer"
BASE_ARG = "AIRLOCK_BASE"
FROM_BASE = ("${AIRLOCK_BASE}", "$AIRLOCK_BASE")
HARNESS_PYTHON = "/opt/airlock/venv/bin/python"
# Run in the built image with no network: the harness's own figure for its own source, as it is installed there.
INSIDE = ["-I", "-c", "from airlock_harness.scorecard import source_hash; print(source_hash())"]


class LayerError(Exception):
    """The image cannot be built, or was built and may not be used."""


def _instructions(text: str) -> list[tuple[str, str]]:
    """Each instruction as its word, upper case, and the rest of it. Comments and blank lines are gone and
    continued lines are joined. A here-document's body is not understood: its lines are read as instructions."""
    found: list[tuple[str, str]] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        pending += line
        if pending.endswith("\\"):
            pending = pending[:-1] + " "
            continue
        word, _, rest = pending.partition(" ")
        found.append((word.upper(), rest.strip()))
        pending = ""
    if pending.strip():
        word, _, rest = pending.strip().partition(" ")
        found.append((word.upper(), rest.strip()))
    return found


def problems(text: str) -> list[str]:
    """What is wrong with a definition's shape. It must start from the airlock base and from nothing else, and it
    is built with no context, so there are no files for it to copy in."""
    listed = _instructions(text)
    found: list[str] = []
    if not listed or listed[0] != ("ARG", BASE_ARG):
        return [f"must begin with `ARG {BASE_ARG}`, with no default"]
    if len(listed) < 2 or listed[1][0] != "FROM" or listed[1][1] not in FROM_BASE:
        found.append("the second instruction must be `FROM ${AIRLOCK_BASE}`, with nothing after it")
    if sum(1 for word, _ in listed if word == "FROM") > 1:
        found.append("only one FROM is allowed: the image is the airlock base with layers on top")
    for word, rest in listed:
        if word in ("COPY", "ADD") and not rest.startswith("--from="):
            found.append(f"{word} has no files to copy: a definition is built with no context")
    return found


def tag(text: str) -> str:
    """The image's name: it changes with the definition, with the base image, and with the harness."""
    digest = hashlib.sha256()
    for part in (text, str(image.inspect()["id"]), image.harness_hash()):
        digest.update(part.encode() + b"\0")
    return f"{REPO}:{digest.hexdigest()[:20]}"


def missing(name: str) -> str | None:
    """Why the image cannot be used, or None when it is there and holds this checkout's harness."""
    found, asked = image._ask(name)
    if not asked:
        return f"cannot ask Docker about the image {name}; is Docker running?"
    if found["id"] is None:
        return f"the image {name} is not built"
    if found["harness_hash"] != image.harness_hash():
        return f"the image {name} holds an older harness than this checkout"
    return None


def build(text: str) -> str:
    """Build the image for this definition and return its name. The definition goes in on standard input, so
    there is no build context. The harness inside the result must be the one this checkout ships; an image that
    changed it is removed."""
    if found := problems(text):
        raise LayerError("; ".join(found))
    if why := image.stale():
        raise LayerError(why)
    name = tag(text)
    built = subprocess.run(["docker", "build", "-t", name, "--build-arg", f"{BASE_ARG}={paths.IMAGE}", "-"],
                           input=text.encode())
    if built.returncode != 0:
        raise LayerError(f"docker build ended with exit status {built.returncode}")
    try:
        said = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", HARNESS_PYTHON, name,
                               *INSIDE], capture_output=True, stdin=subprocess.DEVNULL, timeout=300)
        inside = said.stdout.decode(errors="replace").strip() if said.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        inside = None
    if inside != image.harness_hash():
        subprocess.run(["docker", "image", "rm", "-f", name], capture_output=True, stdin=subprocess.DEVNULL)
        raise LayerError("the harness inside the built image is not the one this checkout ships: the definition "
                         "must leave /opt/airlock alone. The image was removed")
    return name
