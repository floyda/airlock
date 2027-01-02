"""An agreement lane's last stage: the readers' answers compared on the host, and written there. Agreed answers go to
answers/<chunk>/<run id>/agreed.json, and answers/<chunk>/latest names the run; a disagreement writes only its
report, disagreements-<round>.json. Nothing is written over. The output holds counts and paths, never a case."""
from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

from .. import agreement_files, compare, maps, pool, sessions
from ..context import Context
from ..faults import REFUSED, Fault
from ..graph import StageNode
from . import play_map


def _readers(ctx: Context, iteration: int) -> list[dict]:
    """Each reader's output for that iteration, in order."""
    count = len(ctx.lane.agree.readers)
    try:
        return [ctx.outputs[(f"read-{number}", iteration)] for number in range(1, count + 1)]
    except KeyError:
        raise Fault("misconfigured", "a reader of this round has no record; run the chunk again") from None


def _same(readers: list[dict], key: str) -> bool:
    return len({each.get(key) for each in readers}) == 1


def _answers(ctx: Context, readers: list[dict]) -> tuple[list[str], dict[str, list[compare.Answer]]]:
    """Each case's answers, one for each reader, parsed and held to the format the readers were given."""
    first = ctx.folder / readers[0]["answers_dir"]
    try:
        ids = sorted(json.loads((ctx.folder / readers[0]["taken_file"]).read_text()))
        schema = json.loads((first.parent / "answer.schema.json").read_text())
        taken = [json.loads((ctx.folder / each["taken_file"]).read_text()) for each in readers]
    except (OSError, ValueError, KeyError):
        raise Fault("misconfigured", "what the readers wrote cannot be found in the run's folder") from None
    found: dict[str, list[compare.Answer]] = {ident: [] for ident in ids}
    with compare.FormatChecker(schema) as checker:
        for each, said in zip(readers, taken):
            folder = ctx.folder / each["answers_dir"]
            for ident in ids:
                status = said.get(ident)
                if status == "too_large":
                    answer: compare.Answer = compare.Refused("too_large")
                elif status == "taken":
                    try:
                        answer = compare.parse((folder / f"{ident}.json").read_bytes())
                    except OSError:
                        answer = compare.Refused("missing")
                else:
                    answer = compare.Refused("missing")
                found[ident].append(checker.check(answer))
    return ids, found


def _carried(ctx: Context, chunk: str, chunk_hash: str, read_again: set[str]) -> dict | None:
    """When the chunk's checker gave a list, the answers it carries: every case of the chunk it did not list, with its
    answer as agreed before, and the record of the check that carried them. None when every case was read."""
    signal, checked = pool.rechecked(ctx, chunk)
    if signal != "touched" or "sample_differs" in pool.history(ctx, chunk, ctx.iteration):
        return None   # every case was read, or the sample differed and the rest was read too
    before = ctx.lane.agree.answers / chunk / str(checked.get("from_run")) / "agreed.json"
    try:
        old = json.loads(before.read_text(encoding="utf-8"), parse_float=Decimal)
        answers = old["answers"]
        assert isinstance(answers, dict) and old.get("chunk_hash") == chunk_hash
    except (OSError, ValueError, KeyError, AssertionError):
        raise Fault("misconfigured", "the answers the checker carried cannot be read again, or their cases have "
                                     "changed; run the chunk again with --whole") from None
    kept = {ident: value for ident, value in answers.items() if ident not in read_again}
    by_map = {}
    if play_map.relies(ctx, chunk):   # which of them no checker saw, and the marks they hang on
        out = set(json.loads(Path(checked["left_file"]).read_text()))
        by_map = {"map": {"marks": play_map.used(ctx).get("marks"), "ids": sorted(out & set(kept))}}
    return {"answers": kept, **by_map, "cases": len(kept), "from_run": old.get("run"), "spec_hash_before": old.get("spec_hash"),
            "change_hash": checked.get("change_hash"), "checked_by": checked.get("model"),
            "check_file": checked.get("touched_file"), "carried_ids": sorted(kept)}


def _write(path: Path, value: object) -> None:
    """A new file, never one that is there: a run's answers are not written over."""
    try:
        with open(path, "x", encoding="utf-8") as file:
            file.write(compare.dumps(value) + "\n")
    except FileExistsError:
        raise Fault("misconfigured", f"{path} is already there; answers are never written over") from None


def _sampled(ctx: Context, chunk: str, agreed: dict, chunk_hash: str) -> dict | None:
    """When the checker's carried cases were sampled: how many, and the ids whose agreed answer now differs from the
    carried one (equal as JSON values, as compare judges). None when nothing was sampled."""
    signal, checked = pool.rechecked(ctx, chunk)
    if signal != "touched":
        return None
    try:
        drawn = json.loads(Path(checked["sampled_file"]).read_text())
    except (OSError, ValueError, KeyError, TypeError):
        return None   # a check from before samples were drawn
    if not drawn:
        return {"sampled": 0, "differed": [], "seed": checked.get("sample_seed")}
    carried = _carried(ctx, chunk, chunk_hash, set())
    old = carried["answers"] if carried is not None else {}
    differed = sorted(ident for ident in drawn if ident in agreed and ident in old
                      and compare._canon(agreed[ident]) != compare._canon(old[ident]))
    return {"sampled": len(drawn), "differed": differed, "seed": checked.get("sample_seed")}


HELD = "held_answers"   # an output's path to the answers this run agreed in its earlier iterations
SPLIT = "split_file"     # an output's path to the cases a round split on, read again on a second look
COUNTS = ("sampled", "sampled_left", "differed", "read_whole", "relooked", "split_again")


def _held(earlier: dict) -> dict:
    """The answers agreed in this run's earlier iterations, kept in its folder."""
    path = earlier.get(HELD)
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), parse_float=Decimal, parse_int=Decimal)
    except (OSError, ValueError):
        raise Fault("misconfigured", "the answers agreed earlier in this run cannot be read from its folder") from None


def _keep(ctx: Context, answers: dict, chunk: str) -> str:
    """Keep what this iteration agreed in the run's folder, for the next iteration to add to."""
    path = ctx.folder / f"held-answers-{ctx.iteration}{_own(ctx, chunk)}.json"
    path.write_text(compare.dumps({ident: answers[ident] for ident in sorted(answers)}) + "\n")
    return str(path)


def _own(ctx: Context, chunk: str) -> str:
    """What sets one chunk's files in the run's folder apart from another's, in a pool."""
    return f"-{chunk}" if pool.pooled(ctx) else ""


# The overall signal of a pool's comparison: a chunk read again, or read further, in the next iteration first, then a
# chunk handed back.
ORDER = ("split", "sample_differs", "more", "not_agreed", "agreed")
SUMMED = ("cases", "disagreed", "undecided", "carried", *COUNTS)


def _left(ctx: Context, chunk: str) -> tuple[set[str], list[int]]:
    """The chunk's cases no reader has been handed yet in its latest look, and the iterations that read the others."""
    given = ctx.lane.agree
    try:
        ids = [ident for ident, _ in agreement_files.case_files(given.cases, chunk, agreement_files.limits(given))]
    except agreement_files.CasesError:
        raise Fault("misconfigured", "the chunk's cases changed while the readers read them; run the chunk "
                                     "again") from None
    return sessions.look(ctx, chunk, ids, ctx.iteration + 1)


def _checked(readers: list[dict]) -> None:
    """Hold what every reader was handed to the same specification, format and cases, over every session compared."""
    for each in readers:
        if each.get("cases") and not each.get("taken") and not each.get(REFUSED):
            # A second guard: a reader that answered nothing has not read the spec, so it is never compared, and the
            # run stops before any disagreement or explainer (the reader's stage raises this first).
            raise Fault("reader_failed", f"reader {each.get('reader')} wrote no answer for any of its cases; it is "
                                         "never compared")
    if not _same(readers, "spec_hash"):
        raise Fault("misconfigured", "the specification changed while the readers read it; run the chunk again")
    if not _same(readers, "format_hash"):
        raise Fault("misconfigured", "the answer format changed while the readers read it; run the chunk again")
    if not _same(readers, "chunk_hash"):
        raise Fault("misconfigured", "the chunk's cases changed while the readers read them; run the chunk again")


def _refused(ctx: Context, chunk: str, read: list[int]) -> dict | None:
    """The chunk handed back with nothing compared, when a reader whose model declined left one of its cases with no
    answer: a fresh reader would most likely be refused too, and a gap of that kind is not one in the specification.
    None when no reader did. One that had answered all of the chunk's cases before it was refused has read them."""
    by, left = {}, set()
    for number in read:
        for each in _readers(ctx, number):
            if not each.get(REFUSED):
                continue
            try:
                taken = json.loads((ctx.folder / each["taken_file"]).read_text())
            except (OSError, ValueError, KeyError):
                raise Fault("misconfigured", "what the readers wrote cannot be found in the run's folder") from None
            if missing := set(pool.of_chunk(ctx, chunk, [ident for ident, said in taken.items() if said == "missing"])):
                by[each["reader"]] = each["model"]
                left |= missing
    if not by:
        return None
    _, _, earlier = pool.settled(ctx, chunk, ctx.iteration)
    return {"signal": "not_agreed", "reason": REFUSED, "refused_by": [{"reader": n, "model": by[n]} for n in sorted(by)],
            "round": len(ctx.rounds), "cases": len({ident for n in read for ident in sessions.read_in(ctx, chunk, n)}),
            "disagreed": 0, "undecided": len(left), "report": None, "answers": None,
            **{key: earlier[key] for key in COUNTS if key in earlier}}


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    if not pool.pooled(ctx):
        _, before, earlier = pool.settled(ctx, ctx.ticket_path.name, ctx.iteration)
        if before == "not_agreed":
            return "not_agreed", dict(earlier)   # handed back: nothing more read
    readers = _readers(ctx, ctx.iteration)
    _checked(readers)
    # A chunk is compared once every case of its look has been read, over as many sessions as that took.
    done: dict[str, dict] = {}
    left: dict[str, tuple[set[str], list[int]]] = {}
    for chunk in pool.chunks(ctx):
        _, before, earlier = pool.settled(ctx, chunk, ctx.iteration)
        if pool.pooled(ctx) and before in ("agreed", "not_agreed"):
            done[chunk] = {"signal": before, **earlier}   # settled in an earlier iteration: nothing more read
            continue
        waits, read = _left(ctx, chunk)
        if (back := _refused(ctx, chunk, read)) is not None:
            done[chunk] = back   # and none of its cases still to be read is
        else:
            left[chunk] = waits, read
    needed = sorted({ctx.iteration, *(number for waits, read in left.values() if not waits for number in read)})
    handed = {number: _readers(ctx, number) for number in needed}
    _checked([each for readers in handed.values() for each in readers])
    try:
        given = {ident: answers for readers in handed.values() for ident, answers in _answers(ctx, readers)[1].items()}
    except (RuntimeError, EOFError, OSError) as exc:
        # The checker is airlock's own child, not the readers': a fault for a person, never a crash with no result.
        raise Fault("misconfigured", f"the format checker could not run on the host ({type(exc).__name__}); run the "
                                     "chunk again") from None
    states: dict[str, dict] = {}
    unsure = _map_stands(ctx, left, given)
    for chunk in pool.chunks(ctx):
        if chunk in done:
            states[chunk] = done[chunk]
            continue
        waits, read = left[chunk]
        if waits:
            states[chunk] = {"signal": "more", "round": len(ctx.rounds), "waiting": len(waits), "disagreed": 0,
                             "cases": sum(len(sessions.read_in(ctx, chunk, number)) for number in read),
                             "undecided": 0, "report": None, "answers": None}
            continue
        own = sorted({ident for number in read for ident in sessions.read_in(ctx, chunk, number)})
        mine = {ident: given[pool.case_id(ctx, chunk, ident)] for ident in own}
        try:
            hashed = readers[0]["chunk_hashes"][chunk] if pool.pooled(ctx) else readers[0]["chunk_hash"]
        except (KeyError, TypeError):
            raise Fault("misconfigured", "a reader of this round has no record of a chunk's cases; run the pool "
                                         "again") from None
        if unsure and play_map.relies(ctx, chunk):
            # What the map left out of this chunk is carried only once the whole sample of what it left out has been
            # compared: it is compared again, from what its readers wrote, in the iteration that finishes the sample.
            states[chunk] = {"signal": "more", "round": len(ctx.rounds), "waiting": 0, "disagreed": 0,
                             "cases": len(own), "undecided": 0, "report": None, "answers": None}
            continue
        signal, output = _chunk(ctx, chunk, readers, own, mine, hashed)
        states[chunk] = {"signal": signal, **output}
    if not pool.pooled(ctx):
        output = states[ctx.ticket_path.name]
        return output.pop("signal"), output
    signal = min((state["signal"] for state in states.values()), key=ORDER.index)
    # A count is summed; read_whole, a yes or no, becomes the number of chunks read whole.
    summed = {key: sum(int(state[key]) for state in states.values() if isinstance(state.get(key), int))
              for key in SUMMED if any(key in state for state in states.values())}
    reports = [state["report"] for state in states.values() if state.get("signal") == "not_agreed"
               and isinstance(state.get("report"), str)]
    return signal, {"round": len(ctx.rounds), **summed, "report": reports[0] if reports else None, "answers": None,
                    "chunks": states}


def _map_stands(ctx: Context, left: dict[str, tuple[set[str], list[int]]],
                given: dict[str, list[compare.Answer]]) -> bool:
    """Hold the map to the sample of the tests it left out, over every chunk. One whose answer changed shows the map
    wrong: the run ends with nothing it left out carried, and the marks are not used again. Returns whether some of the
    sample is still to be compared, which no chunk that relies on the map may be agreed before."""
    if play_map.used(ctx) is None:
        return False
    unsure, sampled, wrong = False, 0, 0
    for chunk, (waits, read) in left.items():
        if not play_map.relies(ctx, chunk) or not (drawn := _left_out(ctx, chunk)):
            continue
        if waits:
            unsure = True
            continue
        _, before, earlier = pool.settled(ctx, chunk, ctx.iteration)
        mine = {ident: given[pool.case_id(ctx, chunk, ident)] for number in read
                for ident in sessions.read_in(ctx, chunk, number)}
        result = compare.compare(mine)
        held = _held(earlier) if before in ("sample_differs", "split") else {}
        agreed = {**held, **result.part}
        sampled += len(drawn & set(agreed))
        wrong += len(drawn & set(_differed(ctx, chunk, sorted(drawn), agreed)))
        # Split on one of them, and to be looked at again by fresh readers: not known yet.
        again = before != "split" and _looks_again(ctx, earlier, result)
        unsure = unsure or (again and bool(drawn - set(agreed)))
    if wrong:
        output = play_map.used(ctx)
        ctx.event(maps.WRONG, {"marks": output.get("marks"), "lane": output.get("lane"), "sampled": sampled,
                               "differed": wrong})
        raise Fault("map_wrong", f"{wrong} of the {sampled} sampled tests that the map left out now have another answer: "
                                 "the marks miss something. Nothing the map left out was carried, and these marks are "
                                 "not used again")
    return unsure


def _left_out(ctx: Context, chunk: str) -> set[str]:
    """The chunk's sampled cases that the map had left out."""
    _, checked = pool.rechecked(ctx, chunk)
    try:
        return (set(json.loads(Path(checked["sampled_file"]).read_text()))
                & set(json.loads(Path(checked["left_file"]).read_text())))
    except (OSError, ValueError, KeyError, TypeError):
        raise Fault("misconfigured", "the sample of what the map left out cannot be read from the run's folder; run the "
                                     "lane again") from None


def _differed(ctx: Context, chunk: str, drawn: list[str], agreed: dict) -> list[str]:
    """Those of the cases whose agreed answer is not the one the chunk was agreed on before."""
    _, checked = pool.rechecked(ctx, chunk)
    before = ctx.lane.agree.answers / chunk / str(checked.get("from_run")) / "agreed.json"
    try:
        old = json.loads(before.read_text(encoding="utf-8"), parse_float=Decimal)["answers"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Fault("misconfigured", "the answers agreed before cannot be read again; run the lane again") from None
    return [ident for ident in drawn if ident in agreed and ident in old
            and compare._canon(agreed[ident]) != compare._canon(old[ident])]


def _looks_again(ctx: Context, earlier: dict, result: compare.Result) -> bool:
    """Whether a round that split on these cases has them read once more by fresh readers, before it is handed back."""
    relook = ctx.lane.agree.relook
    return relook is not None and "relooked" not in earlier and 0 < len(result.disagreed) <= relook.max


def _chunk(ctx: Context, chunk: str, readers: list[dict], ids: list[str],
           given: dict[str, list[compare.Answer]], chunk_hash: str) -> tuple[str, dict]:
    """Compare one chunk's answers, and write its agreed answers or its report."""
    _, before, earlier = pool.settled(ctx, chunk, ctx.iteration)
    result = compare.compare(given)
    round_ = len(ctx.rounds)
    models = [each["model"] for each in readers]
    record = {"chunk": chunk, "run": ctx.run_id, "round": round_, "spec_hash": readers[0]["spec_hash"],
              "spec_commit": readers[0].get("spec_commit"), "chunk_hash": chunk_hash,
              "format_hash": readers[0].get("format_hash"), "models": models}
    folder = ctx.lane.agree.answers / chunk / ctx.run_id
    if (folder / "agreed.json").exists():
        raise Fault("misconfigured", f"{folder / 'agreed.json'} is already there; answers are never written over")
    folder.mkdir(parents=True, exist_ok=True)
    # Earlier iterations of this run: a sample that differed, or a round that split, and what they agreed.
    held = _held(earlier) if before in ("sample_differs", "split") else {}
    agreed = {**held, **result.part}
    output = {"round": round_, "cases": len(set(ids) | set(held)), "disagreed": len(result.disagreed),
              "undecided": result.undecided, "report": None, "answers": None,
              **{key: earlier[key] for key in COUNTS if key in earlier}}
    if before == "split":
        # The second look: fresh readers read only the cases the round split on. Counts only reach the ledger.
        output.update(relooked=earlier.get("split"), split_again=len(result.disagreed))
    if result.disagreed:
        for each in result.disagreed:
            for said in each["readers"]:
                said["model"] = models[said["reader"] - 1]
            each["readers"] = [{"reader": said.pop("reader"), "model": said.pop("model"), **said}
                               for said in each["readers"]]
        second = before == "split"
        report = folder / f"disagreements-{round_}{'-second-look' if second else ''}.json"
        _write(report, {**record, "cases": len(ids), "undecided": result.undecided, "disagreed": result.disagreed})
        if _looks_again(ctx, output, result):
            # Split on a few cases: before handing back, two fresh readers read only those, in the next iteration.
            split = ctx.folder / f"split-{ctx.iteration}{_own(ctx, chunk)}.json"
            split.write_text(json.dumps(sorted(each["case"] for each in result.disagreed)) + "\n")
            return "split", {**output, "split": len(result.disagreed), "report": str(report),
                             HELD: _keep(ctx, agreed, chunk), SPLIT: str(split)}
        return "not_agreed", {**output, "report": str(report)}
    if "sampled" not in output and (sample := _sampled(ctx, chunk, agreed, chunk_hash)):
        output.update(sampled=sample["sampled"], differed=len(sample["differed"]))
        if play_map.relies(ctx, chunk):
            output["sampled_left"] = pool.rechecked(ctx, chunk)[1].get("sampled_left")
        record["sample"] = {"sampled": sample["sampled"], "differed": len(sample["differed"]), "seed": sample["seed"]}
        if sample["differed"]:
            # The checker missed a case the change altered: nothing it carried is trusted. What was agreed now is kept
            # in the run's folder, and every case not yet read is read in the next iteration. Only counts are logged.
            (ctx.folder / f"sample-differs{_own(ctx, chunk)}.txt").write_text(
                "".join(f"{each}\n" for each in sample["differed"]))
            return "sample_differs", {**output, HELD: _keep(ctx, agreed, chunk)}
    elif output.get("differed"):
        record["sample"] = {"sampled": output.get("sampled"), "differed": output.get("differed"), "read_whole": True}
        output["read_whole"] = True
    elif "sampled" in output:
        record["sample"] = {"sampled": output.get("sampled"), "differed": output.get("differed"),
                            "seed": pool.rechecked(ctx, chunk)[1].get("sample_seed")}
    if "relooked" in output:
        record["relooked"] = sorted(json.loads(Path(earlier[SPLIT]).read_text()))   # agreed on a second look
    answers, carried = agreed, _carried(ctx, chunk, chunk_hash, set(agreed))
    if carried is not None:
        answers = {**carried.pop("answers"), **answers}
        record["carried"] = carried
        output.update(carried=carried["cases"], change_hash=carried["change_hash"])
    answers = {ident: answers[ident] for ident in sorted(answers)}
    output["cases"] = len(set(ids) | set(held))
    _write(folder / "agreed.json", {**record, "answers": answers})
    latest = folder.parent / "latest"
    staged = folder.parent / f".latest-{ctx.run_id}"
    staged.write_text(ctx.run_id + "\n")
    os.replace(staged, latest)
    return "agreed", {**output, "answers": str(folder / "agreed.json")}
