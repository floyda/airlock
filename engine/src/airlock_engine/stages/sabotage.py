"""On a lane with `sabotage`, after an attempt has met its gate and before it is delivered: `sample` of the ticket's own
gate criteria, drawn with a recorded seed, are each handed to a saboteur, a worker asked for the smallest change after
which that one criterion is no longer met. Its commit is built and tested in sandboxes as an attempt is. Caught: the
hidden tests now say not met. Escaped: they still say met, and the diff is kept in the run's folder for the owner.
Void: it made no commit, did not build, or could not be run. Nothing a saboteur writes is pushed, delivered or kept
in a repository, and what it finds never stops the ticket: it is a report (airlock-lab design note
2026-12-18-airlock-saboteur-design.md)."""
from __future__ import annotations

import json
import random
import secrets
from pathlib import Path

from airlock_sandbox.launcher import BUILD_BRANCH, BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError

from .. import crossing, faults, gitio, lane_images, network, prices, worker
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from ..meter import client as meter_client
from . import implement

BRANCH = "airlock-sabotage"   # the saboteur's branch, in the run's own clone only; deleted when it is done
DIFF_MAX = 256 * 1024         # the most of an escaped change's diff that is kept
RESULTS = ("caught", "escaped", "void")


def draw(criteria: list[str], sample: int, seed: int) -> list[str]:
    """The criteria tried: `sample` of them, all when fewer. The same seed draws the same ones."""
    pool = sorted(set(criteria))
    return sorted(random.Random(seed).sample(pool, min(sample, len(pool))))


def _open(ctx: Context, folder: Path, clone: Path, tip: str, prepared: dict) -> None:
    """A fresh worker sandbox holding the attempt's commit on a branch of its own, and the spec."""
    ctx.drop_session()
    implement._copy_spec(ctx.lane.spec, folder / "spec")
    gitio.bundle(clone, tip, BRANCH, folder / "work.bundle")
    meter = implement._meter(ctx)

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "saboteur"})
        if meter is not None:
            meter.beat(name, ctx.run_key)

    images = lane_images.for_run(ctx.lane, clone, prepared["base_commit"], ctx.base_image)
    try:
        ctx.session = ctx.services.sandboxes.open_worker(
            bundle=folder / "work.bundle", branch=BRANCH, identity=(ctx.lane.commit.name, ctx.lane.commit.email),
            spec=folder / "spec", credential=ctx.lane.credential, on_start=named, image=images["dev"],
            packages=ctx.lane.packages,
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise Fault("meter_unreachable", "the meter did not answer when the saboteur's sandbox was named") from None
    except SandboxError as exc:
        raise Fault("sandbox_failed", faults.whole(exc)) from None


def _sabotage(ctx: Context, folder: Path, criterion: str, limit: float, spent: float) -> tuple[float, bool]:
    """Run one saboteur to its end. Returns what it cost, and whether its model declined."""
    setting = ctx.lane.sabotage
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": "sabotage", "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(folder / "trajectory.jsonl", on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage="sabotage")
    argv = worker.command(crossing.sabotage_prompt(criterion, ctx.lane.build.command), program=["claude"],
                          model=setting.model, max_turns=setting.max_turns, resume=None, web_search=False,
                          cache=ctx.lane.cache,
                          attribution=getattr(ctx.lane, "footprint", None) is None)
    try:
        ran, _ = implement._work(ctx, argv, reader, spend, limit_usd=limit, room_usd=ctx.most() - ctx.spent - spent)
    except Fault as fault:
        so_far = ctx.stage_cost() if ctx.stage_cost is not None else spend.usd
        raise _Spent(fault, round(max(float(so_far), spend.usd), 6)) from None
    result = reader.result or {}
    total = result.get("total_cost_usd")
    cost = float(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else spend.usd
    if ctx.metered is not None:
        cost = max(cost, ctx.metered)
    if kind := reader.fault():
        raise _Spent(Fault(kind, "reported by the saboteur's own output"), cost)
    if network.lost(ctx, reader) and not ran.timed_out:
        raise _Spent(Fault("connection_lost", "the saboteur's own output shows its last model call could not reach "
                                              "the model"), cost)
    if ran.timed_out or reader.result is None:
        raise _Spent(Fault("worker_crashed", "the saboteur ended with no result"), cost)
    return round(cost, 6), reader.turned_down()


class _Spent(Exception):
    """A saboteur that ended in a fault, and what it had cost by then."""

    def __init__(self, fault: Fault, cost: float) -> None:
        super().__init__(str(fault))
        self.fault, self.cost = fault, cost


def _taken(ctx: Context, folder: Path, clone: Path, tip: str) -> str | None:
    """The saboteur's commit, brought into the run's clone as collect brings a worker's: None when there is none."""
    file = folder / "commits.bundle"
    try:
        refused = ctx.session.pull_commits(file, tip)
    except SandboxError:
        return None
    if refused is not None or not file.exists():
        return None
    after = gitio.fetch_bundle(clone, file, base=tip)
    if after is None or after == tip or not gitio.is_ancestor(clone, tip, after):
        return None
    if ctx.session.scan(clone, tip, after) is not None:
        gitio.forget_fetch(clone)
        raise Fault("secret_in_repo", "the credential was found in a saboteur's commit; nothing of it was kept")
    return after


def _judged(ctx: Context, folder: Path, clone: Path, commit: str, criterion: str, prepared: dict) -> dict:
    """The saboteur's commit built and tested in sandboxes, as an attempt is; the host never builds or runs it."""
    images = lane_images.for_run(ctx.lane, clone, prepared["base_commit"], ctx.base_image)
    gitio.bundle(clone, commit, BUILD_BRANCH, folder / "source.bundle")
    out = folder / "validation"
    try:
        ctx.services.sandboxes.validate(
            bundle=folder / "source.bundle", build_cmd=ctx.lane.build.command, built_dir=ctx.lane.build.built_dir,
            holdouts=ctx.lane.holdouts, out=out, label=commit[:12], test_limit=ctx.lane.budgets.stage_minutes * 60,
            max_mb=ctx.lane.build.max_mb, build_image=images["dev"], test_image=images["run"],
            packages=ctx.lane.packages, build_limit=ctx.lane.budgets.stage_minutes * 60,
            on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except BuildFailed:
        return {"result": "void", "reason": "build_failed"}
    except NoResults:
        return {"result": "void", "reason": "no_results"}
    except SandboxError:
        return {"result": "void", "reason": "sandbox_failed"}
    try:
        card = json.loads((out / "scorecard.json").read_text())
        verdict = card["criteria"].get(criterion)
        under = [each.get("result") == "pass" for each in card["scenarios"] if criterion in each["criteria"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"result": "void", "reason": "no_results"}
    counts = {"failing": under.count(False), "checks": len(under)}
    if verdict == "not_met":
        return {"result": "caught", **counts}
    if verdict == "met":
        return {"result": "escaped", **counts}
    return {"result": "void", "reason": "untestable"}


def _diff(clone: Path, tip: str, commit: str, dest: Path) -> str | None:
    """The escaped change as text, for the owner: read on the host as a diff, never written out as files."""
    data = gitio._read_capped(["diff", "--no-ext-diff", "--no-textconv", "--no-color", tip, commit], clone)
    if data is None:
        return None
    dest.write_bytes(data[:DIFF_MAX])
    return str(dest)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    setting = ctx.lane.sabotage
    prepared = ctx.out("prepare")
    clone = Path(prepared["clone"])
    tip = gitio.rev(clone, prepared["branch"])   # the attempt about to be delivered
    taken = ctx.out("intake")
    own = [each for each in (taken.get("own") or taken.get("gate") or []) if crossing.NAME.fullmatch(each)]
    seed = secrets.randbits(32)
    chosen = draw(own, setting.sample, seed)
    spent = 0.0
    tried: list[dict] = []
    ctx.stage_cost = lambda: spent
    for number, criterion in enumerate(chosen, start=1):
        ctx.stage_cost = lambda: spent
        folder = ctx.stage_dir() / f"saboteur-{number}"
        folder.mkdir(parents=True, exist_ok=True)
        left = ctx.most() - ctx.spent - spent
        if left < setting.usd:
            tried.append({"id": criterion, "result": "void", "reason": "budget"})
            continue
        try:
            cost = 0.0
            for attempt in (1, 2):
                _open(ctx, folder, clone, tip, prepared)
                try:
                    used, refused = _sabotage(ctx, folder, criterion, setting.usd, spent)
                    cost += used
                    break
                except _Spent as ended:
                    spent += ended.cost
                    # A saboteur the connection dropped is tried once more when the network comes back.
                    if (ended.fault.kind != "connection_lost" or attempt == 2
                            or ctx.most() - ctx.spent - spent < setting.usd):
                        raise ended.fault from None
                    ctx.drop_session()
                    if not network.again(ctx, "sabotage"):
                        raise ended.fault from None
            spent += cost
            commit = _taken(ctx, folder, clone, tip)
            ctx.drop_session()
            if commit is None:
                why = {"reason": faults.REFUSED, "model": setting.model} if refused else {"reason": "no_commit"}
                tried.append({"id": criterion, "result": "void", **why, "cost_usd": cost})
                continue
            found = _judged(ctx, folder, clone, commit, criterion, prepared)
            if found["result"] == "escaped":
                found["diff"] = _diff(clone, tip, commit, folder / "escaped.diff")
            tried.append({"id": criterion, **found, "cost_usd": cost})
        except Fault as fault:
            # What stops a saboteur never stops the ticket: it is void, and the attempt is delivered as it is.
            tried.append({"id": criterion, "result": "void", "reason": fault.kind})
        finally:
            ctx.drop_session()
            gitio.forget_fetch(clone)
            for name in (BRANCH, BUILD_BRANCH):
                if gitio.has_branch(clone, name):
                    gitio.git("branch", "-D", name, cwd=clone)
    ctx.stage_cost = None
    counts = {each: sum(1 for one in tried if one["result"] == each) for each in RESULTS}
    return "done", {"seed": seed, "tried": tried, **counts, "cost_usd": round(spent, 6)}
