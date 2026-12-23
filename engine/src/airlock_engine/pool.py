"""A pool: one agreement run over several chunks, so that each reader reads the specification once for all of them
(airlock-lab design note 2026-12-18-airlock-pooled-reading-design.md). A run of one chunk is a pool of one: the
helpers here give each stage the chunks it works on, and where each chunk's own record is, the same way for both.

In a pool each chunk is checked by its own `recheck-<n>` stage; the readers are handed every chunk's cases at
cases/<chunk>/<case id> and answer at answers/<chunk>/<case id>.json, so a case is named <chunk>/<case id>; and
`compare` keeps each chunk's state under its output's `chunks`. A run of one chunk keeps the names it always had."""
from __future__ import annotations

from .context import Context

TICKET = "pool"   # a pool's runs are named pool-N
SEP = "/"


def chunks(ctx: Context) -> list[str]:
    """The chunks the run agrees, in name order."""
    return list(ctx.chunks) if ctx.chunks else [ctx.ticket_path.name]


def pooled(ctx: Context) -> bool:
    return bool(ctx.chunks)


def recheck_stage(ctx: Context, chunk: str) -> str:
    """The name of the stage that checks the chunk."""
    return f"recheck-{chunks(ctx).index(chunk) + 1}" if pooled(ctx) else "recheck"


def rechecked(ctx: Context, chunk: str) -> tuple[str | None, dict]:
    """The chunk's check: its signal and output, or None and {} when it was not checked."""
    key = (recheck_stage(ctx, chunk), 0)
    return ctx.signals.get(key), ctx.outputs.get(key, {})


def case_id(ctx: Context, chunk: str, ident: str) -> str:
    """A case as the readers and compare name it: <chunk>/<case id> in a pool, the case id alone otherwise."""
    return f"{chunk}{SEP}{ident}" if pooled(ctx) else ident


def of_chunk(ctx: Context, chunk: str, ids: list[str]) -> list[str]:
    """The chunk's own case ids, among names given as case_id gives them."""
    if not pooled(ctx):
        return list(ids)
    head = f"{chunk}{SEP}"
    return [ident[len(head):] for ident in ids if ident.startswith(head)]


def compared(ctx: Context, chunk: str, iteration: int) -> tuple[str | None, dict]:
    """The chunk's comparison in that iteration: its signal and output, or None and {} when there was none."""
    signal, output = ctx.signals.get(("compare", iteration)), ctx.outputs.get(("compare", iteration), {})
    if not pooled(ctx) or signal is None:
        return signal, output
    state = (output.get("chunks") or {}).get(chunk) or {}
    return state.get("signal"), state


def settled(ctx: Context, chunk: str, before: int) -> tuple[int, str | None, dict]:
    """The chunk's latest comparison before that iteration, and which iteration made it; 0, None and {} when there was
    none. An iteration that left cases of the chunk to be read (`more`) compared nothing of it."""
    for iteration in sorted((i for stage, i in ctx.signals if stage == "compare" and i < before), reverse=True):
        signal, output = compared(ctx, chunk, iteration)
        if signal not in (None, "more"):
            return iteration, signal, output
    return min((i for stage, i in ctx.outputs if stage == "read-1"), default=before) - 1, None, {}


def history(ctx: Context, chunk: str, before: int) -> list[str]:
    """The chunk's comparison signals in this run's iterations before that one, in order."""
    found = []
    for iteration in sorted(i for stage, i in ctx.signals if stage == "compare" and i < before):
        signal, _ = compared(ctx, chunk, iteration)
        if signal is not None:
            found.append(signal)
    return found
