"""The checkers of a run that goes by the map: the tests the map picked, shared out to as few checkers as hold them,
whichever chunks they come from, each pack in a `pack-<n>` stage of its own. A pack's tests were all agreed on one
older version of the rules, so its checker is handed what a chunk's checker is, and is told nothing of the map.

Then, with no model, each chunk's own `recheck` stage gathers what is its own: what the checkers listed, and a sample of
what is carried, drawn apart from what the map picked and from what it left out (stages/recheck.py)."""
from __future__ import annotations

import json
import secrets
import traceback
from pathlib import Path

from .. import agreement_files, pool
from ..context import CalledOff, Context
from ..faults import Fault
from ..graph import StageNode
from . import play_map, read, recheck


def stage(number: int) -> str:
    return f"pack-{number}"


def _hand_over(ctx: Context, folder: Path, pack: list[list[str]]) -> tuple[dict[str, list[str]], bytes, int, int | None]:
    """Put what the checker is handed in the stage's folder. Two chunks may have a case of the same id, so each file's
    name starts with its place in the pack. Returns the names, each with its chunk and id, and the rest as
    recheck._given does."""
    given, limit = ctx.lane.agree, agreement_files.limits(ctx.lane.agree)
    records = {chunk: recheck.agreed(given.answers, chunk) for chunk in dict.fromkeys(chunk for chunk, _ in pack)}
    paths: dict[tuple[str, str], Path] = {}
    schema = None
    for chunk, record in records.items():
        schema, listed = recheck._still(given, record, chunk)
        paths.update({(chunk, ident): path for ident, path in listed})
    made, fitted = recheck._shown(ctx, folder, next(iter(records.values())), schema)
    named = {f"{place:03d}-{ident}": [chunk, ident] for place, (chunk, ident) in enumerate(pack, start=1)}
    try:
        files = [(name, paths[(chunk, ident)]) for name, (chunk, ident) in named.items()]
    except KeyError:
        raise recheck.Whole("cases_changed") from None
    read._copy_cases(files, folder / "cases", limit)
    return named, made, sum(path.stat().st_size for _, path in files), fitted


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    """One pack's checker. When it gives no list that can be used, every test of its pack is read again."""
    setting, folder = ctx.lane.agree.recheck, ctx.stage_dir()
    pack = play_map.read(ctx)["packs"][node.settings["pack"] - 1]
    output: dict = {"model": setting.model, "cases": len(pack), "touched": None}
    ctx.drop_session()
    ctx.metered = None
    try:
        named, made, handed, fitted = _hand_over(ctx, folder, pack)
        output.update(change_bytes=len(made), change_hash=recheck.change_hash(made),
                      **({"format_fits": fitted} if fitted is not None else {}))
        if not ctx.tally.reserve(setting.usd, ctx.most(), ctx):
            raise recheck.Whole("budget")
        listed, worked = recheck._checked(ctx, node.stage, folder, list(named), handed)
        kept = folder / "listed.json"
        kept.write_text(json.dumps([named[each] for each in listed]) + "\n", encoding="utf-8")
        return "touched", {**output, **worked, "touched": len(listed), "listed_file": str(kept),
                           "cost_usd": recheck._cost(ctx)}
    except recheck.Whole as whole:
        reason = whole.reason
    except Fault as fault:   # the credential, read as the sandbox opens
        reason = fault.kind if fault.kind in recheck.REASONS else "error"
    except CalledOff:
        raise   # a checker beside it ended the run
    except Exception:   # a bug here must not carry a test
        reason = "error"
        try:
            redact = ctx.services.sandboxes.redactor(ctx.lane.credential)
            (folder / "recheck-error.txt").write_bytes(redact(traceback.format_exc().encode()))
        except Exception:
            pass   # the reason alone is kept
    ctx.drop_session()
    return "whole", {**output, "reason": reason, "cost_usd": recheck._cost(ctx)}


def _listed(ctx: Context, found: dict, chunk: str) -> set[str]:
    """The chunk's tests that its checkers listed, and every one of a pack whose checker gave no list."""
    listed: set[str] = set()
    for number, pack in enumerate(found["packs"], start=1):
        own = {ident for of, ident in pack if of == chunk}
        key = (stage(number), 0)
        if not own:
            continue
        if ctx.signals.get(key) != "touched":
            listed |= own
            continue
        try:
            said = json.loads(Path(ctx.outputs[key]["listed_file"]).read_text(encoding="utf-8"))
            listed |= own & {ident for of, ident in said if of == chunk}
        except (OSError, ValueError, KeyError, TypeError):
            listed |= own
    return listed


def _drawn(groups: tuple[list[str], list[str]], share: float, seed: int) -> tuple[list[str], list[str]]:
    """The sample of each group: at least one of each when there are both, and two of the one when there is one."""
    least = 1 if all(groups) else 2
    return tuple(recheck.draw(each, share, seed, least) for each in groups)   # type: ignore[return-value]


def gather(ctx: Context, chunk: str) -> tuple[str, dict]:
    """A chunk's `recheck` stage when the run goes by the map: what its checker's would have given, with no model."""
    given, folder, found = ctx.lane.agree, ctx.stage_dir(), play_map.read(ctx)
    output: dict = {"model": given.recheck.model, "cases": None, "touched": None, "carried": None, "mapped": True,
                    **({"chunk": chunk} if pool.pooled(ctx) else {})}
    try:
        record = recheck.agreed(given.answers, chunk)
        output["from_run"] = record.get("run") if isinstance(record.get("run"), str) else None
        _, cases = recheck._still(given, record, chunk)
        ids = {ident for ident, _ in cases}
        picked, left = set(found["picked"][chunk]), set(found["left"][chunk])
        if ids != picked | left or picked & left:
            raise recheck.Whole("cases_changed")
        # As when one checker reads a chunk: what the last run agreed only on a second look is never carried.
        listed = _listed(ctx, found, chunk)
        split = record.get("relooked") if isinstance(record.get("relooked"), list) else []
        again = ids & set(split) - listed
        seed = secrets.randbits(32)
        passed, out = _drawn((sorted(picked - listed - again), sorted(left - again)), given.recheck.sample, seed)
        wanted = listed | again | set(passed) | set(out)
        for name, each in (("sampled", sorted({*passed, *out})), ("left", sorted(left)), ("touched", sorted(wanted))):
            (folder / f"{name}.json").write_text(json.dumps(each) + "\n", encoding="utf-8")
        hashes = [ctx.outputs.get((stage(n), 0), {}).get("change_hash") for n, pack in enumerate(found["packs"], start=1)
                  if any(of == chunk for of, _ in pack)]
        return "touched", {**output, "cases": len(ids), "touched": len(listed), "carried": len(ids) - len(wanted),
                           "relooked": len(again), "sampled": len(passed) + len(out), "sample_seed": seed,
                           "left": len(left), "sampled_left": len(out), "change_hash": next(filter(None, hashes), None),
                           "sampled_file": str(folder / "sampled.json"), "left_file": str(folder / "left.json"),
                           "touched_file": str(folder / "touched.json"), "cost_usd": 0.0}
    except recheck.Whole as whole:
        return "whole", {**output, "reason": whole.reason, "cost_usd": 0.0}
