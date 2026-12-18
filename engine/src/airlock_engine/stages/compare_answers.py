"""An agreement lane's last stage: the readers' answers compared on the host, and written there. Agreed answers go to
answers/<chunk>/<run id>/agreed.json, and answers/<chunk>/latest names the run; a disagreement writes only its
report, disagreements-<round>.json. Nothing is written over. The output holds counts and paths, never a case."""
from __future__ import annotations

import dataclasses
import json
import os
from decimal import Decimal
from pathlib import Path

from .. import compare
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def _readers(ctx: Context) -> list[dict]:
    """Each reader's output for this iteration, in order."""
    count = len(ctx.lane.agree.readers)
    try:
        return [ctx.outputs[(f"read-{number}", ctx.iteration)] for number in range(1, count + 1)]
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


def _carried(ctx: Context, reader: dict, read_again: set[str]) -> dict | None:
    """When the run's checker gave a list, the answers it carries: every case of the chunk it did not list, with its
    answer as agreed before, and the record of the check that carried them. None when every case was read."""
    if ctx.signals.get(("recheck", 0)) != "touched" or ctx.signals.get(("compare", ctx.iteration - 1)) is not None:
        return None   # every case was read, or the sample differed and the rest was read too
    checked = ctx.outputs[("recheck", 0)]
    before = ctx.lane.agree.answers / ctx.ticket_path.name / str(checked.get("from_run")) / "agreed.json"
    try:
        old = json.loads(before.read_text(encoding="utf-8"), parse_float=Decimal)
        answers = old["answers"]
        assert isinstance(answers, dict) and old.get("chunk_hash") == reader["chunk_hash"]
    except (OSError, ValueError, KeyError, AssertionError):
        raise Fault("misconfigured", "the answers the checker carried cannot be read again, or their cases have "
                                     "changed; run the chunk again with --whole") from None
    kept = {ident: value for ident, value in answers.items() if ident not in read_again}
    return {"answers": kept, "cases": len(kept), "from_run": old.get("run"), "spec_hash_before": old.get("spec_hash"),
            "change_hash": checked.get("change_hash"), "checked_by": checked.get("model"),
            "check_file": checked.get("touched_file"), "carried_ids": sorted(kept)}


def _write(path: Path, value: object) -> None:
    """A new file, never one that is there: a run's answers are not written over."""
    try:
        with open(path, "x", encoding="utf-8") as file:
            file.write(compare.dumps(value) + "\n")
    except FileExistsError:
        raise Fault("misconfigured", f"{path} is already there; answers are never written over") from None


def _sampled(ctx: Context, agreed: dict, reader: dict) -> dict | None:
    """When the checker's carried cases were sampled: how many, and the ids whose agreed answer now differs from the
    carried one (equal as JSON values, as compare judges). None when nothing was sampled."""
    if ctx.signals.get(("recheck", 0)) != "touched":
        return None
    checked = ctx.outputs[("recheck", 0)]
    try:
        drawn = json.loads(Path(checked["sampled_file"]).read_text())
    except (OSError, ValueError, KeyError, TypeError):
        return None   # a check from before samples were drawn
    if not drawn:
        return {"sampled": 0, "differed": [], "seed": checked.get("sample_seed")}
    carried = _carried(ctx, reader, set())
    old = carried["answers"] if carried is not None else {}
    differed = sorted(ident for ident in drawn if ident in agreed and ident in old
                      and compare._canon(agreed[ident]) != compare._canon(old[ident]))
    return {"sampled": len(drawn), "differed": differed, "seed": checked.get("sample_seed")}


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    before = ctx.signals.get(("compare", ctx.iteration - 1))
    if before == "not_agreed":
        return "not_agreed", dict(ctx.outputs[("compare", ctx.iteration - 1)])   # handed back: nothing more read
    readers = _readers(ctx)
    if not _same(readers, "spec_hash"):
        raise Fault("misconfigured", "the specification changed while the readers read it; run the chunk again")
    if not _same(readers, "format_hash"):
        raise Fault("misconfigured", "the answer format changed while the readers read it; run the chunk again")
    if not _same(readers, "chunk_hash"):
        raise Fault("misconfigured", "the chunk's cases changed while the readers read them; run the chunk again")
    try:
        ids, given = _answers(ctx, readers)
    except (RuntimeError, EOFError, OSError) as exc:
        # The checker is airlock's own child, not the readers': a fault for a person, never a crash with no result.
        raise Fault("misconfigured", f"the format checker could not run on the host ({type(exc).__name__}); run the "
                                     "chunk again") from None
    result = compare.compare(given)
    chunk, round_ = ctx.ticket_path.name, len(ctx.rounds)
    models = [each["model"] for each in readers]
    record = {"chunk": chunk, "run": ctx.run_id, "round": round_, "spec_hash": readers[0]["spec_hash"],
              "spec_commit": readers[0].get("spec_commit"), "chunk_hash": readers[0]["chunk_hash"],
              "format_hash": readers[0].get("format_hash"), "models": models}
    folder = ctx.lane.agree.answers / chunk / ctx.run_id
    if (folder / "agreed.json").exists():
        raise Fault("misconfigured", f"{folder / 'agreed.json'} is already there; answers are never written over")
    folder.mkdir(parents=True, exist_ok=True)
    output = {"round": round_, "cases": len(ids), "disagreed": len(result.disagreed), "undecided": result.undecided,
              "report": None, "answers": None}
    if result.agreed is not None and before is None and (sample := _sampled(ctx, result.agreed, readers[0])):
        output.update(sampled=sample["sampled"], differed=len(sample["differed"]))
        record["sample"] = {"sampled": sample["sampled"], "differed": len(sample["differed"]), "seed": sample["seed"]}
        if sample["differed"]:
            # The checker missed a case the change altered: nothing it carried is trusted. What was agreed now is kept
            # in the run's folder, and every case not yet read is read in the next iteration. Only counts are logged.
            (ctx.folder / "sample-differs.txt").write_text("".join(f"{each}\n" for each in sample["differed"]))
            first = ctx.folder / f"first-answers-{ctx.iteration}.json"
            first.write_text(compare.dumps(result.agreed) + "\n")
            return "sample_differs", {**output, "first_answers": str(first)}
    if result.agreed is not None and before == "sample_differs":
        earlier = ctx.outputs[("compare", ctx.iteration - 1)]
        first = json.loads(Path(earlier["first_answers"]).read_text(encoding="utf-8"), parse_float=Decimal,
                           parse_int=Decimal)
        merged = {**first, **result.agreed}
        result = dataclasses.replace(result, agreed={ident: merged[ident] for ident in sorted(merged)})
        record["sample"] = {"sampled": earlier.get("sampled"), "differed": earlier.get("differed"),
                            "read_whole": True}
        ids = sorted(result.agreed)
        output.update(cases=len(ids), sampled=earlier.get("sampled"), differed=earlier.get("differed"),
                      read_whole=True)
    if result.agreed is not None:
        answers, carried = result.agreed, _carried(ctx, readers[0], set(ids))
        if carried is not None:
            answers = {**carried.pop("answers"), **answers}
            record["carried"] = carried
            output.update(carried=carried["cases"], change_hash=carried["change_hash"])
        _write(folder / "agreed.json", {**record, "answers": answers})
        latest = folder.parent / "latest"
        staged = folder.parent / f".latest-{ctx.run_id}"
        staged.write_text(ctx.run_id + "\n")
        os.replace(staged, latest)
        return "agreed", {**output, "answers": str(folder / "agreed.json")}
    for each in result.disagreed:
        for said in each["readers"]:
            said["model"] = models[said["reader"] - 1]
        each["readers"] = [{"reader": said.pop("reader"), "model": said.pop("model"), **said}
                           for said in each["readers"]]
    report = folder / f"disagreements-{round_}.json"
    _write(report, {**record, "cases": len(ids), "undecided": result.undecided, "disagreed": result.disagreed})
    return "not_agreed", {**output, "report": str(report)}
