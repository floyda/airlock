"""An agreement lane's last stage, when its `scenarios` is set: each case of the agreed chunk and its agreed answer
become one hidden-test scenario, by the owner's template, on the host and with no model. The chunk's scenarios are
written afresh, the hidden-tests folder is then checked as the harness checks it, and on any problem the folder is
put back as it was. The output holds counts only; a case is named only in the run's folder."""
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


class _Undo:
    """Every chunk's writing, put back together: in a pool, one chunk's problem puts back every chunk's scenarios."""

    def __init__(self) -> None:
        self.done: list = []

    def undo(self) -> None:
        for each in reversed(self.done):
            each.undo()


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    given = ctx.lane.agree.scenarios
    records = _agreed(ctx)
    if not records:
        return "written", {"written": 0, "removed": 0}   # a pool with every chunk handed back: nothing to write
    done = _Undo()
    try:
        for chunk, record in records:
            spec, made = _made(ctx, chunk, record)
            try:
                done.done.append(scenarios.write_chunk(given.holdouts, chunk, ctx.run_id, spec, made,
                                                       _carried(record)))
            except (scenarios.StrayFile, scenarios.TemplateError) as exc:
                raise _failed(ctx, [str(exc)], "nothing was written") from None
            except OSError as exc:
                raise _failed(ctx, [f"writing the scenarios failed ({type(exc).__name__})"],
                              "nothing was written") from None
    except BaseException:
        done.undo()
        raise
    try:
        load(given.holdouts)
    except HoldoutsError as exc:
        done.undo()
        raise _failed(ctx, str(exc).splitlines(), "the hidden tests did not validate; they were put back") from None
    except BaseException:
        done.undo()
        raise
    try:
        # Every scenario must fail every stub it may not pass, or it cannot tell a real build from a fake one.
        record = proof.tried(ctx.services.sandboxes, given.holdouts, ctx.stage_dir() / "stubs",
                             image=ctx.base_image, test_limit=ctx.lane.budgets.stage_minutes * 60,
                             on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except proof.Weak as exc:
        done.undo()
        (ctx.folder / proof.PROBLEMS).write_text("".join(f"{line}\n" for line in exc.lines), encoding="utf-8")
        raise Fault("scenarios_weak", f"{len(exc.lines)} scenario(s) pass a stub they may not, or could not be "
                    f"judged on one; they were put back; see {proof.PROBLEMS} in the run's folder") from None
    except NoResults as exc:
        done.undo()
        raise Fault("holdouts_faulty", f"the stubs check left no report ({exc.kind}); they were put back; the "
                    "harness's words are in harness.log in the stage's stubs folder") from None
    except SandboxError as exc:
        done.undo()
        raise Fault("sandbox_failed", faults.whole(exc, "the stubs check failed")) from None
    except BaseException:
        done.undo()
        raise
    ctx.event(proof.EVENT, {**record, "ok": True})
    return "written", {"written": sum(len(each.written) for each in done.done),
                       "removed": sum(len(each.removed) for each in done.done),
                       **({"chunks": len(records)} if pool.pooled(ctx) else {})}
