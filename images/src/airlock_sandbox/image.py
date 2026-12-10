"""The sandbox image: which harness it was built from, and whether that is the harness in this checkout."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from . import paths

HARNESS = paths.HERE.parent / "harness" / "src" / "airlock_harness"


def harness_hash(package: Path = HARNESS) -> str:
    """The harness's source hash, as airlock_harness.scorecard.source_hash works it out. The sandbox package
    does not depend on the harness, so the few lines are repeated here; a test holds the two together."""
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        digest.update(path.relative_to(package).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return "sha256:" + digest.hexdigest()


LABEL = "airlock.harness_hash"


HARNESS_PYTHON = "/opt/airlock/venv/bin/python"
# Run in the image with no network: the harness's own figure for its own source, as it is installed there.
# Two limits. The Python inside the image reports on itself, so this guards against an accident, not against an
# image made to deceive it. And the figure covers the harness package's own source files, not everything under
# /opt/airlock.
INSIDE = ["-I", "-c", "from airlock_harness.scorecard import source_hash; print(source_hash())"]
BUILD_ARG = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
OWN_ARGS = ("HARNESS_HASH",)   # set by build itself: the label must say what the image holds


def build(name: str | None = None, build_args: Sequence[str] = ()) -> str:
    """Build the local Docker image OpenShell starts sandboxes from, labelled with the harness it holds. `name` is
    the configured base image when none is given. Each of `build_args`, KEY=VALUE, goes to `docker build` as it is."""
    name = name or paths.base()
    if why := paths.image_name_problem(name):
        raise ValueError(why)
    extra: list[str] = []
    for each in build_args:
        if not BUILD_ARG.fullmatch(each):
            raise ValueError(f"a build argument is KEY=VALUE: {each!r}")
        if each.split("=", 1)[0] in OWN_ARGS:
            raise ValueError(f"{each.split('=', 1)[0]} is set by build-image itself")
        extra += ["--build-arg", each]
    subprocess.run(["docker", "build", "-f", str(paths.HERE / "Dockerfile"), "-t", name,
                    "--build-arg", f"HARNESS_HASH={harness_hash()}", *extra, str(paths.HERE.parent)], check=True)
    return name


def inside_hash(ref: str) -> str | None:
    """The harness hash worked out inside the image `ref` (a name or an id), with no network, or None when it
    cannot be run there."""
    try:
        said = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", HARNESS_PYTHON, ref,
                               *INSIDE], capture_output=True, stdin=subprocess.DEVNULL, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return said.stdout.decode(errors="replace").strip() if said.returncode == 0 else None


def _ask(name: str) -> tuple[dict, bool]:
    """What `inspect` says, and whether Docker could be asked at all (an image that is not there is an answer)."""
    found = {"name": name, "id": None, "harness_hash": None}
    try:
        proc = subprocess.run(["docker", "image", "inspect", name], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60)
        if proc.returncode != 0:
            return found, b"no such image" in proc.stderr.lower()
        (said,) = json.loads(proc.stdout)
        labels = (said.get("Config") or {}).get("Labels") or {}
        found.update(id=said["Id"], harness_hash=labels.get(LABEL))
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError, KeyError, TypeError):
        return found, False
    return found, True


def inspect(name: str | None = None) -> dict:
    """The image's id and the harness hash it was labelled with. Both are None when Docker has no such image
    or cannot be asked. `name` is the configured base image when none is given."""
    return _ask(name or paths.base())[0]


def _remedy(name: str) -> str:
    return (f"build it with `airlock-sandbox build-image --name {name}`, or pull the copy built from this checkout "
            f"and check it with `airlock-sandbox check-image {name}`")


def stale(name: str | None = None) -> str | None:
    """Why the image should be rebuilt, in one line, or None when it holds this checkout's harness. `name` is the
    configured base image when none is given."""
    name = name or paths.base()
    found, asked = _ask(name)
    if not asked:
        return f"cannot ask Docker about the sandbox image {name}; is Docker running?"
    if found["id"] is None:
        return f"the sandbox image {name} is not on this machine; {_remedy(name)}"
    if found["harness_hash"] is None:
        return f"the sandbox image {name} has no harness label; {_remedy(name)}"
    if found["harness_hash"] != harness_hash():
        return f"the sandbox image {name} holds an older harness than this checkout; {_remedy(name)}"
    return None


def check(name: str) -> str | None:
    """Why the image does not hold this checkout's harness, or None when it does. Both the label and the harness
    run inside the image are asked: a layer on top can change or replace a label, and only what runs is the
    harness. Docker is never asked to pull: an image that is not here is a problem."""
    if why := paths.image_name_problem(name):
        return why
    found, asked = _ask(name)
    ours = harness_hash()
    if not asked:
        return f"cannot ask Docker about the image {name}; is Docker running?"
    if found["id"] is None:
        return f"the image {name} is not on this machine; airlock never pulls one, so pull or build it first"
    if found["harness_hash"] is None:
        return f"the image {name} has no harness label"
    if found["harness_hash"] != ours:
        return f"the image {name} is labelled with another harness than this checkout's"
    inside = inside_hash(found["id"])
    if inside is None:
        return f"the harness inside the image {name} could not be run"
    if inside != ours:
        return f"the harness inside the image {name} is not this checkout's, although its label says it is"
    return None
