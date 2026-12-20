"""The record of every run: a SQLite file that is only ever added to."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs   (run_id TEXT PRIMARY KEY, ticket TEXT NOT NULL, lane TEXT NOT NULL,
                                   graph_hash TEXT NOT NULL, created_at TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS events (run_id TEXT NOT NULL, seq INTEGER NOT NULL, at TEXT NOT NULL,
                                   kind TEXT NOT NULL, body TEXT NOT NULL,
                                   PRIMARY KEY (run_id, seq)) STRICT;
"""


@dataclass(frozen=True)
class Event:
    seq: int
    at: str
    kind: str
    body: dict


@dataclass(frozen=True)
class Run:
    run_id: str
    ticket: str
    lane: str
    graph_hash: str
    created_at: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Ledger:
    """Runs and their events. Events are only ever added; status and totals are worked out by reading them."""

    def __init__(self, path: Path, *, readonly: bool = False, now: Callable[[], datetime] = _utc_now) -> None:
        self._now = now
        # A notification tried again writes from a thread of its own (notify.py): one transaction at a time.
        self._lock = threading.RLock()
        if readonly:
            self._db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None, check_same_thread=False)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            # Write-ahead mode: a reader never blocks the runner.
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
        self._db.execute("PRAGMA busy_timeout=5000")

    def _stamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def new_run(self, ticket: str, lane: str, graph_hash: str,
                taken: Callable[[str], bool] | None = None) -> str:
        """A new run of the ticket, numbered after its runs in this ledger, and after any id `taken` says is in use
        outside it (an agreement lane's answers folder can hold runs from another ledger)."""
        with self._lock:
            return self._new_run(ticket, lane, graph_hash, taken)

    def _new_run(self, ticket: str, lane: str, graph_hash: str, taken: Callable[[str], bool] | None) -> str:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            (count,) = self._db.execute("SELECT COUNT(*) FROM runs WHERE ticket = ?", (ticket,)).fetchone()
            number = count + 1
            while taken is not None and taken(f"{ticket}-{number}"):
                number += 1
            run_id = f"{ticket}-{number}"
            self._db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", (run_id, ticket, lane, graph_hash, self._stamp()))
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
        return run_id

    def next_seq(self, run_id: str) -> int:
        (last,) = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE run_id = ?", (run_id,)).fetchone()
        return last + 1

    def add(self, run_id: str, kind: str, body: dict) -> int:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                seq = self.next_seq(run_id)
                self._db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                                 (run_id, seq, self._stamp(), kind, json.dumps(body, ensure_ascii=False)))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return seq

    def events(self, run_id: str, after: int = 0) -> list[Event]:
        with self._lock:
            rows = self._db.execute("SELECT seq, at, kind, body FROM events WHERE run_id = ? AND seq > ? ORDER BY seq",
                                    (run_id, after)).fetchall()
        return [Event(seq, at, kind, json.loads(body)) for seq, at, kind, body in rows]

    def runs(self) -> list[Run]:
        return [Run(*row) for row in self._db.execute("SELECT * FROM runs ORDER BY created_at, rowid")]

    def run(self, run_id: str) -> Run | None:
        row = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return Run(*row) if row else None

    def close(self) -> None:
        self._db.close()
