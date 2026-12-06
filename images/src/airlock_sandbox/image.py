"""The sandbox image: which harness it was built from, and whether that is the harness in this checkout."""
from __future__ import annotations

import hashlib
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
