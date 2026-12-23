"""Which cases a round's readers are handed. A reader spends most of its money and time on the specification, not on
the cases, so every case an agreement run must read is shared among as few reader sessions as hold them: a pair of
readers (or as many as the lane has) for each session, one session for each iteration of the run's loop, and at most
two sandboxes open at once (airlock-lab design note 2026-12-22-airlock-faster-agreement-design.md).

What is still to be read is worked out, in every iteration, from what the run has recorded so far, so every reader of
an iteration is handed the same cases, and a stage run again after a fault is handed what it was handed before. A
chunk is compared once all of its cases have been read, in one session or over several."""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from . import agreement_files, pool
from .context import Context
from .faults import Fault

MAX_CASES = 300   # cases one reader is handed at most. The most a real reader was given in one session is 316.


def many(sizes: Iterable[int], limit: int) -> int:
    """How many sessions hold cases of these sizes, filled in order as `share` fills them."""
    open_: list[list[int]] = []   # each session's cases and bytes so far
    for size in sizes:
        for each in open_:
            if each[0] < MAX_CASES and each[1] + size <= limit:
                each[0] += 1
                each[1] += size
                break
        else:
            open_.append([1, size])
    return len(open_)


def _wanted(ctx: Context, chunk: str, ids: set[str], iteration: int) -> tuple[set[str], int]:
    """The chunk's cases its latest look must read, before that iteration, and the last iteration of the look before.
    The first look is at the cases its checker listed, or every case; after a sample that differed, at every case not
    yet agreed in this run; after a round that split, at the split cases, by fresh readers; and after a round that did
    not agree, or one that agreed, at none."""
    before, signal, earlier = pool.settled(ctx, chunk, iteration)
    if signal in ("agreed", "not_agreed"):
        return set(), before
    try:
        if signal == "sample_differs":
            # The sample showed the checker missed a case: every case not yet read is read now, in the same run.
            return ids - set(json.loads(Path(earlier["held_answers"]).read_text(encoding="utf-8"))), before
        if signal == "split":
            split = json.loads(Path(earlier["split_file"]).read_text(encoding="utf-8"))
            assert isinstance(split, list) and all(isinstance(each, str) for each in split)
            return ids & set(split), before
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise Fault("misconfigured", "what an earlier round of this run kept cannot be read from its folder; run "
                                     "the chunk again") from None
    listed = touched(ctx, chunk)
    return ids if listed is None else ids & listed, before


def touched(ctx: Context, chunk: str) -> set[str] | None:
    """The cases the chunk's checker listed, when it ran and gave a list; None when every case is read."""
    signal, output = pool.rechecked(ctx, chunk)
    if signal != "touched":
        return None
    try:
        said = json.loads(Path(output["touched_file"]).read_text())
    except (OSError, ValueError, KeyError, TypeError):
        raise Fault("misconfigured", "the checker's list cannot be read from the run's folder; run the chunk again "
                                     "with --whole") from None
    if not isinstance(said, list) or not all(isinstance(each, str) for each in said):
        raise Fault("misconfigured", "the checker's list in the run's folder is not a list of case ids")
    return set(said)


def read_in(ctx: Context, chunk: str, iteration: int) -> set[str]:
    """The chunk's cases that iteration's readers were handed."""
    output = ctx.outputs.get(("read-1", iteration))
    if output is None:
        return set()
    try:
        return set(pool.of_chunk(ctx, chunk, list(json.loads((ctx.folder / output["taken_file"]).read_text()))))
    except (OSError, ValueError, KeyError, TypeError):
        raise Fault("misconfigured", "what the readers wrote cannot be found in the run's folder") from None


def look(ctx: Context, chunk: str, ids: Iterable[str], iteration: int) -> tuple[set[str], list[int]]:
    """How the chunk's latest look stands before that iteration: the cases still to be read, and the iterations that
    have read the others."""
    wanted, before = _wanted(ctx, chunk, set(ids), iteration)
    sessions = []
    for number in range(before + 1, iteration):
        if read := read_in(ctx, chunk, number):
            wanted -= read
            sessions.append(number)
    return wanted, sessions


def cases_left(ctx: Context) -> int | None:
    """How many of the run's cases are still to be read or compared, those with the readers now among them; None when
    it cannot be told."""
    try:
        given = ctx.lane.agree
        return sum(len(look(ctx, chunk, [ident for ident, _ in agreement_files.case_files(
            given.cases, chunk, agreement_files.limits(given))], ctx.iteration)[0]) for chunk in pool.chunks(ctx))
    except (Fault, agreement_files.CasesError, OSError):
        return None


def share(ctx: Context, listed: dict[str, list[tuple[str, Path]]]) -> dict[str, set[str]]:
    """The cases this iteration's readers are handed, by chunk: of all still to be read, in order, each that fits."""
    limit = agreement_files.limits(ctx.lane.agree).chunk_bytes
    count = size = 0
    given: dict[str, set[str]] = {}
    for chunk, cases in listed.items():
        left, _ = look(ctx, chunk, [ident for ident, _ in cases], ctx.iteration)
        given[chunk] = set()
        for ident, path in cases:
            if ident not in left:
                continue
            try:
                own = path.stat().st_size
            except OSError:
                raise Fault("misconfigured", "a case cannot be read") from None
            if count < MAX_CASES and (size + own <= limit or not count):
                given[chunk].add(ident)
                count, size = count + 1, size + own
    return given
