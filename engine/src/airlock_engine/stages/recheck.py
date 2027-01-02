"""The checker of a chunk agreed on an older specification, when the lane's `recheck` is set. On the host: the
specification the chunk was agreed on is read back from its commit, and the change from it to the specification as it
is now is written as a unified diff; no model, and nothing a worker wrote. Then one worker in a fresh sandbox, given
the specification, the chunk's case inputs and the change, lists the cases the change could alter. Only those are
read again; every other case keeps its agreed answer (stages/compare_answers.py carries it).

Nothing it is handed is an answer, an agreed result or a hidden test. What it writes is checked against the chunk's
own ids and given to no model. Every way it can fail, the checker's or airlock's, is the signal `whole` with a reason
in fixed words: the chunk is then agreed again whole, as with no `recheck`. A failed check never carries a case. The
output holds counts, hashes and a path, never a case: the list is kept in the run's folder."""
from __future__ import annotations

import difflib
import glob
import hashlib
import json
import math
import os
import random
import re
import secrets
import tempfile
import traceback
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import TOUCHED

from .. import agreement_files, compare, crossing, format_change, gitio, network, pool, prices, worker
from ..context import CalledOff, Context
from ..faults import REFUSED, Fault
from ..graph import StageNode
from ..meter import client as meter_client
from . import implement, read

TURNS = 80


def turns(size: int) -> int:
    """The checker's turns: TURNS, and one for each 32 KB of cases it is handed, since it reads a large file in
    parts."""
    return TURNS + agreement_files.extra_turns(size)
TOUCHED_MAX_BYTES = 256 * 1024
REASONS = {
    "never_agreed": "the chunk has no agreed answers to carry",
    "not_stale": "the chunk was agreed on the specification as it is now",
    "no_commit": "the agreed answers name no commit of the specification",
    "commit_gone": "the specification's checkout no longer has the commit the chunk was agreed on",
    "commit_differs": "the specification at that commit is not what the readers read",
    "cases_changed": "the chunk's cases have changed since they were agreed",
    "format_changed": "the answer format has changed since the chunk was agreed, and an agreed answer was not found to fit it",
    "unreadable": "the specification as it is now cannot be read",
    "format_gone": "the answer format the chunk was agreed on is in no commit of its checkout, so the checker could not be "
                   "shown what changed",
    "too_large": "the change to the specification, or to the answer format, is over 128 KB",
    "budget": "less than the checker's cap was left of the run's cost limit",
    "sandbox_failed": "the checker's sandbox could not be started",
    "no_image": "the readers' image is not built; airlock check says how to build it",
    "misconfigured": "the lane's credential could not be read for the checker",
    "meter_unreachable": "the meter did not answer",
    "over_budget": "the checker reached its cost cap",
    "worker_lost": "the checker's sandbox stopped while it worked",
    "worker_crashed": "the checker ended before it finished",
    "denied": "the gateway refused the checker",
    REFUSED: "the model declined to check them",
    "timed_out": "the checker ran out of time",
    "nothing_written": "the checker wrote no list",
    "connection_lost": "the connection was lost while the checker worked",
    "list_too_large": "the checker's list was over 256 KB",
    "not_a_list": "the checker's list is not a JSON array of case ids",
    "unknown_case": "the checker's list names a case the chunk does not have",
    "change_unread": "the checker did not read the whole change, twice",
    "error": "the check stopped on an error in airlock",
}

MAX_CHANGE_BYTES = 128 * 1024   # a larger change is too large to check by parts: the whole chunk is agreed again
PART_BYTES = 12 * 1024          # one part of a change: small enough to be shown whole by one tool call
LINE_CHARS = 1000               # a longer line is broken: the tool that reads a file cuts a long one short
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class Whole(Exception):
    """Why the chunk is agreed again whole: one key of REASONS."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def agreed(answers: Path, chunk: str) -> dict:
    """The chunk's latest agreed answers, as compare wrote them."""
    try:
        latest = (answers / chunk / "latest").read_text().strip()
        record = json.loads((answers / chunk / latest / "agreed.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Whole("never_agreed") from None
    if not (isinstance(record, dict) and isinstance(record.get("answers"), dict)):
        raise Whole("never_agreed")
    return record


def old_spec(spec: Path, commit: object, dest: Path, spec_hash: object) -> None:
    """Write the spec folder's files as they were at the commit into dest, and check they are what the readers read:
    their hash must be the one the agreed answers name."""
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise Whole("no_commit")
    try:
        top = Path(gitio.git("rev-parse", "--show-toplevel", cwd=spec))
        prefix = gitio.git("rev-parse", "--show-prefix", cwd=spec)
        gitio.git("cat-file", "-e", f"{commit}^{{commit}}", cwd=top)
        gitio.export(top, commit, prefix.rstrip("/"), dest)
    except gitio.GitError:
        raise Whole("commit_gone") from None
    try:
        found = implement.spec_hash(dest)
    except implement._Unfit:
        raise Whole("commit_differs") from None
    if found != spec_hash:
        raise Whole("commit_differs")


def _files(folder: Path) -> dict[str, bytes]:
    return {relative: path.read_bytes() for relative, path in implement._spec_files(folder)}


def change(old: Path, new: Path) -> bytes:
    """The change from the old spec folder to the new one, as a unified diff of every file, in path order. A file
    that is not UTF-8 text is named as changed, not shown."""
    before, after = _files(old), _files(new)
    out: list[str] = []
    for relative in sorted(set(before) | set(after)):
        was, now = before.get(relative), after.get(relative)
        if was == now:
            continue
        try:
            old_lines = was.decode("utf-8").splitlines(keepends=True) if was is not None else []
            new_lines = now.decode("utf-8").splitlines(keepends=True) if now is not None else []
        except UnicodeDecodeError:
            out.append(f"Binary file {relative} changed\n")
            continue
        for line in difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{relative}" if was is not None
                                         else "/dev/null", tofile=f"b/{relative}" if now is not None else "/dev/null"):
            out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out).encode("utf-8")


def parts(made: bytes) -> list[str]:
    """The change in small parts, for a checker to read one at a time and have each shown whole. A line over LINE_CHARS
    is broken, at a space where there is one, and goes on after the same mark and a `~`. Every part begins and ends
    by saying which it is."""
    lines: list[str] = []
    for line in made.decode("utf-8").splitlines():
        mark, rest = line[:1], line
        while len(rest) > LINE_CHARS:
            at = rest.rfind(" ", LINE_CHARS // 2, LINE_CHARS) + 1 or LINE_CHARS
            lines.append(rest[:at])
            rest = f"{mark}~ {rest[at:]}"
        lines.append(rest)
    found: list[list[str]] = [[]]
    size = 0
    for line in lines:
        own = len(line.encode("utf-8")) + 1
        if found[-1] and size + own > PART_BYTES:
            found.append([])
            size = 0
        found[-1].append(line)
        size += own
    count = len(found)
    return ["\n".join((f"[part {place} of {count} begins]", *each, f"[part {place} of {count} ends]")) + "\n"
            for place, each in enumerate(found, start=1)]


def _write_parts(made: bytes, folder: Path, ending: str = ".diff") -> None:
    folder.mkdir()
    for place, text in enumerate(parts(made), start=1):
        (folder / f"part-{place:02d}{ending}").write_text(text, encoding="utf-8")


class Unread:
    """The lines of the change that no tool call has yet shown the checker. What it was shown is only looked through."""

    def __init__(self, *folders: Path) -> None:
        self.lines = {line.rstrip() for folder in folders if folder.is_dir() for path in folder.iterdir()
                      for line in path.read_text(encoding="utf-8").split("\n") if line.strip()}

    def shown(self, text: str) -> None:
        self.lines = {line for line in self.lines if line not in text}


def change_hash(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def draw(carried: list[str], share: float, seed: int, least: int = 2) -> list[str]:
    """The cases read again as a sample of those carried: `share` of them, at least `least` when share is above 0, all
    of them when there are fewer. The same seed draws the same cases."""
    if share <= 0 or not carried:
        return []
    wanted = min(len(carried), max(least, math.ceil(share * len(carried))))
    return sorted(random.Random(seed).sample(sorted(carried), wanted))


def touched(data: bytes, ids: list[str]) -> list[str]:
    """The checker's list, held to the chunk's own ids: a JSON array of strings, each one of them. Anything else is
    a list that cannot be trusted, and the whole chunk is agreed again."""
    try:
        said = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Whole("not_a_list") from None
    if not isinstance(said, list) or not all(isinstance(each, str) for each in said):
        raise Whole("not_a_list")
    known = set(ids)
    if any(each not in known for each in said):
        raise Whole("unknown_case")
    return sorted(set(said))


def chunk_hash(listed: list[tuple[str, Path]]) -> str:
    """The hash of a chunk's cases, as a reader's stage makes it, without copying them."""
    digest = hashlib.sha256()
    for ident, path in listed:
        digest.update(ident.encode() + b"\0" + path.read_bytes() + b"\0")
    return "sha256:" + digest.hexdigest()


def format_hash(schema: object) -> str:
    """The hash of an answer format, as a reader's stage makes it."""
    return "sha256:" + hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()


def old_format(form: Path, wanted: object) -> object:
    """The answer format with this hash, from the history of the checkout that `form` is in: any file of its name, in
    any folder, on any branch, so that a format is still found when its chunks have moved to another lane's folder."""
    try:
        listed = gitio.git("log", "--all", "--format=", "--raw", "--no-abbrev", "--no-renames", "--",
                           f":(top,glob)**/{glob.escape(form.name)}", cwd=form.parent)
        for blob in dict.fromkeys(line.split()[3] for line in listed.splitlines() if line.startswith(":")):
            if not blob.strip("0"):
                continue   # the commit took the file away
            try:
                schema = json.loads(gitio.git("cat-file", "blob", blob, cwd=form.parent))
            except (ValueError, RecursionError):
                continue
            if format_hash(schema) == wanted:
                return schema
    except (gitio.GitError, OSError):
        pass
    raise Whole("format_gone")


def _format_change(form: Path, schema: object, wanted: object) -> bytes | None:
    """What changed from the answer format with this hash to this one, as the checker is shown it; None when it is in
    no commit."""
    try:
        return format_change.listed(old_format(form, wanted), schema).encode("utf-8")
    except Whole:
        return None


def held_to(form: Path, schema: object, record: dict, fit: Callable[[object, Iterable[object]], bool] | None = None,
            changed: Callable[[Path, object, object], bytes | None] = _format_change) -> tuple[int, bytes] | None:
    """None when the chunk was agreed on this answer format. When it was agreed on another, how many agreed answers
    were held to this one, all of them, and every one fits; and what changed from that format to this one, as a
    list (format_change.py), which the checker is shown. A format that has only grown so carries what was agreed on it before. Raises
    Whole when an answer does not fit, or the check could not say that it does, or there is no change to show. `fit`
    and `changed` stand in for the two costly questions, for a caller that asks them of many chunks."""
    if format_hash(schema) == record.get("format_hash"):
        return None
    if not (fit or compare.all_fit)(schema, record["answers"].values()):
        raise Whole("format_changed")
    if (made := changed(form, schema, record.get("format_hash"))) is None:
        raise Whole("format_gone")
    if len(made) > MAX_CHANGE_BYTES:
        raise Whole("too_large")
    return len(record["answers"]), made


def _given(ctx: Context, folder: Path, record: dict, chunk: str) -> tuple[list[str], bytes, int, int | None]:
    """Put what the checker is handed in the stage's folder: the specification as it is now, the chunk's cases, the
    change and, when the answer format has changed, its change and the format as it is now. Returns the chunk's ids, the change, the bytes of cases handed over, and how many agreed answers were
    held to a changed format (held_to). Raises Whole when the answers cannot be carried."""
    schema, listed = _still(ctx.lane.agree, record, chunk)
    made, fitted = _shown(ctx, folder, record, schema)
    read._copy_cases(listed, folder / "cases", agreement_files.limits(ctx.lane.agree))
    return [ident for ident, _ in listed], made, sum(path.stat().st_size for _, path in listed), fitted


def _still(given, record: dict, chunk: str) -> tuple[object, list[tuple[str, Path]]]:
    """The answer format, and the chunk's cases, which must be what they were when it was agreed."""
    try:
        schema = agreement_files.load_format(given.format)
        listed = agreement_files.case_files(given.cases, chunk, agreement_files.limits(given))
        cases_hash = chunk_hash(listed)
    except (agreement_files.FormatError, agreement_files.CasesError, OSError):
        raise Whole("cases_changed") from None
    if cases_hash != record.get("chunk_hash"):
        raise Whole("cases_changed")
    return schema, listed


def _shown(ctx: Context, folder: Path, record: dict, schema: object) -> tuple[bytes, int | None]:
    """Put the specification and the change in the stage's folder, for cases agreed as this record says. Returns the
    change, and how many agreed answers were held to a changed format."""
    given, fitted = ctx.lane.agree, None
    if (held := held_to(given.format, schema, record)) is not None:
        fitted, shown = held
        _write_parts(shown, folder / "format-change", ".txt")
        (folder / "answer.schema.json").write_text(json.dumps(schema, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    try:
        now = implement._copy_spec(given.spec, folder / "spec")
    except implement._Unfit:
        raise Whole("unreadable") from None
    if now == record.get("spec_hash"):
        raise Whole("not_stale")
    old_spec(given.spec, record.get("spec_commit"), folder / "spec-before", record.get("spec_hash"))
    made = change(folder / "spec-before", folder / "spec")
    if len(made) > MAX_CHANGE_BYTES:
        raise Whole("too_large")
    (folder / "change.diff").write_bytes(made)
    _write_parts(made, folder / "change")
    return made, fitted


def carries(given, chunk: str) -> bool:
    """Whether the chunk's agreed answers could be carried at all: the same cases as when it was agreed, and answers
    that fit the format as it is now. When not, its checker says `whole` at once, so every case will be read."""
    return uncarried(given, chunk) is None


def uncarried(given, chunk: str, **asked) -> str | None:
    """Why the chunk's agreed answers cannot be carried, one key of REASONS, before anything is checked or spent; None
    when its checker will be asked. `asked` is held_to's `fit` and `changed`."""
    try:
        record = agreed(given.answers, chunk)
        schema = agreement_files.load_format(given.format)
        cases = chunk_hash(agreement_files.case_files(given.cases, chunk, agreement_files.limits(given)))
        if cases != record.get("chunk_hash"):
            return "cases_changed"
        held_to(given.format, schema, record, **asked)
    except Whole as whole:
        return whole.reason
    except (agreement_files.FormatError, agreement_files.CasesError, OSError):
        return "cases_changed"
    return None


BESIDE = 4   # the most format checkers that work side by side when many chunks are looked at


def uncarried_each(given, chunks: list[str]) -> dict[str, str | None]:
    """`uncarried` for many chunks, side by side. Chunks looked at one after another share one format checker, and what
    changed from an older answer format is worked out once for all the chunks agreed on it."""
    found: dict[str, str | None] = {}
    shown: dict[object, bytes | None] = {}

    def changed(form: Path, schema: object, wanted: object) -> bytes | None:
        if wanted not in shown:   # two threads may both ask: they are given the same
            shown[wanted] = _format_change(form, schema, wanted)
        return shown[wanted]

    def look(some: list[str]) -> None:
        with compare.Fits() as fits:
            for chunk in some:
                found[chunk] = uncarried(given, chunk, fit=fits, changed=changed)

    count = min(BESIDE, os.cpu_count() or 1, len(chunks))
    if count:
        with ThreadPoolExecutor(count) as pool_:
            list(pool_.map(look, [chunks[place::count] for place in range(count)]))
    return {chunk: found[chunk] for chunk in chunks}


def change_sizes(spec: Path, records: list[dict]) -> list[int]:
    """The bytes of each change a checker of these agreed answers would be handed, one for each specification they were
    agreed on. One that cannot be read back is left out: the run says why."""
    found = []
    with tempfile.TemporaryDirectory() as made:
        folder = Path(made)
        try:
            now = implement._copy_spec(spec, folder / "now")
        except implement._Unfit:
            return []
        for place, (was, commit) in enumerate(sorted({(str(each.get("spec_hash")), str(each.get("spec_commit")))
                                                      for each in records})):
            if was == now:
                continue
            try:
                old_spec(spec, commit, folder / str(place), was)
            except Whole:
                continue
            found.append(len(change(folder / str(place), folder / "now")))
    return found


def _open(ctx: Context, folder: Path) -> None:
    meter = implement._meter(ctx)
    grown = {"format_change": folder / "format-change", "answer_format": folder / "answer.schema.json"} \
        if (folder / "format-change").exists() else {}

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "checker"})
        if meter is not None:
            meter.beat(name, ctx.run_key)

    try:
        reader_image = ctx.services.sandboxes.reader_image(ctx.lane)
    except Fault:
        raise Whole("no_image") from None
    try:
        with ctx.opening():
            ctx.session = ctx.services.sandboxes.open_checker(
                spec=folder / "spec", cases=folder / "cases", change=folder / "change",
                **grown, credential=ctx.lane.credential, on_start=named, image=reader_image,
                meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
                if meter is not None else None)
    except meter_client.MeterDown:
        raise Whole("meter_unreachable") from None
    except SandboxError:
        raise Whole("sandbox_failed") from None


def _work(ctx: Context, stage: str, folder: Path, ids: list[str], cap: float, model: str,
          handed: int = 0) -> tuple[list[str], dict]:
    """Run the checker and take its list out. Its calls are recorded under its own stage's name, since a pool's
    checkers work side by side. Returns the list, held to the chunk's ids, and what the stage records
    of the worker. Raises Whole with why there is no list that can be used."""
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": stage, "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    unread = Unread(folder / "change", folder / "format-change")
    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage=stage, on_shown=unread.shown)
    argv = worker.command(crossing.recheck_prompt((folder / "format-change").exists()), model=model, web_search=False, max_turns=turns(handed),
                          cache=ctx.lane.cache, tools=worker.READER_TOOLS)
    ctx.stage_searches = lambda: spend.searches
    ctx.stage_cost = lambda: spend.usd
    try:
        ran, _ = implement._work(ctx, argv, reader, spend, limit_usd=cap)
    except Fault as fault:
        raise Whole("denied" if fault.ended_by == "denied" else fault.kind if fault.kind in REASONS
                    else "worker_crashed") from None
    (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
    if kind := reader.fault():
        raise Whole("denied" if reader.denied else kind if kind in REASONS else "worker_crashed")
    if reader.refused():
        raise Whole(REFUSED)
    if ran.timed_out:
        raise Whole("timed_out")
    if network.lost(ctx, reader):
        raise Whole("connection_lost")
    taken = folder / "touched-as-written.json"
    try:
        ctx.session.pull_capped(TOUCHED, taken, limit=TOUCHED_MAX_BYTES)
    except openshell.OverLimit:
        raise Whole("list_too_large") from None
    except SandboxError:
        raise Whole(REFUSED if reader.turned_down() else "nothing_written") from None
    listed = touched(taken.read_bytes(), ids)
    result = reader.result or {}
    total = result.get("total_cost_usd")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        ctx.stage_cost = lambda: float(total)   # the worker's own figure, as a reader's is taken
    if unread.lines:
        ctx.event("change_unread", {"stage": stage, "lines": len(unread.lines)})
        raise Whole("change_unread")   # what it left out may hang on a line it never saw
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    return listed, {"trajectory": str(trajectory), "exit": ran.exit_code,
                    "turns": implement._whole(result.get("num_turns")), "tool_calls": reader.tool_calls,
                    "output_tokens": implement._whole(usage.get("output_tokens")) or 0}


def _checked(ctx: Context, stage: str, folder: Path, ids: list[str], handed: int) -> tuple[list[str], dict]:
    """The checker, run once more, afresh, when the connection dropped and came back (network.again) or when it had not
    read the whole change, before the chunk is read whole. What the first one spent stays in the stage's cost."""
    setting = ctx.lane.agree.recheck
    first = 0.0
    for attempt in (1, 2):
        if attempt == 2 and not ctx.tally.reserve(first + setting.usd, ctx.most(), ctx):
            raise Whole("budget")
        _open(ctx, folder)
        try:
            return _work(ctx, stage, folder, ids, setting.usd, setting.model, handed)
        except Whole as whole:
            if whole.reason not in ("connection_lost", "change_unread") or attempt == 2:
                raise
            first = _cost(ctx)
            ctx.drop_session()
            if whole.reason == "connection_lost" and not network.again(ctx, stage):
                raise
        finally:
            ctx.drop_session()
            if attempt == 2:
                implement.add_spent(ctx, first)
    raise AssertionError("unreachable")


def _cost(ctx: Context) -> float:
    cost = float(ctx.stage_cost()) if ctx.stage_cost is not None else 0.0
    if ctx.metered is not None:
        cost = max(cost, ctx.metered)
    return round(cost, 6)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    setting = ctx.lane.agree.recheck
    folder = ctx.stage_dir()
    chunk = node.settings.get("chunk") or ctx.ticket_path.name   # in a pool, each chunk has a stage of its own
    output: dict = {"model": setting.model, "cases": None, "touched": None, "carried": None,
                    **({"chunk": chunk} if pool.pooled(ctx) else {})}
    ctx.drop_session()
    ctx.metered = None
    if ctx.signals.get(("map", 0)) == "picked":
        from . import packs, play_map   # here: both lead back to this module
        if chunk in play_map.read(ctx)["picked"]:
            return packs.gather(ctx, chunk)   # its tests were shared out to checkers already
    try:
        record = agreed(ctx.lane.agree.answers, chunk)
        output["from_run"] = record.get("run") if isinstance(record.get("run"), str) else None
        ids, made, handed, fitted = _given(ctx, folder, record, chunk)
        output.update(cases=len(ids), change_bytes=len(made), change_hash=change_hash(made),
                      **({"format_fits": fitted} if fitted is not None else {}))
        if not ctx.tally.reserve(setting.usd, ctx.most(), ctx):
            raise Whole("budget")
        listed, worked = _checked(ctx, node.stage, folder, ids, handed)
        output.update(worked)
        # A sample of what it carries is read again beside what it listed, drawn only now, from what it left off,
        # so it cannot shape the draw. The readers are handed one list and never told which cases were drawn.
        # Cases the last run agreed only on a second look are never carried: they are read again as well.
        split = record.get("relooked") if isinstance(record.get("relooked"), list) else []
        again = sorted(set(split) & set(ids) - set(listed))
        seed = secrets.randbits(32)
        drawn = draw([each for each in ids if each not in {*listed, *again}], setting.sample, seed)
        (folder / "sampled.json").write_text(json.dumps(drawn) + "\n")
        kept = folder / "touched.json"
        read = {*listed, *again, *drawn}
        kept.write_text(json.dumps(sorted(read)) + "\n")
        return "touched", {**output, "touched": len(listed), "carried": len(ids) - len(read), "relooked": len(again),
                           "sampled": len(drawn), "sample_seed": seed, "sampled_file": str(folder / "sampled.json"),
                           "touched_file": str(kept), "cost_usd": _cost(ctx)}
    except Whole as whole:
        ctx.drop_session()
        return "whole", {**output, "reason": whole.reason, "cost_usd": _cost(ctx)}
    except Fault as fault:   # the credential, read as the sandbox opens: the chunk is agreed whole all the same
        ctx.drop_session()
        reason = fault.kind if fault.kind in REASONS else "error"
        return "whole", {**output, "reason": reason, "cost_usd": _cost(ctx)}
    except CalledOff:
        raise   # a checker beside it ended the run
    except Exception:   # a bug here must not carry a case: the chunk is agreed whole
        ctx.drop_session()
        try:
            redact = ctx.services.sandboxes.redactor(ctx.lane.credential)
            (folder / "recheck-error.txt").write_bytes(redact(traceback.format_exc().encode()))
        except Exception:
            pass   # the reason alone is kept
        return "whole", {**output, "reason": "error", "cost_usd": _cost(ctx)}
