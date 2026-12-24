"""Tests the tests before a good build exists: every scenario must fail on each trivial stub program."""
from __future__ import annotations

import tempfile
from pathlib import Path

from .loader import Holdouts
from .models import BUILT_IN_STUBS
from .scorecard import run_suite

# Fixed by name: a change to one is a change of meaning, and docs/interfaces.md lists them. Shell and cat only.
SCRIPTS = {
    "exit-0": "#!/bin/sh\nexit 0\n",
    "exit-1": "#!/bin/sh\nexit 1\n",
    "exit-2-stderr": "#!/bin/sh\necho stub >&2\nexit 2\n",
    "echo": "#!/bin/sh\ncat\nexit 0\n",
    "empty-json": "#!/bin/sh\necho '{}'\nexit 0\n",
}
assert tuple(SCRIPTS) == BUILT_IN_STUBS


def _write_stub(folder: Path, script: str, holdouts: Holdouts) -> Path:
    for rel in holdouts.manifest.entry_points.values():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
    return folder


def check(holdouts: Holdouts, seed: int, *, seal: bool | None = None, at_once: int | None = None) -> dict:
    """The project's own stubs run one scenario at a time: nearly all fail, and a fail beside others counts only once
    the scenario has failed alone too."""
    allowed = {(entry.scenario, entry.stub) for entry in holdouts.manifest.may_pass}
    allowed |= {(scenario.id, stub) for scenario in holdouts.scenarios for stub in scenario.may_pass}
    report: dict = {"stubs": []}
    error = wrong_pass = False
    failed_everywhere: dict[str, bool] = {}
    # Never in the hidden-tests folder, and removed whatever happens.
    with tempfile.TemporaryDirectory(prefix="airlock-stubs-") as tmp:
        builds = [(name, _write_stub(Path(tmp) / name, SCRIPTS[name], holdouts)) for name in BUILT_IN_STUBS]
        builds += [(stub.name, holdouts.root / stub.path) for stub in holdouts.manifest.stubs]
        for name, build in builds:
            own = name in BUILT_IN_STUBS
            card = run_suite(holdouts, build, build_label=name, seed=seed, seal=seal, at_once=at_once if own else 1,
                             plain=own)
            entry: dict = {"name": name, "passed": [], "errored": []}
            for result in card.scenarios:
                if result.result == "pass":
                    ok = (result.id, name) in allowed
                    wrong_pass = wrong_pass or not ok
                    entry["passed"].append({"id": result.id, "allowed": ok})
                elif result.result == "error":
                    error = True
                    entry["errored"].append(result.id)
                for criterion in result.criteria:
                    failed_everywhere[criterion] = failed_everywhere.get(criterion, True) and result.result == "fail"
            report["stubs"].append(entry)
    report["proved"] = [c for c in holdouts.manifest.criteria if failed_everywhere.get(c, False)]
    report["error"] = error
    report["ok"] = not error and not wrong_pass
    return report
