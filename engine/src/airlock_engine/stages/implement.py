"""Starts a worker, or resumes the one the run has, with the text for this iteration."""
from __future__ import annotations

import hashlib
from pathlib import Path

from airlock_sandbox.openshell import SandboxError

from .. import crossing, gitio, worker
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def _line(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return lines[0] if lines else type(exc).__name__


def _gone(ctx: Context) -> str:
    """Which fault it is when a worker did not finish properly: the sandbox died, or only the worker did."""
    return "worker_lost" if ctx.session is not None and ctx.session.state() else "worker_crashed"


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _clean(ctx: Context, value: object) -> object:
    """Text decoded from the worker's output, with the credential gone. The lines were redacted as they came,
    but an escape in the JSON can spell the credential so that only the decoded text holds it."""
    return ctx.session.redact(value.encode()).decode() if isinstance(value, str) else value


def given(ctx: Context, node: StageNode) -> dict:
    """Decide, before the stage starts, whether the worker is fresh and what it is told."""
    settings = node.settings
    # A session that never printed its conversation's id has nothing to resume.
    fresh = (ctx.session is None or ctx.session_id is None or settings.get("session", "continue") == "fresh"
             or ctx.session_rounds >= settings.get("fresh_after", ctx.lane.budgets.iterations + 1))
    try:
        crossed = crossing.from_run(ctx.signals, ctx.outputs, ctx.iteration - 1)
    except Exception as exc:
        # A run whose last iteration cannot be read is broken; it must never look like a first round.
        raise Fault("misconfigured", f"what the last iteration found cannot be read: {type(exc).__name__}") from None
    body, build = ctx.ticket().body, ctx.lane.build.command
    text = crossing.first_prompt(body, build) if crossed is None else crossing.repair_prompt(body, build, crossed)
    ctx.plan = {"fresh": fresh, "text": text}
    return {"mode": "fresh" if fresh else "resumed",
            "prompt_hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
            "trajectory": f"trajectory-{ctx.seq}.jsonl"}


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    settings, plan, folder = node.settings, ctx.plan, ctx.stage_dir()
    prepared = ctx.out("prepare")
    clone = Path(prepared["clone"])
    start = gitio.rev(clone, prepared["branch"])
    if plan["fresh"]:
        ctx.drop_session()
        # A fresh worker gets the branch as it was last pushed, and the spec as it is on the base branch.
        gitio.checkout(clone, prepared["branch"], folder / "work", ctx.lane.commit.name, ctx.lane.commit.email)
        gitio.export(clone, prepared["base_commit"], ctx.lane.spec, folder / "spec")
        try:
            ctx.session = ctx.services.sandboxes.open_worker(
                repo=folder / "work", spec=folder / "spec", credential=ctx.lane.credential,
                on_start=lambda name: ctx.event("sandbox_started", {"name": name, "role": "worker"}))
        except SandboxError as exc:
            raise Fault("sandbox_failed", _line(exc)) from None
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    reader = worker.Reader(trajectory, lambda call: ctx.event(
        "model_call", {"stage": "implement", "iteration": ctx.iteration,
                       **{key: _clean(ctx, value) for key, value in call.items()}}))
    argv = worker.command(plan["text"], program=settings.get("program", ["claude"]), model=settings.get("model"),
                          max_turns=settings.get("max_turns", 60), resume=None if plan["fresh"] else ctx.session_id)
    try:
        ran = ctx.session.run(argv, timeout=ctx.lane.budgets.stage_minutes * 60, on_line=reader.feed)
    except SandboxError as exc:
        raise Fault(_gone(ctx), _line(exc)) from None
    finally:
        reader.close()
    (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
    if kind := reader.fault():
        raise Fault(kind, "reported by the worker's own output")
    if reader.session_id:
        ctx.session_id = _clean(ctx, reader.session_id)
    output = {"session": ctx.session_id, "mode": "fresh" if plan["fresh"] else "resumed", "exit": ran.exit_code,
              "turns": None, "tool_calls": reader.tool_calls, "output_tokens": 0, "trajectory": str(trajectory),
              "summary": None, "cost_usd": 0.0, "session_cost_usd": ctx.session_cost, "start_commit": start}
    if ran.timed_out:
        # Claude Code reports cost when it ends; a run ended at its limit shows up in the next round's difference.
        ctx.session_rounds += 1
        return "timeout", output
    result = reader.result
    if result is None:
        raise Fault(_gone(ctx), f"the worker ended with exit status {ran.exit_code} and no result")
    ctx.session_rounds += 1
    total = result.get("total_cost_usd")
    total = float(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else ctx.session_cost
    # The cost Claude Code reports is a running total for the conversation; this stage's is the difference.
    cost, ctx.session_cost = round(max(total - ctx.session_cost, 0.0), 6), total
    said = result.get("result")
    (folder / "summary.md").write_text(_clean(ctx, said if isinstance(said, str) else ""))
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    output.update(turns=_whole(result.get("num_turns")), output_tokens=_whole(usage.get("output_tokens")) or 0,
                  summary=str(folder / "summary.md"), cost_usd=cost, session_cost_usd=total)
    return "done", output
