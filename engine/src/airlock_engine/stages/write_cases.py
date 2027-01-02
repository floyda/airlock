"""The writer of an agreement lane's test cases: one worker in a fresh sandbox, given the specification, the shape of a
case, the cases that are there already and the ids of the criteria that have too few. It writes inputs alone, and for
each the criteria it tries, never what the result should be.

On the host each file comes out through a byte limit, is parsed as JSON and held to the shape by the same checker as an
answer, and is written under a name of the host's own, so that no word of the writer's reaches a reader but the input
itself. Nothing it wrote is run. What it tried is kept in a hidden folder beside the chunks. The output holds criteria's
ids, counts and names of chunks, never a case."""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import NEW_CASES, WRITTEN_CASES

from .. import agreement_files, compare, crossing, faults, prices, scenarios, tickets, worker
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from ..lanes import inside
from ..meter import client as meter_client
from . import implement, read

STAGE = "write_cases"
TICKET = "case-writer"            # its runs are case-writer-1, case-writer-2, ... on the lane
RECORDS = ".written"              # in the cases folder; hidden, so it is no chunk
MOST = 300                        # cases one writer may write, as many as one reader session holds
A_CHUNK = 40                      # cases it wrote that go in one chunk, so that a hand-back is about a few
TURNS = 120
TURNS_A_CASE = 3
LIST_MAX_BYTES = 1024 * 1024
TAKE_S = 60                       # the longest a writer stopped for money is kept to take out what it wrote
DROPPED = ("bad_line", "missing", "too_large", "not_json", "not_in_shape", "repeated", "over_most")
OWN = re.compile(r"written-[0-9]+/w[0-9]+-[0-9]+\.json")   # the host's names for them, as _keep gives them
RECORD = re.compile(re.escape(TICKET) + r"-([0-9]+)\.json")


def _records(cases: Path) -> list[dict]:
    """What each writer before said that the cases try, oldest first."""
    found: list[tuple[int, dict]] = []
    try:
        entries = list(os.scandir(cases / RECORDS))
    except OSError:
        return []
    for entry in entries:
        if (named := RECORD.fullmatch(entry.name)) is None or not entry.is_file(follow_symlinks=False):
            continue
        try:
            said = json.loads(Path(entry.path).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(said, dict) and isinstance(said.get("cases"), dict) and isinstance(said.get("asked"), list):
            found.append((int(named[1]), said))
    return [said for _, said in sorted(found, key=lambda each: each[0])]


def _said_of(cases: Path) -> dict[str, dict]:
    """What the writers together said of each case. Each is asked only about the criteria that were short at the time,
    so a later one adds to what was said of a case and takes nothing from it."""
    found: dict[str, dict] = {}
    for kept in _records(cases):
        for name, said in kept["cases"].items():
            if not isinstance(said, dict):
                continue
            own = found.setdefault(name, {"tries": [], "at_limit": False})
            tries = said.get("tries") if isinstance(said.get("tries"), list) else []
            own["tries"] += [each for each in dict.fromkeys(map(str, tries)) if each not in own["tries"]]
            own["at_limit"] = own["at_limit"] or said.get("at_limit") is True
    return found


def record(given, run_id: str) -> Path:
    """Where a writer's run keeps what it said the cases try."""
    return given.cases / RECORDS / f"{run_id}.json"


def written(given) -> set[str]:
    """The cases that a writer made, each as <chunk>/<case id>."""
    return {name for name in _said_of(given.cases) if OWN.fullmatch(name)}


def graph() -> tuple[StageNode, ...]:
    return (StageNode(STAGE),)


def _there(given) -> list[tuple[str, str, Path]]:
    """Every case on the host: its chunk, its id and its path. A chunk that cannot be listed is left out: the readers'
    stage and `check` say why."""
    found = []
    for chunk in agreement_files.chunks(given.cases):
        try:
            found += [(chunk, ident, path) for ident, path in
                      agreement_files.case_files(given.cases, chunk, agreement_files.limits(given))]
        except (agreement_files.CasesError, OSError):
            continue
    return found


def counts(given) -> dict[str, dict[str, int]]:
    """For each criterion that is judged, how many of the cases on the host try it, and how many of those are at a
    limit: by what a writer said of a case, or else by the scenario written from it. Raises tickets.TicketError when
    the hidden tests' manifest cannot be read."""
    found = {each: {"cases": 0, "at_limit": 0} for each in tickets.standing(given.scenarios.holdouts).judged()}
    said = _said_of(given.cases)
    for chunk, ident, _ in _there(given):
        own = said.get(f"{chunk}/{ident}")
        if own is not None:
            tried = own["tries"]
        else:
            tried = tickets.named_in(given.scenarios.holdouts / "scenarios" / scenarios.file_name(chunk, ident))
        for each in tried:
            if isinstance(each, str) and each in found:
                found[each]["cases"] += 1
                found[each]["at_limit"] += own is not None and own["at_limit"]
    return found


def short(given) -> list[str]:
    """The criteria with fewer cases than the lane asks for."""
    return [name for name, each in counts(given).items() if each["cases"] < given.writer.each]


def due(given) -> list[str]:
    """The criteria a writer is to be asked about now: those that are short, and that no writer has been asked about
    for as many cases on the specification as it is. One it could not find enough for is not asked about again at every
    run, until the specification changes or the lane asks for more. Nothing when the lane has no writer, or what it goes by cannot be read: the run that follows says why."""
    if given.writer is None:
        return []
    try:
        now = implement.spec_hash(given.spec)
        asked = {each for kept in _records(given.cases) for each in kept["asked"]
                 if kept.get("spec_hash") == now and isinstance(each, str) and _enough(kept, given)}
        return [each for each in short(given) if each not in asked]
    except (tickets.TicketError, implement._Unfit, OSError):
        return []


def _enough(kept: dict, given) -> bool:
    """Whether that writer was asked for as many cases a criterion as the lane asks for now."""
    return isinstance(kept.get("each"), int) and kept["each"] >= given.writer.each


@dataclass
class Taken:
    """What came out of the sandbox and can be used: each new case's bytes, in order, and what each case tries."""
    new: list[tuple[bytes, dict]] = field(default_factory=list)
    old: dict[str, dict] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)
    listed: bool = False

    def drop(self, why: str) -> None:
        self.dropped[why] = self.dropped.get(why, 0) + 1


class _Out:
    """Takes the writer's files out of the sandbox, once, as bytes: its list, then each file the list names. `take` is
    also what the watchdog calls when the writer has reached its cap, before its sandbox goes: what it had written by
    then is kept."""

    def __init__(self, session, folder: Path, limit: agreement_files.Limits, most: int) -> None:
        self._session, self._folder, self._limit, self._most = session, folder, limit, most
        self._tried = False
        self._over = threading.Event()
        self.lines: list[bytes] | None = None
        self.files: dict[str, Path | str] = {}   # by the writer's own name: where it is kept, or why it is not

    def take(self) -> None:
        """For a writer that was stopped: never raises, and never holds its stop up past TAKE_S."""
        thread = threading.Thread(target=self._quietly, name="airlock-cases", daemon=True)
        thread.start()
        thread.join(TAKE_S)
        self._over.set()

    def _quietly(self) -> None:
        try:
            self.all()
        except Exception:
            pass   # what was taken before this is kept

    def all(self) -> None:
        if self._tried:
            return
        self._tried = True
        kept = self._folder / "written.jsonl"
        self._session.pull_capped(WRITTEN_CASES, kept, limit=LIST_MAX_BYTES)
        self.lines = kept.read_bytes().splitlines()
        for name in dict.fromkeys(_name(line) for line in self.lines):
            if name is None or "/" in name or len(self.files) >= 2 * self._most or self._over.is_set():
                continue
            dest = self._folder / "taken" / f"{len(self.files) + 1}.json"   # never the writer's name on the host
            try:
                self._session.pull_capped(f"{NEW_CASES}/{name}", dest, limit=self._limit.case_bytes)
                found: Path | str = dest
            except openshell.OverLimit:
                found = "too_large"
            except SandboxError:
                if self._session.state():
                    raise
                found = "missing"
            if self._over.is_set():
                return   # it came too late to be counted on
            self.files[name] = found


def _line(line: bytes) -> dict | None:
    try:
        said = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return said if isinstance(said, dict) else None


def _name(line: bytes) -> str | None:
    """The case a line names: a file of the writer's own, or a case that was there, as <chunk>/<case id>."""
    said = _line(line)
    name = said.get("case") if said is not None else None
    if not isinstance(name, str) or not all(tickets.NAME.fullmatch(part) for part in name.split("/")):
        return None
    return name if name.count("/") < 2 else None


def _said(line: bytes, criteria: set[str]) -> dict | None:
    """What a line says its case tries, held to the criteria's own ids; None when it says nothing that can be used."""
    said = _line(line)
    tries = said.get("tries") if said is not None else None
    if _name(line) is None or not isinstance(tries, list) or not tries:
        return None
    if not all(isinstance(each, str) and each in criteria for each in tries):
        return None
    return {"tries": list(dict.fromkeys(tries)), "at_limit": said.get("at_limit") is True}


def _sorted_out(out: _Out, there: dict[str, Path], criteria: set[str], shape: object, most: int) -> Taken:
    """What can be used of what came out. A case that is not in the shape, or is one that was there or that came before
    it, is dropped and counted."""
    found = Taken(listed=out.lines is not None)
    seen = set()
    for path in there.values():
        try:
            value = compare.parse(path.read_bytes(), limit=None)
        except OSError:
            continue
        if isinstance(value, compare.Value):
            seen.add(repr(compare.sorted_form(value.canon)))
    done: set[str] = set()
    with compare.FormatChecker(shape) as checker:
        for line in out.lines or []:
            if not line.strip():
                continue
            name, said = _name(line), _said(line, criteria)
            if name is None or said is None or name in done:
                found.drop("bad_line")
                continue
            done.add(name)
            if "/" in name:
                if name in there:
                    found.old[name] = said
                else:
                    found.drop("missing")
                continue
            kept = out.files.get(name, "over_most" if len(out.files) >= 2 * most else "missing")
            if isinstance(kept, str):
                found.drop(kept)
                continue
            data = kept.read_bytes()
            value = compare.parse(data, limit=None)
            if isinstance(value, compare.Undecided):
                value = compare.Value(json.loads(data))   # a case may be any JSON value, that one too
            if not isinstance(value, compare.Value):
                found.drop("not_json")
                continue
            form = repr(compare.sorted_form(value.canon))
            if isinstance(checker.check(value), compare.Refused):
                found.drop("not_in_shape")
            elif form in seen:
                found.drop("repeated")
            elif len(found.new) >= most:
                found.drop("over_most")
            else:
                seen.add(form)
                found.new.append((data, said))
    return found


def _chunked(new: list[tuple[bytes, dict]], limit: agreement_files.Limits) -> list[list[tuple[bytes, dict]]]:
    """The new cases in chunks of at most A_CHUNK, and of no more bytes than the lane's chunk_kb."""
    found: list[list[tuple[bytes, dict]]] = []
    size = 0
    for data, said in new:
        if not found or len(found[-1]) >= A_CHUNK or size + len(data) > limit.chunk_bytes:
            found.append([])
            size = 0
        found[-1].append((data, said))
        size += len(data)
    return found


def _keep(ctx: Context, given, taken: Taken, asked: list[str], spec_hash: str) -> list[str]:
    """Write the new cases into chunks of their own, whole chunks at a time, and then the record of what each tries.
    A case's name is the host's: a reader sees it, and it says nothing of what the writer thought."""
    limit = agreement_files.limits(given)
    made: list[str] = []
    tried = dict(taken.old)
    place = 0
    for cases in _chunked(taken.new, limit):
        place += 1
        while (given.cases / f"written-{place:02d}").exists() or (given.answers / f"written-{place:02d}").exists():
            place += 1
        chunk = f"written-{place:02d}"
        making = given.cases / f".{chunk}-{ctx.run_id}"
        shutil.rmtree(making, ignore_errors=True)
        making.mkdir()
        for number, (data, said) in enumerate(cases, start=1):
            ident = f"w{place:02d}-{number:03d}.json"
            (making / ident).write_bytes(data)
            tried[f"{chunk}/{ident}"] = said
        making.rename(given.cases / chunk)
        made.append(chunk)
    kept = record(given, ctx.run_id)
    kept.parent.mkdir(exist_ok=True)
    with open(kept, "x", encoding="utf-8") as file:
        file.write(json.dumps({"run": ctx.run_id, "model": given.writer.model, "spec_hash": spec_hash, "asked": asked,
                               "each": given.writer.each, "cases": tried}, indent=1, sort_keys=True) + "\n")
    return made


def _given(ctx: Context, folder: Path, asked: list[str], criteria: list[str], most: int) -> tuple[dict, dict[str, Path], int]:
    """Put what the writer is handed in the stage's folder. Returns what is recorded of it, the cases that are there
    by <chunk>/<case id>, and their bytes."""
    given = ctx.lane.agree
    if inside(ctx.folder, given.spec):
        raise Fault("misconfigured", "the spec folder holds this run's records; nothing was handed to the writer")
    try:
        shape = agreement_files.load_format(given.writer.format)
    except agreement_files.FormatError as exc:
        raise Fault("misconfigured", f"the shape of a case {given.writer.format} cannot be used: {exc}") from None
    (folder / "case.schema.json").write_text(json.dumps(shape, sort_keys=True))
    try:
        spec_hash = implement._copy_spec(given.spec, folder / "spec")
    except implement._TooLarge as exc:
        raise Fault("misconfigured", f"the spec folder {given.spec} is too large to hand to the writer: {exc}") from None
    except implement._Unfit as exc:
        raise Fault("misconfigured", f"the spec folder {given.spec} cannot be handed to the writer: {exc}") from None
    (folder / "cases").mkdir()
    there: dict[str, Path] = {}
    limit = agreement_files.limits(given)
    handed = 0
    listed: dict[str, list[tuple[str, Path]]] = {}
    for chunk, ident, path in _there(given):
        listed.setdefault(chunk, []).append((ident, path))
        there[f"{chunk}/{ident}"] = path
        handed += path.stat().st_size
    for chunk, cases in listed.items():
        read._copy_cases(cases, folder / "cases" / chunk, limit)
    (folder / "wanted.json").write_text(json.dumps({
        "write_for": asked, "criteria": criteria, "each": given.writer.each, "most": most, "case_kb": limit.case_kb},
        indent=1) + "\n")
    return {"shape": shape, "spec_hash": spec_hash}, there, handed


def _open(ctx: Context, folder: Path) -> None:
    meter = implement._meter(ctx)

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "writer"})
        if meter is not None:
            meter.beat(name, ctx.run_key)

    image = ctx.services.sandboxes.reader_image(ctx.lane)
    try:
        ctx.session = ctx.services.sandboxes.open_writer(
            spec=folder / "spec", cases=folder / "cases", shape=folder / "case.schema.json",
            wanted=folder / "wanted.json", credential=ctx.lane.credential, on_start=named, image=image,
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise Fault("meter_unreachable", "the meter did not answer when the writer's sandbox was named") from None
    except SandboxError as exc:
        raise Fault("sandbox_failed", faults.whole(exc)) from None


def _work(ctx: Context, folder: Path, out: _Out, most: int, handed: int) -> tuple[dict, float, str | None]:
    """Run the writer and take out what it wrote. Returns its closing line, its cost, and what ended it early."""
    setting = ctx.lane.agree.writer
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": STAGE, "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage=STAGE)
    argv = worker.command(crossing.writer_prompt(), model=setting.model, web_search=False, cache=ctx.lane.cache,
                          tools=worker.READER_TOOLS,
                          max_turns=TURNS + TURNS_A_CASE * most + agreement_files.extra_turns(handed))
    ctx.stage_searches = lambda: spend.searches
    try:
        ran, answered = implement._work(ctx, argv, reader, spend, limit_usd=setting.usd, saving=out)
    except Fault as fault:
        if fault.kind != "over_budget" or not out.files:
            raise
        # It reached its cap. What it had written by then was taken out, and is used.
        cost = max(float(ctx.stage_cost()), ctx.metered or 0.0)
        return {"trajectory": str(trajectory), "tool_calls": reader.tool_calls}, cost, "budget"
    (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
    if kind := reader.fault():
        if reader.denied:
            advice = f"; {meter_client.STOPPED}" if kind == "meter_fault" else ""
            raise Fault(kind, f"refused at the gateway: {reader.reason}{advice}", ended_by="denied")
        raise Fault(kind, "reported by the writer's own output")
    if reader.result is not None and reader.unanswered() and not reader.turned_down():
        raise Fault("model_unreachable", f"the writer ran, but {faults.UNREACHABLE}")
    if reader.dropped() and not ran.timed_out:
        raise Fault("connection_lost", "the writer's own output shows its last model call could not reach the model",
                    ended_by="connection")
    if reader.result is None and not ran.timed_out:
        raise Fault(implement._gone(ctx), f"the writer ended with exit status {ran.exit_code} and no result")
    try:
        out.all()
    except openshell.OverLimit:
        pass   # said below, as a writer that gave no list
    except SandboxError:
        if ctx.session.state():
            raise Fault("worker_lost", "the writer's sandbox stopped being Ready while its cases were taken "
                                       "out") from None
    if out.lines is None and reader.turned_down():
        raise Fault("model_refused", "the model declined to write test cases for this specification")
    result = reader.result or {}
    total = result.get("total_cost_usd")
    cost = (float(total) if isinstance(total, (int, float)) and not isinstance(total, bool)
            and not ran.timed_out else implement.counted(ctx, spend, answered))
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    return ({"trajectory": str(trajectory), "exit": ran.exit_code,
             "turns": implement._whole(result.get("num_turns")), "tool_calls": reader.tool_calls,
             "output_tokens": implement._whole(usage.get("output_tokens")) or 0},
            max(cost, ctx.metered or 0.0), "time" if ran.timed_out else None)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    given = ctx.lane.agree
    folder = ctx.stage_dir()
    ctx.drop_session()
    try:
        criteria = list(tickets.standing(given.scenarios.holdouts).judged())
    except tickets.TicketError as exc:
        raise Fault("misconfigured", str(exc)) from None
    asked = due(given)[:max(MOST // (2 * given.writer.each), 1)]   # the rest are another writer's
    if not asked:
        raise Fault("misconfigured", "no criterion needs more cases now; run the lane again")
    most = 2 * given.writer.each * len(asked)
    handed_over, there, handed = _given(ctx, folder, asked, criteria, most)
    _open(ctx, folder)
    out = _Out(ctx.session, folder, agreement_files.limits(given), most)
    began = time.monotonic()
    try:
        worked, cost, ended = _work(ctx, folder, out, most, handed)
        for path in [folder / "written.jsonl", *(each for each in out.files.values() if isinstance(each, Path))]:
            if path.is_file() and _holds_credential(ctx, path.read_bytes()):
                shutil.rmtree(folder / "taken", ignore_errors=True)
                (folder / "written.jsonl").unlink(missing_ok=True)
                raise Fault("secret_in_repo", "what the writer wrote holds the credential; none of it was kept")
    finally:
        ctx.drop_session()
    try:
        taken = _sorted_out(out, there, set(criteria), handed_over["shape"], most)
    except (RuntimeError, OSError, EOFError) as exc:
        raise Fault("misconfigured", f"the cases could not be checked against their shape: {type(exc).__name__}") from None
    if not taken.listed or (taken.dropped and not taken.new and not taken.old):
        raise Fault("writer_failed", "the writer gave no case that can be used" + _dropped(taken.dropped),
                    ended_by="no_cases")
    if implement.spec_hash(given.spec) != handed_over["spec_hash"]:
        raise Fault("misconfigured", "the specification changed while cases were written from it; run the lane again")
    chunks = _keep(ctx, given, taken, asked, handed_over["spec_hash"])
    found = counts(given)
    return "written", {"model": given.writer.model, "asked": asked, "written": len(taken.new), "chunks": chunks,
                       "cases": len(_there(given)),
                       "counts": found, "few": [name for name, each in found.items() if each["cases"] < given.writer.each],
                       "each": given.writer.each, "dropped": taken.dropped, "spec_hash": handed_over["spec_hash"],
                       **worked, "cost_usd": round(cost, 6), "took_s": round(time.monotonic() - began, 1),
                       **({"ended_by": ended} if ended else {})}


def _holds_credential(ctx: Context, data: bytes) -> bool:
    """As it was written, or spelt with JSON's escapes."""
    forms = [data]
    for line in data.splitlines() + [data]:
        try:
            forms.append(json.dumps(json.loads(line), ensure_ascii=False).encode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            continue
    return any(ctx.session.redact(each) != each for each in forms)


def _dropped(dropped: dict[str, int]) -> str:
    return "" if not dropped else f" ({', '.join(f'{count} {why}' for why, count in sorted(dropped.items()))})"


def lines(output: dict) -> list[str]:
    """What the owner is told of a writer: how many cases it wrote, how many each criterion has now, and which have
    too few. Never a case."""
    found = output.get("counts") if isinstance(output.get("counts"), dict) else {}
    few = output.get("few") if isinstance(output.get("few"), list) else []
    chunks = output.get("chunks") if isinstance(output.get("chunks"), list) else []
    said = [f"cases written: {output.get('written')}" + (f", in {', '.join(map(str, chunks))}" if chunks else "")]
    if found:
        said.append(f"what the lane's {output.get('cases', '?')} cases try, by the writers' own word; one may try several:")
    for name, each in found.items():
        if isinstance(each, dict):
            said.append(f"  {name}: {each.get('cases')} case{'s' if each.get('cases') != 1 else ''}, {each.get('at_limit')} at a limit"
                        + (f"   too few: the lane asks for {output.get('each')}" if name in few else ""))
    dropped = output.get("dropped") if isinstance(output.get("dropped"), dict) else {}
    said.append(f"not used: {sum(dropped.values()) or 'none'}{_dropped(dropped)}")
    if output.get("ended_by") == "budget":
        said.append("the writer reached its limit, writer.usd; what it had written by then was kept")
    elif output.get("ended_by") == "time":
        said.append("the writer ran out of time, stage_minutes; what it had written by then was kept")
    return said
