"""The sandbox image: which harness it was built from, and whether that is the harness in this checkout."""
from __future__ import annotations

import hashlib
import json
import subprocess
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


def build(name: str = paths.IMAGE) -> str:
    """Build the local Docker image OpenShell starts sandboxes from, labelled with the harness it holds."""
    subprocess.run(["docker", "build", "-f", str(paths.HERE / "Dockerfile"), "-t", name,
                    "--build-arg", f"HARNESS_HASH={harness_hash()}", str(paths.HERE.parent)], check=True)
    return name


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


def inspect(name: str = paths.IMAGE) -> dict:
    """The image's id and the harness hash it was labelled with. Both are None when Docker has no such image
    or cannot be asked."""
    return _ask(name)[0]


def stale(name: str = paths.IMAGE) -> str | None:
    """Why the image should be rebuilt, in one line, or None when it holds this checkout's harness."""
    found, asked = _ask(name)
    if not asked:
        return f"cannot ask Docker about the sandbox image {name}; is Docker running?"
    if found["id"] is None:
        return f"the sandbox image {name} is not built; run `airlock-sandbox build-image`"
    if found["harness_hash"] is None:
        return f"the sandbox image {name} has no harness label; run `airlock-sandbox build-image`"
    if found["harness_hash"] != harness_hash():
        return f"the sandbox image {name} holds an older harness than this checkout; run `airlock-sandbox build-image`"
    return None
