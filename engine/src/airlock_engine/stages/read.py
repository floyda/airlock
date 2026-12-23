"""One reader of an agreement lane: a fresh sandbox holding the spec, one chunk's cases and the answer format, and
Claude Code with web search off, writing one answer for each case. Its answers come out one capped file at a time and
are kept on the host as bytes; nothing in them is opened here. The output holds counts and hashes, never a case."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import ANSWERS

from .. import agreement_files, compare, crossing, faults, pool, prices, worker
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from ..lanes import inside
from ..meter import client as meter_client
from . import implement, recheck

TURNS_A_CASE = 2      # the turns a reader is allowed for each case, on top of TURNS_BASE: one to read, one to write
TURNS_BASE = 60


def turns(cases: int, size: int) -> int:
    """A reader's turns: TURNS_BASE, TURNS_A_CASE for each case, and one for each 32 KB of cases it is handed, since
    Claude Code reads a large file in parts."""
    return TURNS_BASE + TURNS_A_CASE * cases + agreement_files.extra_turns(size)


def _copy_cases(listed: list[tuple[str, Path]], dest: Path,
                limit: agreement_files.Limits = agreement_files.DEFAULT) -> str:
    """Copy the chunk's cases to dest, and return the hash of exactly what was copied."""
    digest = hashlib.sha256()
    dest.mkdir(parents=True, exist_ok=True)
    for ident, path in listed:
        try:
            data = path.read_bytes()
        except OSError:
            raise Fault("misconfigured", "a case cannot be read") from None
        if len(data) > limit.case_bytes:
            raise Fault("misconfigured", f"a case is over {limit.case_kb} KB")
        digest.update(ident.encode() + b"\0" + data + b"\0")
        (dest / ident).write_bytes(data)
    return "sha256:" + digest.hexdigest()


def _given(ctx: Context, folder: Path) -> dict:
    """Put what the reader is handed in the stage's folder: the spec, the chunk's cases and the format, each read
    from the host now. In a pool, each chunk's cases go to cases/<chunk>/ and are named <chunk>/<case id>. Returns
    their record."""
    given = ctx.lane.agree
    if inside(ctx.folder, given.spec):
        raise Fault("misconfigured", "the spec folder holds this run's records; nothing was handed to a reader")
    try:
        schema = agreement_files.load_format(given.format)
    except agreement_files.FormatError as exc:
        raise Fault("misconfigured", f"the answer format {given.format} cannot be used: {exc}") from None
    written = json.dumps(schema, sort_keys=True)
    (folder / "answer.schema.json").write_text(written)
    format_hash = "sha256:" + hashlib.sha256(written.encode()).hexdigest()
    try:
        spec_hash = implement._copy_spec(given.spec, folder / "spec")
    except implement._TooLarge as exc:
        raise Fault("misconfigured", f"the spec folder {given.spec} is too large to hand to a reader: {exc}") from None
    except implement._Unfit as exc:
        raise Fault("misconfigured", f"the spec folder {given.spec} cannot be handed to a reader: {exc}") from None
    ids: list[str] = []
    hashes: dict[str, str] = {}
    handed = 0
    (folder / "cases").mkdir(parents=True, exist_ok=True)
    for chunk in pool.chunks(ctx):
        try:
            listed = agreement_files.case_files(given.cases, chunk, agreement_files.limits(given))
        except agreement_files.CasesError as exc:
            raise Fault("misconfigured", f"the cases cannot be handed to a reader: {exc.reason}") from None
        dest = folder / "cases" / chunk if pool.pooled(ctx) else folder / "cases"
        chosen = _chosen(ctx, chunk, [ident for ident, _ in listed])
        if chosen is None:
            hashes[chunk] = _copy_cases(listed, dest, agreement_files.limits(given))
        else:
            # Only the cases the checker listed are read again; the hash is still the whole chunk's, as compare and
            # the scenarios stage hold every answer to it.
            try:
                hashes[chunk] = recheck.chunk_hash(listed)
            except OSError:
                raise Fault("misconfigured", "a case cannot be read") from None
            listed = [(ident, path) for ident, path in listed if ident in chosen]
            if listed:
                _copy_cases(listed, dest, agreement_files.limits(given))
        handed += sum(path.stat().st_size for _, path in listed)
        ids += [pool.case_id(ctx, chunk, ident) for ident, _ in listed]
    return {"ids": ids, "spec_hash": spec_hash, "format_hash": format_hash,
            "spec_commit": implement.spec_commit(given.spec), "chunk_hash": _joined(hashes),
            **({"chunk_hashes": hashes} if pool.pooled(ctx) else {}), "handed_bytes": handed}


def _joined(hashes: dict[str, str]) -> str:
    """One chunk's hash as it is; in a pool, one hash over every chunk's, so that readers can be held to the same."""
    if len(hashes) == 1:
        return next(iter(hashes.values()))
    digest = hashlib.sha256()
    for chunk in sorted(hashes):
        digest.update(chunk.encode() + b"\0" + hashes[chunk].encode() + b"\0")
    return "sha256:" + digest.hexdigest()


def _chosen(ctx: Context, chunk: str, ids: list[str]) -> set[str] | None:
    """The chunk's cases this iteration's readers read; None for every case. After a sample that differed, every case
    not yet agreed in this run; after a split round, only the split cases, by fresh readers; after a round that did
    not agree, or (in a pool) one that agreed, none."""
    before, earlier = pool.compared(ctx, chunk, ctx.iteration - 1)
    if before == "not_agreed" or (before == "agreed" and pool.pooled(ctx)):
        return set()   # handed back already, or agreed while another chunk of the pool reads on: nothing more is read
    try:
        if before == "sample_differs":
            # The sample showed the checker missed a case: every case not yet read is read now, in the same run.
            return set(ids) - set(json.loads(Path(earlier["held_answers"]).read_text(encoding="utf-8")))
        if before == "split":
            split = json.loads(Path(earlier["split_file"]).read_text(encoding="utf-8"))
            assert isinstance(split, list) and all(isinstance(each, str) for each in split)
            return set(split) & set(ids)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise Fault("misconfigured", "what an earlier round of this run kept cannot be read from its folder; run "
                                     "the chunk again") from None
    return touched(ctx, chunk)


def touched(ctx: Context, chunk: str | None = None) -> set[str] | None:
    """The cases the chunk's checker listed, when it ran and gave a list; None when every case is read."""
    signal, output = pool.rechecked(ctx, chunk or pool.chunks(ctx)[0])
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


def _hashes(given: dict) -> dict:
    return {"chunk_hashes": given["chunk_hashes"]} if "chunk_hashes" in given else {}


def _open(ctx: Context, folder: Path) -> None:
    meter = implement._meter(ctx)

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "reader"})
        if meter is not None:
            meter.beat(name, ctx.run_key)   # the meter refuses a sandbox nobody named

    # Worked out as the sandbox starts, never recorded: a lane whose readers' image is not built stops here.
    reader_image = ctx.services.sandboxes.reader_image(ctx.lane)
    try:
        with ctx.opening():
            ctx.session = ctx.services.sandboxes.open_reader(
                spec=folder / "spec", cases=folder / "cases", answer_format=folder / "answer.schema.json",
                credential=ctx.lane.credential, on_start=named, image=reader_image,
                meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
                if meter is not None else None)
    except meter_client.MeterDown:
        raise Fault("meter_unreachable", "the meter did not answer when the reader's sandbox was named") from None
    except SandboxError as exc:
        raise Fault("sandbox_failed", faults.whole(exc)) from None


def _take(ctx: Context, ids: list[str], dest: Path) -> tuple[dict[str, str], int]:
    """Take each case's answer out of the sandbox, through the byte limit: taken, missing or too_large. A sandbox
    that stops being Ready on the way is the reader lost, not answers missing."""
    said: dict[str, str] = {}
    dest.mkdir(parents=True, exist_ok=True)
    bare = 0   # answers taken at <case id> alone
    for ident in ids:
        said[ident] = _take_one(ctx, ident, dest, f"{ident}.json")
        # A case whose id already ends in .json is answered at <id>.json.json, as the prompt says; a reader that
        # writes <id> alone means the same, unless that name is another case's own answer.
        if (said[ident] == "missing" and ident.endswith(".json") and ident.removesuffix(".json") not in ids):
            said[ident] = _take_one(ctx, ident, dest, ident)
            bare += said[ident] != "missing"
    return said, bare


def _take_one(ctx: Context, ident: str, dest: Path, name: str) -> str:
    """One answer out of the sandbox at name, kept on the host as <id>.json: taken, missing or too_large."""
    try:
        kept = dest / f"{ident}.json"
        kept.parent.mkdir(parents=True, exist_ok=True)   # in a pool, answers/<chunk>/
        ctx.session.pull_capped(f"{ANSWERS}/{name}", kept, limit=compare.ANSWER_MAX_BYTES)
        return "taken"
    except openshell.OverLimit:
        return "too_large"
    except SandboxError:
        if ctx.session.state():
            raise Fault("worker_lost", "the reader's sandbox stopped being Ready while its answers were taken "
                                       "out") from None
        return "missing"


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    number = node.settings["reader"]
    model = ctx.lane.agree.readers[number - 1].model
    folder = ctx.stage_dir()
    ctx.drop_session()   # a reader never meets the sandbox of the reader before it
    given = _given(ctx, folder)
    if not given["ids"]:
        # The checker listed no case: nothing is read, nothing is spent, and every answer is carried.
        (folder / "answers").mkdir(parents=True, exist_ok=True)
        (folder / "taken.json").write_text("{}")
        return "done", {"reader": number, "model": model, "cases": 0, "taken": 0, "missing": 0, "too_large": 0,
                        "spec_hash": given["spec_hash"], "spec_commit": given["spec_commit"],
                        "chunk_hash": given["chunk_hash"], "format_hash": given["format_hash"],
                        **_hashes(given), "answers_dir": str((folder / "answers").relative_to(ctx.folder)),
                        "taken_file": str((folder / "taken.json").relative_to(ctx.folder)), "cost_usd": 0.0}
    _open(ctx, folder)
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": node.stage, "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage=node.stage)
    argv = worker.command(crossing.reader_prompt(len(ctx.rounds), pooled=pool.pooled(ctx)), model=model,
                          web_search=False, cache=ctx.lane.cache, tools=worker.READER_TOOLS,
                          max_turns=turns(len(given["ids"]), given["handed_bytes"]))
    ctx.stage_searches = lambda: spend.searches
    try:
        ran, answered = implement._work(ctx, argv, reader, spend)
        (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
        if kind := reader.fault():
            if reader.denied:
                advice = f"; {meter_client.STOPPED}" if kind == "meter_fault" else ""
                raise Fault(kind, f"refused at the gateway: {reader.reason}{advice}", ended_by="denied")
            raise Fault(kind, "reported by the reader's own output")
        if reader.result is not None and reader.unanswered():
            # No call answered: a setting problem, unless the model's host cannot be reached from here either.
            raise Fault("model_unreachable", f"the reader ran, but {faults.UNREACHABLE}")
        if reader.dropped() and not ran.timed_out:
            raise Fault("connection_lost", "the reader's own output shows its last model call could not reach the "
                                           "model", ended_by="connection")
        if reader.result is None and not ran.timed_out:
            raise Fault(implement._gone(ctx), f"the reader ended with exit status {ran.exit_code} and no result")
        taken, bare = _take(ctx, given["ids"], folder / "answers")
        result = reader.result or {}
        total = result.get("total_cost_usd")
        cost = (float(total) if isinstance(total, (int, float)) and not isinstance(total, bool)
                and not ran.timed_out else spend.usd)
        if ctx.metered is not None:
            cost = max(cost, ctx.metered)   # a second caller in the sandbox is in the meter's figure only
        said = result.get("result")
        (folder / "summary.md").write_text(implement._clean(ctx, said if isinstance(said, str) else ""))
    finally:
        ctx.drop_session()
    (folder / "taken.json").write_text(json.dumps(taken, indent=1, sort_keys=True))
    if not any(each == "taken" for each in taken.values()):
        # It has not read the spec differently; it has not read it. Never compared: it is read again once, then the
        # run stops (faults.py). Its spend is recorded all the same.
        raise Fault("reader_failed", f"the reader ran and wrote no answer for any of its {len(taken)} cases",
                    ended_by="no_answers")
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    counts = {word: sum(1 for each in taken.values() if each == word) for word in ("taken", "missing", "too_large")}
    output = {"reader": number, "model": model, "cases": len(given["ids"]), **counts,
              "spec_hash": given["spec_hash"], "spec_commit": given["spec_commit"], "chunk_hash": given["chunk_hash"],
              "format_hash": given["format_hash"], **_hashes(given),
              "answers_dir": str((folder / "answers").relative_to(ctx.folder)),
              "taken_file": str((folder / "taken.json").relative_to(ctx.folder)),
              "trajectory": str(trajectory), "summary": str(folder / "summary.md"), "exit": ran.exit_code,
              "bare_names": bare,   # answers taken at <case id>, the id already ending in .json
              "turns": implement._whole(result.get("num_turns")), "tool_calls": reader.tool_calls,
              "output_tokens": implement._whole(usage.get("output_tokens")) or 0, "cost_usd": round(cost, 6),
              **({"ended_by": "time"} if ran.timed_out else {}),
              **({"meter_total": "unknown"} if not answered else {})}
    return "done", output
