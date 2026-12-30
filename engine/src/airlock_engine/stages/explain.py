"""The explainer of a handed-back agreement run: one worker in a fresh sandbox, given the spec, the answer format and
the cases that did not agree with what each reader gave, by number. It writes a report, taken out as capped bytes and
kept beside the disagreements report on the host. Nothing it wrote is run, and it never changes the run's result: every
fault inside it becomes the one signal `done`, with a reason in fixed words. The output holds counts, a path and that
reason, never a case or a word of the report."""
from __future__ import annotations

import hashlib
import json
import re
import traceback
from collections.abc import Iterable
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import EXPLANATION

from .. import agreement_files, crossing, network, pool, prices, worker
from ..context import Context
from ..faults import REFUSED, Fault
from ..graph import StageNode
from ..meter import client as meter_client
from . import implement, read

MAX_BYTES = 32 * 1024
TURNS = 80


def turns(size: int) -> int:
    """The explainer's turns: TURNS, and one for each 32 KB of disagreements it is handed, each holding a case's
    input, since it reads a large file in parts."""
    return TURNS + agreement_files.extra_turns(size)


def _handed(folder: Path) -> int:
    """The bytes of the disagreements the explainer is handed."""
    return sum(each.stat().st_size for each in (folder / "disagreements").iterdir())
REASONS = {
    "budget": "less than the explainer's cap was left of the run's cost limit",
    "spec_changed": "the specification has changed since the readers read it",
    "cases_changed": "the chunk's cases have changed since the readers read them",
    "unreadable": "what the readers wrote could not be read from the run's folder",
    "sandbox_failed": "the explainer's sandbox could not be started",
    "no_image": "the readers' image is not built; airlock check says how to build it",
    "misconfigured": "the lane's credential could not be read for the explainer",
    "error": "the explainer stopped on an error in airlock",
    "meter_unreachable": "the meter did not answer",
    "over_budget": "the explainer reached its cost cap",
    "worker_lost": "the explainer's sandbox stopped while it worked",
    "worker_crashed": "the explainer ended before it finished",
    "denied": "the gateway refused the explainer",
    REFUSED: "the model declined to explain them",
    "reader_refused": "a reader's model declined, so there is nothing to explain",
    "timed_out": "the explainer ran out of time",
    "nothing_written": "the explainer wrote no report",
    "connection_lost": "the connection was lost",
    "too_large": "the explainer's report was over 32 KB",
    "credential": "the explainer's report held the credential and was withheld",
    "already_there": "a report of that name is already there; reports are never written over",
}


class _No(Exception):
    """Why there is no explanation: one key of REASONS."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def left_out_line(count: int) -> str:
    return (f"{count} case{'s' if count != 1 else ''} that did not agree "
            f"{'were' if count != 1 else 'was'} left out; the explainer was given the first {crossing.EXPLAIN_MAX_CASES}.")


def _chosen(report: dict) -> tuple[list[dict], int]:
    """The cases to hand over: those no reader called undecided first, then the rest, each in id order; at most
    EXPLAIN_MAX_CASES. And how many were left out."""
    cases = sorted(report.get("disagreed") or [], key=lambda each: (
        any("undecided" in said for said in each["readers"]), each["case"]))
    return cases[:crossing.EXPLAIN_MAX_CASES], max(len(cases) - crossing.EXPLAIN_MAX_CASES, 0)


def _said(said: dict) -> dict:
    """One reader's word on a case, by number only: never the model."""
    kept = {key: said[key] for key in ("answer", "undecided", "refused") if key in said}
    return {"reader": said["reader"], **kept}


def _input(data: bytes) -> object:
    """A case's input as the readers had it: its JSON value when it is JSON, else its text."""
    try:
        return json.loads(data)
    except ValueError:
        return data.decode("utf-8", errors="replace")


def _given(ctx: Context, report: dict, folder: Path) -> tuple[int, int]:
    """Put what the explainer is handed in the stage's folder: the spec and the cases as the readers had them,
    checked by their hashes, the format, and one file for each case that did not agree. Returns how many cases were
    given and how many left out."""
    given = ctx.lane.agree
    try:
        schema = agreement_files.load_format(given.format)
        pairs = agreement_files.case_files(given.cases, report["chunk"], agreement_files.limits(given))
    except (agreement_files.FormatError, agreement_files.CasesError, KeyError):
        raise _No("cases_changed") from None
    if "sha256:" + hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest() != report.get("format_hash"):
        raise _No("spec_changed")
    try:
        spec_hash = implement._copy_spec(given.spec, folder / "spec")
    except (implement._TooLarge, implement._Unfit):
        raise _No("spec_changed") from None
    if spec_hash != report.get("spec_hash"):
        raise _No("spec_changed")
    try:
        chunk_hash = read._copy_cases(pairs, folder / "cases", agreement_files.limits(given))
    except Fault:
        raise _No("cases_changed") from None
    if chunk_hash != report.get("chunk_hash"):
        raise _No("cases_changed")
    (folder / "answer.schema.json").write_text(json.dumps(schema, sort_keys=True))
    listed = dict(pairs)
    chosen, left_out = _chosen(report)
    out = folder / "disagreements"
    out.mkdir()
    for each in chosen:
        ident = each["case"]
        if ident not in listed:
            raise _No("cases_changed")
        record = {"case": ident, "input": _input((folder / "cases" / ident).read_bytes()),
                  "readers": [_said(said) for said in each["readers"]]}
        (out / f"{ident}.json").write_text(json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False))
    return len(chosen), left_out


def _open(ctx: Context, folder: Path) -> None:
    meter = implement._meter(ctx)

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "explainer"})
        if meter is not None:
            meter.beat(name, ctx.run_key)

    try:
        reader_image = ctx.services.sandboxes.reader_image(ctx.lane)
    except Fault:
        raise _No("no_image") from None
    try:
        ctx.session = ctx.services.sandboxes.open_explainer(
            spec=folder / "spec", disagreements=folder / "disagreements",
            answer_format=folder / "answer.schema.json", credential=ctx.lane.credential, on_start=named,
            image=reader_image,
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise _No("meter_unreachable") from None
    except SandboxError:
        raise _No("sandbox_failed") from None


def _work(ctx: Context, folder: Path, cap: float, model: str, handed: int = 0) -> tuple[bytes, dict]:
    """Run the explainer and take its report out. Returns the report's bytes and what the stage records of the
    worker. Raises _No with why there is no report."""
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": "explain", "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage="explain")
    argv = worker.command(crossing.explainer_prompt(), model=model, web_search=False, max_turns=turns(handed),
                          cache=ctx.lane.cache, tools=worker.READER_TOOLS)
    ctx.stage_searches = lambda: spend.searches
    try:
        ran, _ = implement._work(ctx, argv, reader, spend, limit_usd=cap)
    except Fault as fault:
        raise _No("denied" if fault.ended_by == "denied" else fault.kind if fault.kind in REASONS
                  else "worker_crashed") from None
    (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
    if kind := reader.fault():
        raise _No("denied" if reader.denied else kind if kind in REASONS else "worker_crashed")
    if reader.refused():
        raise _No(REFUSED)
    if ran.timed_out:
        raise _No("timed_out")
    if network.lost(ctx, reader):
        raise _No("connection_lost")
    taken = folder / "explanation.md"
    try:
        ctx.session.pull_capped(EXPLANATION, taken, limit=MAX_BYTES)
    except openshell.OverLimit:
        raise _No("too_large") from None
    except SandboxError:
        raise _No(REFUSED if reader.turned_down() else "nothing_written") from None
    data = taken.read_bytes()
    if ctx.session.redact(data) != data:
        taken.unlink()
        raise _No("credential")
    result = reader.result or {}
    total = result.get("total_cost_usd")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        ctx.stage_cost = lambda: float(total)   # the worker's own figure, as a reader's is taken
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    return data, {"trajectory": str(trajectory), "exit": ran.exit_code,
                  "turns": implement._whole(result.get("num_turns")), "tool_calls": reader.tool_calls,
                  "output_tokens": implement._whole(usage.get("output_tokens")) or 0}


def _explained(ctx: Context, folder: Path, already: float) -> tuple[bytes, dict]:
    """The explainer, run once more when the connection dropped and came back (network.again). If it drops again,
    its reason says the connection was lost, and the run is handed back as it would be. What the first one spent
    stays in the stage's cost."""
    setting = ctx.lane.agree.explain
    first = 0.0
    for attempt in (1, 2):
        if attempt == 2 and ctx.limit() - ctx.spent - already - first < setting.usd:
            raise _No("budget")
        _open(ctx, folder)
        try:
            return _work(ctx, folder, setting.usd, setting.model, _handed(folder))
        except _No as no:
            if no.reason != "connection_lost" or attempt == 2:
                raise
            first = _cost(ctx)
            ctx.drop_session()
            if not network.again(ctx, "explain", stop=False):
                raise
        finally:
            ctx.drop_session()
            if attempt == 2:
                implement.add_spent(ctx, first)
    raise AssertionError("unreachable")


def _cost(ctx: Context) -> float:
    """What the explainer cost, however it ended: the worker's running figure, the meter's when it saw more."""
    cost = float(ctx.stage_cost()) if ctx.stage_cost is not None else 0.0
    if ctx.metered is not None:
        cost = max(cost, ctx.metered)
    return round(cost, 6)


def explain(ctx: Context, report_path: Path, dest: Path, folder: Path | None = None, already: float = 0.0) -> dict:
    """Explain the disagreements report at report_path into dest, a file that must not be there. Never raises a
    fault: returns the stage's output, with `explained` and, when it is false, the reason. In a pool, each chunk is
    explained in a folder of its own, and `already` is what the stage spent on the chunks before it."""
    setting = ctx.lane.agree.explain
    folder = folder or ctx.stage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    output: dict = {"model": setting.model, "cases": 0, "left_out": 0}
    ctx.drop_session()   # the explainer never meets a reader's sandbox
    ctx.metered = None
    ctx.stage_cost = None
    try:
        if ctx.limit() - ctx.spent - already < setting.usd:
            raise _No("budget")
        if dest.exists():
            raise _No("already_there")
        try:
            report = json.loads(report_path.read_text())
        except (OSError, ValueError):
            raise _No("unreadable") from None
        output["cases"], output["left_out"] = _given(ctx, report, folder)
        data, worked = _explained(ctx, folder, already)
        output.update(worked)
        if output["left_out"]:
            data = (left_out_line(output["left_out"]) + "\n\n").encode() + data
        try:
            with open(dest, "xb") as file:
                file.write(data)
        except FileExistsError:
            raise _No("already_there") from None
        return {**output, "explained": True, "file": str(dest), "bytes": len(data), "cost_usd": _cost(ctx)}
    except _No as no:
        return {**output, "explained": False, "reason": no.reason, "cost_usd": _cost(ctx)}
    except Fault as fault:   # the credential, read as the sandbox opens: the run is handed back all the same
        ctx.drop_session()
        if fault.kind in REASONS:
            return {**output, "explained": False, "reason": fault.kind, "cost_usd": _cost(ctx)}
        return {**output, **_error(ctx, folder, fault.kind, f"{fault.kind}: {fault.detail}"), "cost_usd": _cost(ctx)}
    except Exception as exc:   # a bug here is not the run's result: the run is handed back all the same
        ctx.drop_session()
        return {**output, **_error(ctx, folder, type(exc).__name__, traceback.format_exc()), "cost_usd": _cost(ctx)}


def _error(ctx: Context, folder: Path, kind: str, detail: str) -> dict:
    """An error in airlock itself while explaining: its kind in the output, and the whole of it, with the credential
    taken out, in the stage's folder on the host for a person to read."""
    kept: Path | None = folder / "explain-error.txt"
    try:
        redact = ctx.services.sandboxes.redactor(ctx.lane.credential)
        kept.write_bytes(redact(detail.encode("utf-8", errors="replace")))
    except Exception:
        try:
            kept.write_text("The error could not be written here without risk of showing the credential.\n")
        except OSError:
            kept = None   # the folder cannot be written: the kind alone is kept
    return {"explained": False, "reason": "error",
            "error_type": kind if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,63}", kind) else "other",
            "error_file": str(kept) if kept is not None else None}


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    # The choice after the readers' loop runs at iteration 0: the round's comparison is the latest one.
    done = sorted(iteration for stage, iteration in ctx.outputs if stage == "compare")
    compared = ctx.outputs[("compare", done[-1])] if done else {}
    if pool.pooled(ctx):
        return "done", _pooled(ctx, compared)
    report = compared.get("report")
    if not isinstance(report, str):
        return "done", _nothing(ctx, [compared])
    path = Path(report)
    return "done", explain(ctx, path, path.parent / f"explanation-{len(ctx.rounds)}.md")


def _nothing(ctx: Context, compared: Iterable[dict]) -> dict:
    """The output when there is no report to explain, and no explainer runs: a reader's model declined, or the report
    has gone."""
    declined = any(each.get("reason") == REFUSED for each in compared)
    return {"model": ctx.lane.agree.explain.model, "cases": 0, "left_out": 0, "explained": False,
            "reason": "reader_refused" if declined else "unreadable", "cost_usd": 0.0}


def _pooled(ctx: Context, compared: dict) -> dict:
    """In a pool, each chunk handed back is explained on its own, one after another, each beside its own report. The
    output is the first chunk's, with every chunk's under `chunks` and the cost of them all."""
    folder = ctx.stage_dir()
    done: dict[str, dict] = {}
    spent = 0.0
    for chunk, state in sorted((compared.get("chunks") or {}).items()):
        report = state.get("report")
        if state.get("signal") != "not_agreed" or not isinstance(report, str):
            continue
        path = Path(report)
        done[chunk] = explain(ctx, path, path.parent / f"explanation-{len(ctx.rounds)}.md", folder / chunk, spent)
        spent += done[chunk].get("cost_usd") or 0.0
    if not done:
        return _nothing(ctx, (compared.get("chunks") or {}).values())
    first = next(iter(done.values()))
    return {**first, "chunks": done, "cost_usd": round(spent, 6)}
