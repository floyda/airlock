"""The `map` stage of an agreement run, before its checkers: holds the marks to the change in the rules, has the older
tests played on the product in sandboxes, and picks those the checkers look at. A test is picked when it ran a marked
function, when the product cannot speak for it (its hidden test did not pass, or it has none, or there is no trace of
it), or when its input is refused and the marks say that the change lets such an input in.

Whatever goes wrong, the signal is `unused` with why, and the checkers look at every older test, as with no map. The
output holds counts, hashes and a path, never a test: what was picked is kept in the run's folder."""
from __future__ import annotations

import json
import traceback
from pathlib import Path

from .. import agreement_files, gitio, maps, marks, pool
from ..context import CalledOff, Context
from ..faults import Fault
from ..graph import StageNode
from . import recheck

STAGE = "map"


def _chunks(ctx: Context, checked: list[str]) -> dict[str, dict]:
    """The chunks whose answers can be carried, each with its latest agreement. The others are read whole, and their
    own checker's stage says why."""
    given = ctx.lane.agree
    try:
        return {chunk: recheck.agreed(given.answers, chunk)
                for chunk, why in recheck.uncarried_each(given, checked).items() if why is None}
    except recheck.Whole as whole:
        raise maps.Unused("error", whole.reason) from None


def _marked(ctx: Context, records: dict[str, dict]) -> tuple[marks.Marks, list[marks.Edit]]:
    """The marks, held to every edit that an older test's answer may hang on."""
    given = ctx.lane.agree
    try:
        found = marks.load(maps.marks_file(given))
    except marks.MarksError as exc:
        raise maps.Unused("bad_marks", str(exc)) from None
    if found is None:
        raise maps.Unused("no_marks")
    try:
        edits = maps.every(maps.edits(given, records))
    except (recheck.Whole, agreement_files.FormatError, gitio.GitError, OSError) as exc:
        raise maps.Unused("error", getattr(exc, "reason", type(exc).__name__)) from None
    if missing := found.missing(edits):
        names = ", ".join(each.name for each in missing[:10])
        raise maps.Unused("edit_missing", f"{len(missing)} of {len(edits)} edits ({names}"
                          + (", ..." if len(missing) > 10 else "") + ")")
    if maps.was_wrong(ctx.ledger, found.hash):
        raise maps.Unused("wrong_before")
    return found, edits


def _packs(cases: dict[str, list[str]], records: dict[str, dict], sizes: dict[str, dict[str, int]],
           most: int) -> list[list[list[str]]]:
    """The picked tests shared out to checkers: each pack at most PACK tests and `most` bytes, whichever chunks they come
    from, and all agreed on one older version of the rules and one answer format."""
    packs: list[list[list[str]]] = []
    for version in dict.fromkeys(maps.version(records[chunk]) for chunk in cases):
        size, pack = 0, None
        for chunk in cases:
            if maps.version(records[chunk]) != version:
                continue
            for ident in cases[chunk]:
                own = sizes[chunk][ident]
                if pack is None or len(pack) >= maps.PACK or size + own > most:
                    size, pack = 0, []
                    packs.append(pack)
                pack.append([chunk, ident])
                size += own
    return packs


def _run(ctx: Context, folder: Path, checked: list[str], output: dict) -> None:
    given = ctx.lane.agree
    if maps.setting(given) is None:
        raise maps.Unused("off")   # turned off since the run began
    records = _chunks(ctx, checked)
    limit = agreement_files.limits(given)
    sizes = {chunk: {ident: path.stat().st_size for ident, path in agreement_files.case_files(given.cases, chunk, limit)}
             for chunk in records}
    output["older"] = sum(map(len, sizes.values()))
    if output["older"] <= maps.MANY:
        raise maps.Unused("few")
    found, edits = _marked(ctx, records)
    output.update(marks=found.hash, edits=len(edits))
    places = found.places(edits)
    name = maps.product(ctx.config, given)
    idents = {chunk: maps.scenario_ids(given.scenarios.holdouts, chunk, records[chunk].get("run"), sorted(sizes[chunk]))
              for chunk in records}
    tests = [idents[chunk][ident] for chunk in idents for ident in sizes[chunk] if ident in idents[chunk]]
    if not tests:
        raise maps.Unused("no_product", "no older test has a hidden test")
    played = maps.play(ctx.config, name, given, tests=tests, places=places, folder=folder, sandboxes=ctx.services.sandboxes,
                       forge=ctx.given.forge if ctx.given is not None else None, ledger=ctx.ledger, event=ctx.event)
    if unknown := [each for each in places if each not in set(played.names)]:
        raise maps.Unused("unknown_place", ", ".join(unknown[:10]))
    picked: dict[str, list[str]] = {}
    left: dict[str, list[str]] = {}
    why = {"ran": 0, "not_passed": 0, "untraced": 0, "refused": 0}
    for chunk in records:
        picked[chunk], left[chunk] = [], []
        for ident in sorted(sizes[chunk]):
            each = played.tests.get(idents[chunk].get(ident))
            reason = ("not_passed" if each is None or each["result"] != "pass" else "untraced" if each["ran"] is None
                      else "ran" if each["ran"] else "refused" if each["refused"] and found.refused_inputs else None)
            (left if reason is None else picked)[chunk].append(ident)
            if reason is not None:
                why[reason] += 1
    packs = _packs(picked, records, sizes, limit.chunk_bytes)
    kept = folder / "map.json"
    kept.write_text(json.dumps({"marks": found.hash, "places": places, "picked": picked, "left": left,
                                "packs": packs}) + "\n", encoding="utf-8")
    output.update(picked=sum(map(len, picked.values())), left=sum(map(len, left.values())), packs=len(packs),
                  places=len(places), lane=name, commit=played.commit, map_file=str(kept), **why)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    output: dict = {"older": None}
    checked = list(node.settings.get("chunks") or [ctx.ticket_path.name])
    folder = ctx.stage_dir()
    try:
        _run(ctx, folder, checked, output)
        return "picked", output
    except maps.Unused as why:
        return "unused", {**output, "reason": why.reason, **({"detail": why.detail} if why.detail else {})}
    except CalledOff:
        raise
    except Exception:   # a bug here must not pass over a test: every one goes to the checkers
        try:
            (folder / "map-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        return "unused", {**output, "reason": "error"}


# What the stages after it ask

def used(ctx: Context) -> dict | None:
    """The map stage's output when the run goes by its map, else None."""
    return ctx.outputs.get((STAGE, 0)) if ctx.signals.get((STAGE, 0)) == "picked" else None


def read(ctx: Context) -> dict:
    """What was picked, from the run's folder."""
    try:
        return json.loads(Path(used(ctx)["map_file"]).read_text(encoding="utf-8"))   # type: ignore[index]
    except (OSError, ValueError, KeyError, TypeError):
        raise Fault("misconfigured", "what the map picked cannot be read from the run's folder; run the lane again") from None


def relies(ctx: Context, chunk: str) -> bool:
    """Whether answers of the chunk may be carried because the map left their tests out."""
    signal, output = pool.rechecked(ctx, chunk)
    return signal == "touched" and bool(output.get("left"))
