"""Runs every scenario and builds the scorecard."""
from __future__ import annotations

import hashlib
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import generators, runner, sealed
from .loader import Holdouts
from .models import ScenarioResult, Scorecard


def holdouts_hash(root: Path) -> str:
    digest = hashlib.sha256()
    files = (p for p in Path(root).rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return "sha256:" + digest.hexdigest()


def source_hash(package: Path | None = None) -> str:
    """Identifies the harness's own source: every .py file of the package, by name and content. The same files
    are in a checkout and in an image built from it, so each side can work the figure out for itself."""
    package = Path(__file__).parent if package is None else Path(package)
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        digest.update(path.relative_to(package).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return "sha256:" + digest.hexdigest()


def roll_up(criteria: list[str], results: list[ScenarioResult]) -> dict[str, str]:
    status: dict[str, str] = {}
    for criterion in criteria:
        found = [r.result for r in results if criterion in r.criteria]
        if not found:
            status[criterion] = "not_tested"
        elif "fail" in found:
            status[criterion] = "not_met"
        elif "error" in found:
            status[criterion] = "error"
        else:
            status[criterion] = "met"
    return status


def run_suite(holdouts: Holdouts, build: Path, *, build_label: str, seed: int, seal: bool | None = None) -> Scorecard:
    """seal: None seals the program under test when the kernel can; True insists, and raises Unsealable when it cannot."""
    if seal and not sealed.available():
        version = sealed.abi()
        why = "Landlock is not available" if version < 1 else f"Landlock ABI {sealed.NEEDED} is needed; this kernel has {version}"
        raise sealed.Unsealable(0, f"cannot seal the program under test: {why}")
    seal = sealed.available() if seal is None else seal
    started = datetime.now(timezone.utc)
    clock = time.monotonic()
    before = holdouts_hash(holdouts.root)
    scenarios = [*holdouts.scenarios, *generators.generate(holdouts, seed)]

    results: list[ScenarioResult] = []
    # A process the program left behind may still be writing in its folder while this one is cleared.
    with tempfile.TemporaryDirectory(prefix="airlock-", ignore_cleanup_errors=True) as tmp:
        for number, scenario in enumerate(scenarios):
            began = time.monotonic()
            outcome = runner.run_scenario(scenario, holdouts, build, Path(tmp) / f"{number:05d}", seal=seal)
            results.append(ScenarioResult(
                id=scenario.id, criteria=scenario.criteria, result=outcome.result,
                step=outcome.step, reason=outcome.reason, refused_calls=outcome.refused_calls,
                duration_s=round(time.monotonic() - began, 3),
            ))
    try:
        after = holdouts_hash(holdouts.root)
    except OSError:
        after = None  # e.g. the program made a file unreadable: that is a change too
    if after != before:
        # The program under test wrote to the hidden tests: nothing it "passed" can be trusted.
        changed = {"result": "error", "step": None, "reason": "the hidden tests changed during the run"}
        results = [r.model_copy(update=changed) for r in results]

    return Scorecard(
        harness_version=source_hash(), project=holdouts.manifest.project, holdouts_hash=before,
        build_label=build_label, seed=seed, sealed=seal, started_at=started.isoformat(timespec="seconds"),
        duration_s=round(time.monotonic() - clock, 3), scenarios=results,
        criteria=roll_up(holdouts.manifest.criteria, results),
    )
