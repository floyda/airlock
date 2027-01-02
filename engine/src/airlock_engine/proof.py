"""The hidden tests tried against stub programs: whether any scenario passes a build that does nothing useful, and
the record of each pass by the hidden tests' hash, so that a ticket is never judged on tests no stub was tried
against (airlock-lab design note 2026-12-16-airlock-stubs-for-new-hidden-tests-design.md)."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from airlock_harness.scorecard import holdouts_hash as _hash

from . import scenarios
from .crossing import NAME
from .ledger import Ledger, broken

PROBLEMS = "stubs-problems.txt"
EVENT = "stubs"


def holdouts_hash(holdouts: Path) -> str:
    """The hidden tests' hash, as a scorecard carries it: read from their files on the host, running nothing."""
    return _hash(holdouts)


class Weak(Exception):
    """A scenario passed a stub it may not, or could not be judged on one. `lines` name them, for the run's folder;
    `idents` are their ids."""

    def __init__(self, lines: list[str], idents: set[str] = frozenset()) -> None:
        super().__init__(f"{len(lines)} problem(s)")
        self.lines, self.idents = lines, set(idents)


def tried(sandboxes, holdouts: Path, out: Path, *, image: str | None, test_limit: int,
          on_start: Callable[[str, str], None]) -> dict:
    """Run the stubs check in a test sandbox and read its report. Returns the hash it was run on and the criteria it
    proved; raises Weak naming each scenario that passed a stub it may not, or that a stub left unjudged. Raises the
    sandbox package's NoResults and SandboxError as they come."""
    before = holdouts_hash(holdouts)
    status = sandboxes.stubs(holdouts=holdouts, out=out, image=image, test_limit=test_limit, on_start=on_start)
    report = json.loads((out / "stubs.json").read_text(encoding="utf-8"))
    lines: list[str] = []
    idents: set[str] = set()
    for entry in report.get("stubs") or []:
        name = entry.get("name")
        passed = [str(each.get("id")) for each in entry.get("passed") or [] if not each.get("allowed")]
        errored = [str(each) for each in entry.get("errored") or []]
        lines += [f"{each} passes the stub {name}" for each in passed]
        lines += [f"{each} could not be judged on the stub {name}" for each in errored]
        idents.update(passed, errored)
    if status != 0 or not report.get("ok") or lines:
        raise Weak(lines or [f"the stubs check ended with exit status {status}"], idents)
    proved = [each for each in report.get("proved") or [] if isinstance(each, str) and NAME.fullmatch(each)]
    return {"holdouts_hash": before, "proved": proved}


def latest(ledger: Ledger, wanted: str) -> dict | None:
    """The latest passed stubs record for hidden tests with this hash, from any run in the ledger, or None."""
    found = None
    for run in ledger.runs():
        for event in ledger.events(run.run_id):
            if event.kind == EVENT and event.body.get("holdouts_hash") == wanted:
                found = {**event.body, "run": run.run_id}
    return found


def problem(ledger_path: Path, holdouts: Path, lane: str) -> str | None:
    """Why a ticket lane may not be judged on its hidden tests yet, or None: no passed stubs record for them as
    they are now."""
    try:
        wanted = holdouts_hash(holdouts)
    except OSError:
        return None   # the folder's own problems are reported elsewhere
    record = None
    if ledger_path.is_file():
        ledger = Ledger(ledger_path, readonly=True)
        try:
            record = latest(ledger, wanted)
        finally:
            ledger.close()
    if record is None:
        said = f"lane {lane}: no stubs run has passed on the hidden tests as they are now; "
        if len(scenarios.specs_named(holdouts)) > 1:
            return said + "the run that agrees the last chunk on an older spec tries them"
        return said + f"run `airlock stubs --lane {lane}`"
    return None


TICKET = "stubs"   # `airlock stubs` runs are stubs-1, stubs-2, ... on the lane they try


def start(config, name: str, *, services=None) -> tuple[str, str, str]:
    """`airlock stubs --lane NAME`: try the lane's hidden tests against the stubs in a test sandbox, and record a pass
    by their hash, for hidden tests the owner wrote or changed by hand. Returns the run's id, result and reason."""
    from . import control
    from .context import Services
    from .sandboxes import Real
    from . import forge
    from . import maps
    from .stages import write_scenarios
    if name in config.lanes:
        holdouts, limit = config.lanes[name].holdouts, config.lanes[name].budgets.stage_minutes * 60
    elif name in config.joint:
        holdouts, limit = config.joint[name].holdouts, config.joint[name].test_minutes * 60
    elif name in config.agree and config.agree[name].agree.scenarios is not None:
        holdouts, limit = config.agree[name].agree.scenarios.holdouts, config.agree[name].budgets.stage_minutes * 60
    else:
        raise control.CannotStart("no_such_lane", [f"there is no lane {name} with hidden tests"])
    sandboxes = (services or Services(sandboxes=Real(config.base), forge=forge.Local())).sandboxes
    home = control.made_home(config)
    if (changed := broken(home / "ledger.db")) is not None:
        raise control.CannotStart("other", [changed])
    ledger = Ledger(home / "ledger.db")
    try:
        run_id = ledger.new_run(TICKET, name, "sha256:" + "0" * 64)
        folder = home / "runs" / run_id
        with control.locked(folder):
            ledger.add(run_id, "run_started", {"ticket": TICKET, "lane": name, "resumed": False, "stubs": True})
            try:
                record = tried(sandboxes, holdouts, folder / "stubs", image=config.base, test_limit=limit,
                               on_start=lambda role, made: ledger.add(run_id, "sandbox_started",
                                                                      {"name": made, "role": role}))
            except Weak as exc:
                (folder / PROBLEMS).write_text("".join(f"{line}\n" for line in exc.lines), encoding="utf-8")
                result, reason = "failed", f"{len(exc.lines)} scenario(s) pass a stub they may not; see {PROBLEMS}"
                reason += write_scenarios.said(write_scenarios.write_again(config, holdouts, exc.idents))
            except Exception as exc:
                result, reason = "stopped", f"the stubs check could not run ({type(exc).__name__})"
            else:
                ledger.add(run_id, EVENT, {**record, "ok": True})
                result, reason = "passed", ""
                # Early, before a change to the rules needs it: can the map of marks be used on this product? Whatever
                # it finds, the stubs check has passed.
                if name in config.lanes and (line := maps.try_it(
                        config, name, folder / "map", sandboxes=sandboxes, ledger=ledger,
                        forge=services.forge if services is not None else None,
                        event=lambda kind, body: ledger.add(run_id, kind, body))):
                    ledger.add(run_id, maps.SAID, {"line": line})
            ledger.add(run_id, "graph_result", {"result": result, "reason": reason, "stopped_at": None,
                                                "code": "" if result == "passed" else "other"})
            ledger.add(run_id, "run_closed", {})
        return run_id, result, reason
    finally:
        ledger.close()
