"""`airlock export`: a run's whole story in one file, as JSON or as the replay page with the JSON inside it.

Every field is decided in view.py; this module only reads the run's own files for it, through limits, and writes
the one file it is told to. It opens the ledger for reading only and writes nothing under `.airlock/`. Before the
file is written it is scanned for the lane's credential, as a worker's output is, and withheld on a hit."""
from __future__ import annotations

import json
import os
from pathlib import Path

from airlock_sandbox import guard

from . import control, forge, gitio, graph, lanes, sandboxes, tickets, view, watch
from .faults import Fault
from .ledger import Ledger, Run
from .stages import deliver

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
                made = watch.action(obj) if isinstance(obj, dict) else None
                if made is not None:
                    found.append(made)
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


def build(config: lanes.Config, ledger: Ledger, run: Run) -> dict:
    """The run's export, from its events and its own files."""
    events = ledger.events(run.run_id)
    folder = control.home(config) / "runs" / run.run_id
    lane = config.lanes.get(run.lane) or config.joint.get(run.lane) or config.agree.get(run.lane)
    agreeing = config.agree.get(run.lane)
    title = body = None
    ticket_lane = config.lanes.get(run.lane)
    if ticket_lane is not None:
        try:
            for path in tickets.load_all(ticket_lane.tickets):
                ticket = tickets.load(path)
                if ticket.id == run.ticket:
                    title, body = ticket.title, ticket.body
                    break
        except (tickets.TicketError, OSError):
            pass
    nodes = None
    if ticket_lane is not None and config.graph_hash(run.lane) == run.graph_hash:
        try:
            nodes = graph.parse(config.graphs[ticket_lane.graph])
        except (graph.GraphError, KeyError):
            nodes = None
    if agreeing is not None and config.agree_hash(run.lane) == run.graph_hash:
        from . import agreement   # the agreement lane's fixed graph, as its runner walks it
        nodes = agreement.graph(len(agreeing.agree.readers))
    repo = getattr(lane, "repo", None)
    made_forge = None
    if repo is not None:
        try:
            made_forge = forge.for_repo(repo)
        except Fault:
            made_forge = None
    starts = {each.seq: each.body.get("trajectory") for each in events if each.kind == "stage_started"}
    summaries = {each.seq: each.body for each in events if each.kind == "stage_started"}
    feedback_files = {each.body.get("round"): each.body.get("file") for each in events if each.kind == "feedback"}

    def summary(seq: int) -> str | None:
        return _read_text(_within(folder / f"stage-{seq}", "summary.md")) if seq in summaries else None

    def vouched(url: str) -> bool:
        try:
            return made_forge is not None and bool(made_forge.pipeline_address(repo.name, url))
        except Exception:
            return False

    def vouched_pull(url: str) -> bool:
        try:
            return made_forge is not None and bool(made_forge.pull_address(repo.name, url))
        except Exception:
            return False

    try:
        size = _size(events, ticket_lane)
    except (OSError, ValueError):
        size = None
    if agreeing is not None:   # a reader's trajectory and summary can hold cases and answers: they are not read
        sources = view.Sources(feedback=lambda round_: _read_text(_within(folder, feedback_files.get(round_))))
        return view.export(run, events, title=None, body=None, forge=None, graph=nodes, sources=sources,
                           agreement=True)
    sources = view.Sources(actions=lambda seq: _actions(_within(folder, starts.get(seq))), summary=summary,
                           feedback=lambda round_: _read_text(_within(folder, feedback_files.get(round_))),
                           vouched=vouched, vouched_pull=vouched_pull, size=size)
    return view.export(run, events, title=title, body=body, forge=getattr(repo, "forge", None), graph=nodes,
                       sources=sources)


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


def _strings(value: object) -> list[str]:
    """Every string in the export, as it is before JSON or the page escapes it."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, each in value.items() for text in (*_strings(key), *_strings(each))]
    if isinstance(value, list):
        return [text for each in value for text in _strings(each)]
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
    if secret and (guard.redact(data, secret) != data or secret in "\n".join(_strings(made))):
        raise ExportError("the export holds the lane's credential, so it was withheld; nothing was written")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    handle = os.open(out, flags, 0o644)
    with os.fdopen(handle, "wb") as file:
        file.write(data)
    return out
