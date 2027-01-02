"""Runs every scenario and builds the scorecard."""
from __future__ import annotations

import hashlib
import os
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from . import generators, runner, sealed
from .loader import Holdouts
from .models import Scenario, ScenarioResult, Scorecard

R = TypeVar("R", runner.Outcome, ScenarioResult)
MOST_AT_ONCE = 4   # each scenario's programs need memory of their own, and a test sandbox has little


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


def side_by_side(holdouts: Holdouts, sealed_: bool) -> int:
    """How many scenarios to run at once: one for each processor the harness may use, MOST_AT_ONCE at most, and no
    more than the manifest's at_once. One when the programs are not sealed: nothing then walls them off."""
    if not sealed_:
        return 1
    processors = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return min(processors, MOST_AT_ONCE, holdouts.manifest.at_once or MOST_AT_ONCE)


def in_turn(scenarios: list[Scenario], at_once: int, one: Callable[[Scenario, bool], R], stands: Callable[[R], bool],
            again: Callable[[R, R], R] = lambda first, alone: alone) -> list[R]:
    """Every scenario's result, in order. Those that run beside others count when they pass. Any other is run again
    with nothing beside it, and that result counts, unless `stands` says the first one does: a busy machine or a
    neighbour can keep good work from passing, and must never decide."""
    if at_once == 1:
        return [one(each, False) for each in scenarios]
    with ThreadPoolExecutor(at_once) as pool:
        results = list(pool.map(lambda each: one(each, True), scenarios))
    for number, first in enumerate(results):
        if first.result != "pass" and not stands(first):
            results[number] = again(first, one(scenarios[number], False))
    return results


def run_suite(holdouts: Holdouts, build: Path, *, build_label: str, seed: int, seal: bool | None = None,
              at_once: int | None = None, plain: bool = False) -> Scorecard:
    """seal: None seals the program under test when the kernel can; True insists, and raises Unsealable when it cannot.
    at_once: how many scenarios run side by side; None leaves it to side_by_side. plain: the build is one of the
    harness's own stubs, which use nothing but their own input and output. A neighbour cannot make one fail, only
    cut it short, so its fail counts as it is unless it was cut."""
    if seal and not sealed.available():
        version = sealed.abi()
        why = "Landlock is not available" if version < 1 else f"Landlock ABI {sealed.NEEDED} is needed; this kernel has {version}"
        raise sealed.Unsealable(0, f"cannot seal the program under test: {why}")
    seal = sealed.available() if seal is None else seal
    at_once = side_by_side(holdouts, seal) if at_once is None else at_once
    started = datetime.now(timezone.utc)
    clock = time.monotonic()
    before = holdouts_hash(holdouts.root)
    scenarios = [*holdouts.scenarios, *generators.generate(holdouts, seed)]

    cut: set[str] = set()   # the scenarios whose program was ended from outside, or never started
    # A process the program left behind may still be writing in its folder while this one is cleared.
    with tempfile.TemporaryDirectory(prefix="airlock-", ignore_cleanup_errors=True) as tmp:
        places = {id(scenario): number for number, scenario in enumerate(scenarios)}

        def one(scenario: Scenario, beside: bool) -> ScenarioResult:
            number, began = places[id(scenario)], time.monotonic()
            scratch = Path(tmp) / (f"{number:05d}-beside" if beside else f"{number:05d}")
            outcome = runner.run_scenario(scenario, holdouts, build, scratch, seal=seal, beside=beside)
            if outcome.cut:
                cut.add(scenario.id)
            return ScenarioResult(
                id=scenario.id, criteria=scenario.criteria, result=outcome.result,
                step=outcome.step, reason=outcome.reason, refused_calls=outcome.refused_calls,
                duration_s=round(time.monotonic() - began, 3),
            )

        results = in_turn(scenarios, at_once, one,
                          lambda first: plain and first.result == "fail" and first.id not in cut,
                          lambda first, alone: alone.model_copy(update={"beside": first.reason or first.result}))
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
        build_label=build_label, seed=seed, sealed=seal, at_once=at_once, started_at=started.isoformat(timespec="seconds"),
        duration_s=round(time.monotonic() - clock, 3), scenarios=results,
        criteria=roll_up(holdouts.manifest.criteria, results),
    )
