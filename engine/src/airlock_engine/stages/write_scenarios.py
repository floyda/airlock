"""An agreement lane's last stage, when its `scenarios` is set: each case of the agreed chunk and its agreed answer
become one hidden-test scenario, by the owner's template, on the host and with no model. The chunk's scenarios are
written afresh, the hidden-tests folder is then checked as the harness checks it, and on any problem the folder is
put back as it was. The stubs are tried by the last pool's stage of an `airlock run`, on all that the run wrote
(scenarios.Batch), once no chunk in the folder is from an older spec: until then no ticket may use these hidden tests,
and the run that agrees the last such chunk, on whichever agreement lane, tries them for every run before it. The
output holds counts only; a case is named only in the run's folder."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from airlock_harness.loader import HoldoutsError, load
from airlock_sandbox.launcher import NoResults
from airlock_sandbox.openshell import SandboxError

from .. import agreement_files, faults, pool, proof, scenarios
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from . import implement, recheck

PROBLEMS = "scenarios-problems.txt"


def _failed(ctx: Context, lines: list[str], says: str) -> Fault:
    """Keep the problems in the run's folder, where only the owner reads them, and give the fault in fixed words."""
    (ctx.folder / PROBLEMS).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return Fault("scenarios_invalid", f"{says}; see {PROBLEMS} in the run's folder")


def _agreed(ctx: Context) -> list[tuple[str, dict]]:
    """Each chunk this run agreed, with its agreed answers as compare wrote them, in name order. In a pool, a chunk
    handed back has none, and is left out."""
    found = [key for key in ctx.outputs if key[0] == "compare"]
    if not found:
        raise Fault("misconfigured", "the comparison has no record; run the chunk again")
    compared = ctx.outputs[max(found, key=lambda key: key[1])]
    if pool.pooled(ctx):
        paths = [(chunk, state.get("answers")) for chunk, state in sorted((compared.get("chunks") or {}).items())
                 if state.get("signal") == "agreed"]
    else:
        paths = [(ctx.ticket_path.name, compared.get("answers"))]
    records = []
    for chunk, path in paths:
        try:
            record = json.loads(Path(path).read_text(encoding="utf-8"))
            assert isinstance(record["answers"], dict) and record["run"] == ctx.run_id
        except (OSError, TypeError, ValueError, KeyError, AssertionError):
            raise Fault("misconfigured", "the agreed answers cannot be read from the answers folder") from None
        records.append((chunk, record))
    return records


def _cases(ctx: Context, chunk: str, record: dict) -> dict[str, object]:
    """Each case of the chunk, read from the host now and held to the bytes the readers were handed."""
    try:
        listed = agreement_files.case_files(ctx.lane.agree.cases, chunk, agreement_files.limits(ctx.lane.agree))
        digest = hashlib.sha256()
        found: dict[str, object] = {}
        for ident, path in listed:
            data = path.read_bytes()
            digest.update(ident.encode() + b"\0" + data + b"\0")
            found[ident] = data
    except (agreement_files.CasesError, OSError):
        raise Fault("misconfigured", "the chunk's cases cannot be read") from None
    if "sha256:" + digest.hexdigest() != record.get("chunk_hash") or set(found) != set(record["answers"]):
        raise Fault("misconfigured", "the chunk's cases changed after the readers read them; run the chunk again")
    parsed: dict[str, object] = {}
    for ident, data in found.items():
        try:
            parsed[ident] = json.loads(data.decode("utf-8"))  # type: ignore[union-attr]
        except (UnicodeDecodeError, ValueError, RecursionError):
            parsed[ident] = None   # not JSON: a hole from the case says so, by the case
    return parsed


def _carried(record: dict) -> dict[str, tuple[str, str]]:
    """The cases whose answers recheck carried in this run, with the run and spec they were carried from; none when
    every case was read."""
    carried = record.get("carried")
    if not isinstance(carried, dict):
        return {}
    run, spec = carried.get("from_run"), carried.get("spec_hash_before")
    ids = carried.get("carried_ids")
    if not (isinstance(run, str) and scenarios.RUN_ID.fullmatch(run) and isinstance(spec, str)
            and scenarios.SPEC_HASH.fullmatch(spec) and isinstance(ids, list)):
        raise Fault("misconfigured", "the record of what recheck carried cannot be read")
    return {ident: (run, spec) for ident in ids if isinstance(ident, str)}


def _made(ctx: Context, chunk: str, record: dict) -> tuple[str, dict[str, dict]]:
    """The chunk's scenarios by the owner's template, and the spec they were agreed on."""
    cases = _cases(ctx, chunk, record)
    # By the hash of the spec's files, never its commit: a commit elsewhere in the checkout changes no spec.
    spec = record.get("spec_hash")
    if not (isinstance(spec, str) and spec.startswith("sha256:")):
        raise Fault("misconfigured", "the agreed answers name no spec")
    try:
        template = scenarios.load_template(ctx.lane.agree.scenarios.template)
    except scenarios.TemplateError as exc:
        raise _failed(ctx, [str(exc)], "the scenarios template cannot be used") from None
    made: dict[str, dict] = {}
    problems: list[str] = []
    for ident in sorted(cases):
        try:
            made[ident] = scenarios.render(template, chunk, ident, cases[ident], record["answers"][ident])
        except scenarios.TemplateError as exc:
            problems.append(f"{exc.case}: {exc}")
    if problems:
        raise _failed(ctx, problems, f"the template did not apply to {len(problems)} case(s)")
    return spec, made


def owed(given, chunk: str, spec_hash: str) -> bool:
    """Whether the chunk is agreed on this specification and the hidden tests do not hold its scenarios from that
    agreement, since a problem put them back, or hold weak ones that a later run found (write_again).
    They can be written again from the agreed answers, with nothing read."""
    try:
        record = _latest(given, chunk)
        listed = agreement_files.case_files(given.cases, chunk, agreement_files.limits(given))
        if record.get("spec_hash") != spec_hash or recheck.chunk_hash(listed) != record.get("chunk_hash"):
            return False   # to be read again, or its cases changed since: only the owner can say what is meant
    except (OSError, TypeError, ValueError, KeyError, AssertionError, agreement_files.CasesError):
        return False
    if (given.answers / chunk / scenarios.REWRITE).exists():
        return True
    folder = given.scenarios.holdouts / "scenarios"
    return any((scenarios.written_by_stage(folder / scenarios.file_name(chunk, ident)) or {}).get("run")
               != record["run"] for ident in record["answers"])


def write_again(config, holdouts: Path, idents: set[str]) -> list[str]:
    """Mark each chunk whose scenarios in the hidden tests hold one of these, weak, to be written again from its
    agreed answers by the next run of its lane, once the owner has mended the template. They stay in place, so that
    no stubs check passes without them. Returns the agreement lanes concerned."""
    lanes: list[str] = []
    wrote = scenarios.written_from(holdouts, idents) if idents and config is not None else set()
    for name, lane in (config.agree.items() if wrote else ()):
        given = lane.agree
        if given.scenarios is None or given.scenarios.holdouts.resolve() != holdouts.resolve():
            continue
        for chunk, run in sorted(wrote):
            try:
                if (given.answers / chunk / "latest").read_text(encoding="utf-8").strip() != run:
                    continue
                (given.answers / chunk / scenarios.REWRITE).touch()
            except OSError:
                continue   # not this lane's chunk
            if name not in lanes:
                lanes.append(name)
    return lanes


def said(lanes: list[str]) -> str:
    """What the owner is to do about weak scenarios that earlier runs wrote."""
    return f"; mend the template, then also run {', '.join(lanes)}" if lanes else ""


def _latest(given, chunk: str) -> dict:
    run = (given.answers / chunk / "latest").read_text(encoding="utf-8").strip()
    record = json.loads((given.answers / chunk / run / "agreed.json").read_text(encoding="utf-8"))
    assert isinstance(record, dict) and isinstance(record["answers"], dict) and record["run"] == run
    return record


def again(ctx: Context, chunks: list[str]) -> list[tuple[str, dict]]:
    """The agreed answers of chunks that an earlier run agreed and whose scenarios were put back."""
    try:
        return [(chunk, _latest(ctx.lane.agree, chunk)) for chunk in chunks]
    except (OSError, TypeError, ValueError, KeyError, AssertionError):
        raise Fault("misconfigured", "the agreed answers cannot be read from the answers folder") from None


def write(ctx: Context, batch: scenarios.Batch, records: list[tuple[str, dict]]) -> dict:
    """Write each chunk's scenarios and check that the folder loads. On any problem, what this call wrote is put back;
    what the `airlock run` wrote before it stays. Returns the counts."""
    holdouts, before = ctx.lane.agree.scenarios.holdouts, len(batch.done)
    try:
        for chunk, record in records:
            spec, made = _made(ctx, chunk, record)
            try:
                done = scenarios.write_chunk(holdouts, chunk, record["run"], spec, made, _carried(record))
                batch.done.append(done)
                marked = ctx.lane.agree.answers / chunk / scenarios.REWRITE
                if marked.exists():
                    done.removed[marked] = marked.read_bytes()   # undoing the write puts the mark back too
                    marked.unlink()
            except (scenarios.StrayFile, scenarios.TemplateError) as exc:
                raise _failed(ctx, [str(exc)], "nothing was written") from None
            except OSError as exc:
                raise _failed(ctx, [f"writing the scenarios failed ({type(exc).__name__})"],
                              "nothing was written") from None
        try:
            load(holdouts)
        except HoldoutsError as exc:
            raise _failed(ctx, str(exc).splitlines(), "the hidden tests did not validate; they were put back") from None
    except BaseException:
        batch.undo(before)
        raise
    made = batch.done[before:]
    batch.untried = batch.untried or bool(made)
    return {"written": sum(len(each.written) for each in made), "removed": sum(len(each.removed) for each in made)}


def tried(ctx: Context, batch: scenarios.Batch, before: int = 0) -> None:
    """Try the hidden tests, as they are now, on the stubs, and record a pass by their hash: once for all that an
    `airlock run` wrote. Every scenario must fail every stub it may not pass, or it cannot tell a real build from a
    fake one: a weak one puts back everything the `airlock run` wrote. A check that could not run says nothing of
    them: it puts back only what was written after `before`, so that the stage can be run again."""
    try:
        record = proof.tried(ctx.services.sandboxes, ctx.lane.agree.scenarios.holdouts, ctx.stage_dir() / "stubs",
                             image=ctx.base_image, test_limit=ctx.lane.budgets.stage_minutes * 60,
                             on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except proof.Weak as exc:
        batch.undo()
        (ctx.folder / proof.PROBLEMS).write_text("".join(f"{line}\n" for line in exc.lines), encoding="utf-8")
        lanes = write_again(ctx.config, ctx.lane.agree.scenarios.holdouts, exc.idents)
        # Short enough that the lanes are not cut off the end of a run's reason.
        raise Fault("scenarios_weak", f"{len(exc.lines)} weak scenario(s), see {proof.PROBLEMS} in the run's folder; "
                    f"all this `airlock run` wrote was put back{said(lanes)}") from None
    except NoResults as exc:
        batch.undo(before)
        raise Fault("holdouts_faulty", f"the stubs check left no report ({exc.kind}); what this run wrote was put "
                    "back; the harness's words are in harness.log in the stage's stubs folder") from None
    except SandboxError as exc:
        batch.undo(before)
        raise Fault("sandbox_failed", faults.whole(exc, "the stubs check failed")) from None
    except BaseException:
        batch.undo(before)
        raise
    batch.untried = False
    ctx.event(proof.EVENT, {**record, "ok": True})


def later(ctx: Context) -> int:
    """How many chunks are still to be agreed again, on any agreement lane, before the stubs are worth trying. Until
    they are, every ticket lane refuses these hidden tests for naming two specs; and agreeing them changes the tests,
    so that a pass now would count for nothing. 0: try them now."""
    try:
        return scenarios.older(ctx.lane.agree.scenarios.holdouts, implement.spec_hash(ctx.lane.agree.spec))
    except implement._Unfit:
        return 0


def after(ctx: Context, node: StageNode) -> tuple[str, dict]:
    """The `stubs` stage of a run of its own, when no pool was left to do it: an `airlock run` that ended early, or
    one with nothing to read. Writes the scenarios that were put back, and tries all that is untried."""
    records, before = again(ctx, ctx.batch.owed), len(ctx.batch.done)
    output = write(ctx, ctx.batch, records)
    if count := later(ctx):
        return "written", {**output, "later": count}
    tried(ctx, ctx.batch, before)
    return "written", output


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    batch = ctx.batch = ctx.batch or scenarios.Batch()
    batch.reached = True
    records = _agreed(ctx)
    counted = {"chunks": len(records)} if pool.pooled(ctx) and records else {}
    if batch.last and batch.owed:
        records = again(ctx, batch.owed) + records
    before = len(batch.done)
    output = write(ctx, batch, records)
    if batch.last:
        batch.owed = []
        if batch.untried and (count := later(ctx)):
            counted["later"] = count
        elif batch.untried:
            tried(ctx, batch, before)
    return "written", {**output, **counted}
