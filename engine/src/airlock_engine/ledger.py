"""The record of every run: a SQLite file that is only ever added to, and a hash chain that shows a later change.

Every row added to `runs` or `events` adds one link to `chain`: the sha256 of the previous link's hash and the row.
verify() walks the links and names the first row that was changed, removed or added by other means. A chain cannot
show that it was itself made again whole, or that its newest links were cut off with their rows: that is what the
copies of a link's hash kept elsewhere are for (every notification, an export; `airlock check --head`)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs   (run_id TEXT PRIMARY KEY, ticket TEXT NOT NULL, lane TEXT NOT NULL,
                                   graph_hash TEXT NOT NULL, created_at TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS events (run_id TEXT NOT NULL, seq INTEGER NOT NULL, at TEXT NOT NULL,
                                   kind TEXT NOT NULL, body TEXT NOT NULL,
                                   PRIMARY KEY (run_id, seq)) STRICT;
"""
# seq is 0 for a run's own row. The first link of a ledger older than the chain covers every row there was: its run_id
# is the time the chain was started, and its seq how many rows it covers.
CHAIN = "CREATE TABLE chain (n INTEGER PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL, hash TEXT NOT NULL) STRICT"
CHAINED = 1   # the file's user_version once it has a chain, so that a chain taken out is not mistaken for an old ledger
START = "airlock ledger chain 1"   # what the first link's hash is made from, in place of a link before it
RUN_ROW = "run_id, ticket, lane, graph_hash, created_at"
EVENT_ROW = "run_id, seq, at, kind, body"


@dataclass(frozen=True)
class Event:
    seq: int
    at: str
    kind: str
    body: dict
    link: str | None = field(default=None, compare=False)   # its link's hash in the chain, when it was asked for


@dataclass(frozen=True)
class Run:
    run_id: str
    ticket: str
    lane: str
    graph_hash: str
    created_at: str


@dataclass(frozen=True)
class Chain:
    """What a walk of the chain found."""
    links: int                 # how many links there are, or up to the break
    head: str | None           # the last sound link's hash
    problem: str | None        # the first break, in plain words; None when there is none
    present: bool = True       # False for a ledger made before the chain, not yet opened for writing since
    since: str | None = None   # when the chain was started, for a ledger that is older than its chain
    older: int = 0             # how many rows the first link covers for such a ledger

    @property
    def intact(self) -> bool:
        return self.present and self.problem is None


def _row(names: str, values: tuple) -> dict:
    return dict(zip(names.split(", "), values, strict=True))


def _link(before: str, row: dict) -> str:
    """A link's hash: of the hash before it and the row as canonical JSON (an event's body as the text it is kept as)."""
    data = json.dumps(row, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(f"{before}\n{data}".encode()).hexdigest()


def _named(run_id: str, seq: int) -> str:
    return f"run {run_id}" if seq == 0 else f"event {seq} of {run_id}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Ledger:
    """Runs and their events. Events are only ever added; status and totals are worked out by reading them."""

    def __init__(self, path: Path, *, readonly: bool = False, now: Callable[[], datetime] = _utc_now) -> None:
        self._now = now
        # A notification tried again writes from a thread of its own (notify.py), and so does each stage that works
        # beside another (runner.py): one use of the connection at a time.
        self._lock = threading.RLock()
        if readonly:
            self._db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None, check_same_thread=False)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            # Write-ahead mode: a reader never blocks the runner.
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript(SCHEMA)
            self._start_chain()
        self._db.execute("PRAGMA busy_timeout=5000")

    def _stamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    @contextmanager
    def _transaction(self, begin: str = "BEGIN IMMEDIATE") -> Iterator[None]:
        with self._lock:
            self._db.execute(begin)
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _has_chain(self) -> bool:
        return self._db.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'chain'"
                                ).fetchone() is not None

    def _was_chained(self) -> bool:
        return self._db.execute("PRAGMA user_version").fetchone()[0] >= CHAINED

    def _start_chain(self) -> None:
        """Give a ledger its chain, once. The rows of a ledger made before the chain are all covered by its first
        link. A chain that was there and is gone is never made again: verify() reports it."""
        if self._has_chain() or self._was_chained():
            return
        with self._transaction():
            if self._has_chain():
                return   # another process was first
            self._db.execute(CHAIN)
            self._db.execute(f"PRAGMA user_version={CHAINED}")
            runs, events = self._older()
            if runs or events:
                since = self._stamp()
                self._db.execute("INSERT INTO chain VALUES (1, ?, ?, ?)",
                                 (since, len(runs) + len(events), self._first(since, runs, events)))

    def _older(self) -> tuple[list[dict], list[dict]]:
        """The rows no link names, bar the first: for a ledger older than its chain, the ones that link covers."""
        unnamed = "NOT EXISTS (SELECT 1 FROM named WHERE named.run_id = {0}.run_id AND named.seq = {1})"
        named = "WITH named AS MATERIALIZED (SELECT run_id, seq FROM chain) "
        runs = self._db.execute(f"{named}SELECT {RUN_ROW} FROM runs WHERE {unnamed.format('runs', 0)} ORDER BY run_id")
        events = self._db.execute(f"{named}SELECT {EVENT_ROW} FROM events WHERE {unnamed.format('events', 'events.seq')} "
                                  "ORDER BY run_id, seq")
        return [_row(RUN_ROW, each) for each in runs], [_row(EVENT_ROW, each) for each in events]

    @staticmethod
    def _first(since: str, runs: list[dict], events: list[dict]) -> str:
        return _link(START, {"since": since, "runs": runs, "events": events})

    def _add_link(self, run_id: str, seq: int, row: dict) -> None:
        """The new row's link, in the row's own transaction."""
        n, before = self._db.execute("SELECT n, hash FROM chain ORDER BY n DESC LIMIT 1").fetchone() or (0, START)
        self._db.execute("INSERT INTO chain VALUES (?, ?, ?, ?)", (n + 1, run_id, seq, _link(before, row)))

    def new_run(self, ticket: str, lane: str, graph_hash: str,
                taken: Callable[[str], bool] | None = None) -> str:
        """A new run of the ticket, numbered after its runs in this ledger, and after any id `taken` says is in use
        outside it (an agreement lane's answers folder can hold runs from another ledger). Such an id leaves a gap in
        the numbers, so the count alone can give one that this ledger already holds: those are passed over too."""
        with self._transaction():
            (count,) = self._db.execute("SELECT COUNT(*) FROM runs WHERE ticket = ?", (ticket,)).fetchone()
            number = count + 1
            while self._holds(f"{ticket}-{number}") or (taken is not None and taken(f"{ticket}-{number}")):
                number += 1
            run_id = f"{ticket}-{number}"
            values = (run_id, ticket, lane, graph_hash, self._stamp())
            self._db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", values)
            self._add_link(run_id, 0, _row(RUN_ROW, values))
        return run_id

    def _holds(self, run_id: str) -> bool:
        return self._db.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is not None

    def next_seq(self, run_id: str) -> int:
        with self._lock:
            (last,) = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE run_id = ?",
                                       (run_id,)).fetchone()
        return last + 1

    def add(self, run_id: str, kind: str, body: dict) -> int:
        with self._transaction():
            seq = self.next_seq(run_id)
            values = (run_id, seq, self._stamp(), kind, json.dumps(body, ensure_ascii=False))
            self._db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)", values)
            self._add_link(run_id, seq, _row(EVENT_ROW, values))
        return seq

    def link(self, run_id: str, seq: int) -> str | None:
        """The hash of the event's link, or None in a ledger with no link for it."""
        with self._lock:
            if not self._has_chain():
                return None
            row = self._db.execute("SELECT hash FROM chain WHERE run_id = ? AND seq = ? ORDER BY n DESC LIMIT 1",
                                   (run_id, seq)).fetchone()
        return row[0] if row else None

    def verify(self, known: Chain | None = None) -> Chain:
        """Walk the chain and work every hash out again; the first break is named in plain words. With `known`, an
        earlier intact answer for this ledger, only the links added since are walked: a row changed under an older
        link is then not seen."""
        with self._transaction("BEGIN"):   # one view of the three tables, however much is added meanwhile
            if not self._has_chain():
                return Chain(0, None, "its chain was removed" if self._was_chained() else None,
                             present=self._was_chained())
            return self._walk(known)

    def _walk(self, known: Chain | None) -> Chain:
        found = Chain(0, None, None)
        if known is not None and known.intact and known.links and self._db.execute(
                "SELECT 1 FROM chain WHERE n = ? AND hash = ?", (known.links, known.head)).fetchone():
            found = known
        links, head, since, older = found.links, found.head or START, found.since, found.older

        def ended(problem: str | None) -> Chain:
            return Chain(links, head if links else None, problem, since=since, older=older)

        rows = self._db.execute(
            "SELECT c.n, c.run_id, c.seq, c.hash, r.run_id, r.ticket, r.lane, r.graph_hash, r.created_at, "
            "e.run_id, e.seq, e.at, e.kind, e.body FROM chain c "
            "LEFT JOIN runs r ON c.seq = 0 AND r.run_id = c.run_id "
            "LEFT JOIN events e ON c.seq > 0 AND e.run_id = c.run_id AND e.seq = c.seq "
            "WHERE c.n > ? ORDER BY c.n", (links,))
        for n, run_id, seq, kept, *columns in rows:
            if n != links + 1:
                return ended(f"link {links + 1} of the chain is missing")
            run, event = tuple(columns[:5]), tuple(columns[5:])
            if n == 1 and seq > 0:   # a fresh ledger's first link is a run's own row, whose seq is 0
                runs, events = self._older()
                if self._first(run_id, runs, events) != kept:
                    return ended(f"a row from before the chain was started ({run_id}) was changed, removed or added")
                since, older = run_id, seq
            else:
                row = _row(RUN_ROW, run) if seq == 0 else _row(EVENT_ROW, event)
                if row["run_id"] is None:
                    return ended(f"{_named(run_id, seq)} is missing")
                if _link(head, row) != kept:
                    return ended(f"{_named(run_id, seq)} was changed")
            links, head = n, kept
        return ended(self._unlinked(links, older))

    def _unlinked(self, links: int, older: int) -> str | None:
        """A row that was added with no link, on a chain whose links are all sound."""
        (rows,) = self._db.execute("SELECT (SELECT COUNT(*) FROM runs) + (SELECT COUNT(*) FROM events)").fetchone()
        if rows == (links - 1 + older if older else links):
            return None
        # With older rows the first link's hash covers every row that no link names, so one more is found there on a
        # whole walk. Here the rows are too many by the count alone.
        runs, events = self._older()
        if older or not (runs or events):
            return "a row was added with no link in the chain"
        run_id, seq = (runs[0]["run_id"], 0) if runs else (events[0]["run_id"], events[0]["seq"])
        return f"{_named(run_id, seq)} is not in the chain"

    def find(self, head: str) -> tuple[int, str, int] | None:
        """Where a link with this hash is: its number, its run id and its seq; None when there is none."""
        with self._lock:
            if not self._has_chain():
                return None
            return self._db.execute("SELECT n, run_id, seq FROM chain WHERE hash = ?", (head,)).fetchone()

    def events(self, run_id: str, after: int = 0) -> list[Event]:
        with self._lock:
            rows = self._db.execute("SELECT seq, at, kind, body FROM events WHERE run_id = ? AND seq > ? ORDER BY seq",
                                    (run_id, after)).fetchall()
        return [Event(seq, at, kind, json.loads(body)) for seq, at, kind, body in rows]

    def runs(self) -> list[Run]:
        with self._lock:
            return [Run(*row) for row in self._db.execute("SELECT * FROM runs ORDER BY created_at, rowid")]

    def run(self, run_id: str) -> Run | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return Run(*row) if row else None

    def close(self) -> None:
        self._db.close()


def broken(path: Path) -> str | None:
    """Why nothing may start on this ledger, or None: later runs would be held to a changed record."""
    if not path.is_file():
        return None
    ledger = Ledger(path, readonly=True)
    try:
        problem = ledger.verify().problem
    finally:
        ledger.close()
    if problem is None:
        return None
    return (f"the ledger's chain is broken: {problem}; nothing starts until {path.parent} is moved aside, which "
            "starts a fresh ledger (docs/operating.md, \"When the ledger's chain is broken\")")
