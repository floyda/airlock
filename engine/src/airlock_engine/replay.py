"""`airlock export`: a run's whole story in one file, as JSON or as the replay page with the JSON inside it.

Every field is decided in view.py; this module only reads the run's own files for it, through limits, and writes
the one file it is told to. It opens the ledger for reading only and writes nothing under `.airlock/`. Before the
file is written it is scanned for the lane's credential, as a worker's output is, and withheld on a hit."""
from __future__ import annotations

import bisect
import json
import os
from pathlib import Path

from airlock_sandbox import guard

from . import control, forge, gitio, graph, lanes, sandboxes, specs, tickets, view, watch
from .faults import Fault
from .ledger import Chain, Ledger, Run
from .stages import deliver, write_cases

PAGE = Path(__file__).parent / "viewer" / "index.html"
SLOT = '<script type="application/json" id="run">null</script>'
MAX_ACTIONS = 2_000      # the most of one worker stage's actions kept: the first and the last half of it
MAX_TEXT = 64 * 1024     # the most of a summary or a feedback file read


class ExportError(Exception):
    """Why nothing was written: one plain line."""


def _within(folder: Path, name: object) -> Path | None:
    """A file the ledger names inside the run's folder, or None for a name that would lead anywhere else."""
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    path = folder / name
    return path if path.is_file() and not path.is_symlink() else None


def _read_text(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        with path.open("rb") as handle:
            return handle.read(MAX_TEXT).decode("utf-8", errors="replace")
    except OSError:
        return None


def _actions(path: Path | None) -> list[watch.Action]:
    """What a worker did, from its trajectory, read a line at a time; a line too long or not JSON is skipped."""
    if path is None:
        return []
    found: list[watch.Action] = []
    try:
        with path.open("rb") as handle:
            for raw in handle:
                if len(raw) > watch.MAX_LINE:
                    continue
                try:
                    obj = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if isinstance(obj, dict):
                    found.extend(watch.actions(obj))
    except OSError:
        return found
    if len(found) > MAX_ACTIONS:
        half = MAX_ACTIONS // 2
        found = found[:half] + [watch.Action(None, "skipped", f"{len(found) - MAX_ACTIONS} actions left out")] + found[-half:]
    return found


def _size(events, lane) -> str | None:
    """The pull request's size line, counted again from the host's own clone; None when it cannot be."""
    prepared = next((each.body.get("output") for each in events if each.kind == "stage_finished"
                     and each.body.get("stage") == "prepare"), None)
    pushed = [each.body["output"].get("after") for each in events if each.kind == "stage_finished"
              and each.body.get("stage") == "collect" and isinstance(each.body.get("output"), dict)
              and each.body["output"].get("pushed")]
    if not isinstance(prepared, dict) or not pushed or lane is None:
        return None
    clone, base, tip = prepared.get("clone"), prepared.get("base_commit"), pushed[-1]
    if not all(isinstance(each, str) for each in (clone, base, tip)) or not Path(clone).is_dir():
        return None
    size = gitio.change_size(Path(clone), base, tip)
    return deliver.size_line(size, getattr(lane, "review", None)) if size is not None else None


def _out_problem(out: Path, config: lanes.Config) -> str | None:
    """Why the export may not be written there: never over a file, and never among the run records, the hidden
    tests, a tickets folder, a spec folder or a credential's folder."""
    if out.exists() or out.is_symlink():
        return f"{out} is already there; name a new file"
    folder = out.parent
    if lanes.inside(folder, control.home(config)):
        return f"{out} is inside airlock's own run records ({control.home(config)})"
    every = (*config.lanes.values(), *config.joint.values())
    if any(lanes.inside(folder, each.holdouts) for each in every):
        return f"{out} is inside the hidden tests"
    if any(lanes.inside(folder, each.tickets) for each in config.lanes.values()):
        return f"{out} is inside a tickets folder"
    if any(lanes.inside(folder, each.spec) for each in config.lanes.values()) or \
            any(lanes.inside(folder, each.agree.spec) for each in config.agree.values()):
        return f"{out} is inside a spec folder, which every worker is handed"
    if any(lanes.inside(folder, place) for each in config.agree.values()
           for place in (each.agree.cases, each.agree.answers)):
        return f"{out} is inside an agreement lane's cases or answers"
    if any(lanes.inside(folder, each.parent) for each in lanes.credential_files(config)):
        return f"{out} is in a credential file's folder"
    return None


class _Trail:
    """One worker stage's trajectory, read a piece at a time as it grows, as watch.Follower reads one."""

    def __init__(self, folder: Path, name: object, stage: object) -> None:
        self._folder, self._name, self.stage = folder, name, stage
        self.actions: list[watch.Action] = []
        self._offset, self._partial, self._skipping = 0, b"", False
        self.behind = False
        self.ended = False      # the stage has finished, or the run has closed: nothing more will be written
        self.complete = False   # ended, and read to its end

    def read(self, room: int | None, ended: bool) -> int:
        """Read what is new, at most room bytes (all of it when room is None). ended: nothing more will be written,
        so a last line without its newline is whole. Returns how many bytes were read."""
        path = _within(self._folder, self._name)
        if path is None:
            self.complete = ended
            return 0
        try:
            with path.open("rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                if size < self._offset:        # not the file it was: nothing more is taken from it
                    self.behind, self.complete = False, ended
                    return 0
                handle.seek(self._offset)
                data = handle.read(-1 if room is None else max(room, 0))
        except OSError:
            return 0
        self._offset += len(data)
        self.behind = self._offset < size
        *whole, partial = (self._partial + data).split(b"\n")
        if ended and not self.behind:
            whole, partial = [*whole, partial], b""
            self.complete = True
        for raw in whole:
            skipped, self._skipping = self._skipping or len(raw) > watch.MAX_LINE, False
            if skipped or not raw:
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, dict):
                self.actions.extend(watch.actions(obj))
        if self._skipping or len(partial) > watch.MAX_LINE:
            partial, self._skipping = b"", True
        self._partial = partial
        return len(data)


class Reader:
    """A run as its export tells it, worked out once (the ticket, the graph, the forge's vouching) and read again as
    the run goes: export() gives the whole of it, and items_after() what is new since a place, reading no more of a
    trajectory each time than it is given room for. It opens nothing for writing."""

    def __init__(self, config: lanes.Config, ledger: Ledger, run: Run, *, titles: dict | None = None,
                 chain: Chain | None = None) -> None:
        self._config, self._ledger, self._run = config, ledger, run
        self._chain = chain              # what a walk of the ledger's chain found, for the export to say
        self._folder = control.home(config) / "runs" / run.run_id
        lane = config.lanes.get(run.lane) or config.joint.get(run.lane) or config.agree.get(run.lane)
        self._agreeing = config.agree.get(run.lane)
        self._title = self._body = None
        self._ticket_lane = config.lanes.get(run.lane)
        if self._ticket_lane is not None:
            # titles, when given, keeps each tickets folder's titles and bodies for the next Reader to ask.
            known = titles.get(self._ticket_lane.tickets) if titles is not None else None
            if known is None:
                known = {}
                try:
                    for path in tickets.load_all(self._ticket_lane.tickets):
                        ticket = tickets.load(path)
                        known.setdefault(ticket.id, (ticket.title, ticket.body))
                except (tickets.TicketError, OSError):
                    pass
                if titles is not None:
                    titles[self._ticket_lane.tickets] = known
            self._title, self._body = known.get(run.ticket, (None, None))
        self._nodes = None
        if self._ticket_lane is not None and config.graph_hash(run.lane) == run.graph_hash:
            try:
                self._nodes = specs.placed(graph.parse(config.graphs[self._ticket_lane.graph]), self._ticket_lane)
            except (graph.GraphError, KeyError):
                self._nodes = None
        if self._agreeing is not None and run.ticket == write_cases.TICKET:
            self._nodes = write_cases.graph()
        elif self._agreeing is not None and config.agree_hash(run.lane) == run.graph_hash:
            from . import agreement   # the agreement lane's fixed graph, as its runner walks it
            agree = self._agreeing.agree
            self._nodes = agreement.graph(len(agree.readers), agree.scenarios is not None, agree.explain is not None,
                                          agree.recheck is not None, agree.judge, agree.relook is not None)
        self._repo = getattr(lane, "repo", None)
        self._forge = None
        if self._repo is not None:
            try:
                self._forge = forge.for_repo(self._repo)
            except Fault:
                self._forge = None
        self._events: list = []
        self._trails: dict[int, _Trail] = {}
        self._summaries: dict[int, str] = {}
        self._feedback: dict[int, str] = {}
        self._size: str | None = None
        self.behind = False
        self._kept: list = []            # the placed items of every event before _kept_to, which can change no more
        self._kept_to = 0                # the seq of the latest worker stage's start, once its items are kept

    def _vouched(self, url: str) -> bool:
        try:
            return self._forge is not None and bool(self._forge.pipeline_address(self._repo.name, url))
        except Exception:
            return False

    def _vouched_pull(self, url: str) -> bool:
        try:
            return self._forge is not None and bool(self._forge.pull_address(self._repo.name, url))
        except Exception:
            return False

    def _sources(self, events: list, actions, size: str | None) -> view.Sources:
        feedback_files = {each.body.get("round"): each.body.get("file") for each in events
                          if each.kind == "feedback" and isinstance(each.body.get("file"), str)}

        def feedback(round_: int) -> str | None:
            if round_ not in self._feedback:
                text = _read_text(_within(self._folder, feedback_files.get(round_)))
                if text is None:
                    return None
                self._feedback[round_] = text
            return self._feedback[round_]

        if self._agreeing is not None:   # a reader's trajectory and summary can hold cases and answers: not read
            return view.Sources(feedback=feedback)
        started = {each.seq for each in events if each.kind == "stage_started"}

        def summary(seq: int) -> str | None:
            if seq not in started:
                return None
            if seq not in self._summaries:
                text = _read_text(_within(self._folder / f"stage-{seq}", "summary.md"))
                if text is None:
                    return None
                self._summaries[seq] = text
            return self._summaries[seq]

        return view.Sources(actions=actions, summary=summary, feedback=feedback, vouched=self._vouched,
                            vouched_pull=self._vouched_pull, size=size)

    def _export(self, events: list, sources: view.Sources) -> dict:
        if self._agreeing is not None:
            return view.export(self._run, events, title=None, body=None, forge=None, graph=self._nodes,
                               sources=sources, agreement=True, chain=self._chain, lane=self._agreeing)
        return view.export(self._run, events, title=self._title, body=self._body,
                           forge=getattr(self._repo, "forge", None), graph=self._nodes, sources=sources,
                           chain=self._chain, lane=self._ticket_lane)

    def _sized(self, events: list) -> str | None:
        try:
            return _size(events, self._ticket_lane)
        except (OSError, ValueError):
            return None

    def export(self) -> dict:
        """The run's whole export, from its events and its own files as they are now."""
        events = self._ledger.events(self._run.run_id)
        starts = {each.seq: each.body.get("trajectory") for each in events if each.kind == "stage_started"}
        sources = self._sources(events, lambda seq: _actions(_within(self._folder, starts.get(seq))),
                                self._sized(events))
        return self._export(events, sources)

    def row(self, *, running: bool) -> dict:
        """The run as the first screen lists it: read from its events alone, with no worker's file read."""
        events = self._ledger.events(self._run.run_id)
        made = self._export(events, view.Sources(vouched=self._vouched, vouched_pull=self._vouched_pull))
        run = made["run"]
        stage = next((each["stage"] for each in reversed(made["items"]) if each["kind"] in ("stage_started",
                                                                                           "stage_finished")), None)
        return {"id": run["id"], "ticket": run["ticket"], "title": run["title"], "lane": run["lane"],
                "state": run["result"] or ("running" if running else "stopped"), "stage": stage,
                "cost_usd": made["totals"]["cost_usd"], "pull_request": run["pull_request"],
                "started": self._run.created_at, "running": running, "kind": run["kind"], "judged": run["judged"]}

    @property
    def closed(self) -> bool:
        """The latest event read is the run's close."""
        return bool(self._events) and self._events[-1].kind == "run_closed"

    def _read(self, room: int | None) -> int | None:
        """Read the ledger's new events and what is new in each trajectory not yet read to its end, at most room
        bytes. Returns the seq of the first worker stage not yet read to its end, or None."""
        last = self._events[-1].seq if self._events else 0
        new = self._ledger.events(self._run.run_id, after=last)
        self._events += new
        closed = self.closed
        for each in new:
            if self._agreeing is None and each.kind == "stage_started" and each.body.get("trajectory"):
                self._trails[each.seq] = _Trail(self._folder, each.body.get("trajectory"), each.body.get("stage"))
            elif each.kind == "stage_finished":
                for seq, trail in self._trails.items():
                    if seq < each.seq and trail.stage == each.body.get("stage"):
                        trail.ended = True
        self.behind, cut = False, None
        for seq, trail in self._trails.items():
            if trail.complete:
                continue
            trail.ended = trail.ended or closed
            room = None if room is None else room - trail.read(room, trail.ended)
            self.behind = self.behind or trail.behind
            if not trail.complete and cut is None:
                cut = seq
        return cut

    def items_after(self, after: int | view.Place, *, room: int | None = watch.MAX_CHUNK) -> list:
        """What is new past `after`, each with its place, as view.items_after gives it. Reads the ledger's new events
        and at most room bytes of trajectory; `behind` then says whether more is waiting.

        A worker stage's actions stand right after its start, before the stage's later events, as they do in an
        export. So until a worker stage is read to its end, nothing after its start is given: its actions come as
        they are read, and the events past it (a sandbox started, the stage's finish) come once they are all in."""
        cut = self._read(room)
        events = self._events if cut is None else [each for each in self._events if each.seq <= cut]
        closed = self.closed and cut is None and not self.behind
        if closed and self._size is None:
            self._size = self._sized(self._events) or ""
        sources = self._sources(events, lambda seq: list(self._trails[seq].actions) if seq in self._trails
                                else [], None)
        # Everything before the latest worker stage's start can change no more: it is built once and kept.
        starts = [seq for seq, trail in self._trails.items() if any(each.seq == seq for each in events)]
        latest = max(starts, default=0)
        if latest > self._kept_to:
            before = [each for each in events if each.seq < latest]
            self._kept = view.placed(view.items_of(before, sources, agreement=self._agreeing is not None))
            self._kept_to = latest
        rest = [each for each in events if each.seq >= self._kept_to]
        items = view.items_of(rest, sources, agreement=self._agreeing is not None, from_run=self._events)
        if closed and self._size:
            last = self._events[-1]
            items.append({"kind": "size", "seq": last.seq, "at": last.at, "text": view.plain_text(self._size, 400)})
        after = (after, 1 << 62) if isinstance(after, int) else after
        kept = self._kept[bisect.bisect_right(self._kept, after, key=lambda pair: pair[0]):]
        return kept + [(place, item) for place, item in view.placed(items) if place > after]


def build(config: lanes.Config, ledger: Ledger, run: Run) -> dict:
    """The run's export, from its events and its own files."""
    return Reader(config, ledger, run, chain=ledger.verify()).export()


def page(made: dict) -> str:
    """The replay page with the export inside it. Every <, > and & in the JSON is written as an escape, so nothing
    in it can end the script element or start another."""
    data = json.dumps(made, ensure_ascii=False, separators=(",", ":"))
    data = (data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    text = PAGE.read_text(encoding="utf-8")
    if text.count(SLOT) != 1:
        raise ExportError("the replay page in this airlock is damaged: its data slot is missing")
    return text.replace(SLOT, f'<script type="application/json" id="run">{data}</script>')


def strings(value: object) -> list[str]:
    """Every string in the export, as it is before JSON or the page escapes it."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, each in value.items() for text in (*strings(key), *strings(each))]
    if isinstance(value, list):
        return [text for each in value for text in strings(each)]
    return []


def _secret(config: lanes.Config, run: Run) -> str:
    lane = config.lanes.get(run.lane) or config.agree.get(run.lane)
    if lane is None or getattr(lane, "credential", None) is None:
        return ""
    try:
        return sandboxes.secret(lane.credential)
    except Fault:
        raise ExportError("the lane's credential could not be read to check the export for it; nothing was written") \
            from None


def write(config: lanes.Config, ledger: Ledger, run: Run, out: Path | None, *, html: bool) -> Path:
    """Write the run's export to out (default: the run id, beside where the command was run). Returns the path."""
    out = out if out is not None else Path(f"{run.run_id}.{'html' if html else 'json'}")
    if (why := _out_problem(out.absolute(), config)) is not None:
        raise ExportError(why)
    made = build(config, ledger, run)
    text = page(made) if html else json.dumps(made, ensure_ascii=False, indent=1) + "\n"
    data = text.encode("utf-8")
    secret = _secret(config, run)
    if secret and (guard.redact(data, secret) != data or secret in "\n".join(strings(made))):
        raise ExportError("the export holds the lane's credential, so it was withheld; nothing was written")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    handle = os.open(out, flags, 0o644)
    with os.fdopen(handle, "wb") as file:
        file.write(data)
    return out
