"""`airlock serve`: every run of one or more lane files in a browser on this machine, and a run followed as it goes.

A small server from the standard library. It listens on 127.0.0.1 only and answers nothing to a request whose Host
is not 127.0.0.1 or localhost with its own port, so a page elsewhere cannot reach it through a renamed address. It
sends no CORS header, has no route that writes or takes a body, and serves no file from `.airlock/`: every answer is
made by view.py, through replay.Reader, from the ledger opened read-only. A run id is looked up in the ledger and
never joined to a path. Each answer is scanned for the lane's credential before it is sent, as an export is."""
from __future__ import annotations

import json
import re
import select
import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from airlock_sandbox import guard

from . import agreement_files, control, follow, lanes, lessons, person, replay, report, sandboxes, tickets, view
from .faults import Fault
from .ledger import Chain, Ledger, Run
from .meter import client

PORT = 8470
MODE = '<script type="application/json" id="mode">"replay"</script>'
LIVE = '<script type="application/json" id="mode">"live"</script>'
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
WITHHELD = "This answer holds a lane's credential, so it was withheld."
PLACE = re.compile(r"(0|[1-9][0-9]{0,17})(?:\.(0|[1-9][0-9]{0,8}))?")
POLL_S = 0.5          # how often a stream looks for what is new
KEEP_S = 15.0         # how often a quiet stream sends a comment line, so the connection stays open
WHOLE_S = 60.0        # how often a ledger's chain is walked whole again; between, only its new links are
BURN_S = 30.0         # how long the meter's word on how fast money goes is shown before it is asked again
STREAMS = 16          # the most streams open at once


def _stamp(path: Path) -> tuple[int, int] | None:
    """When a lane file last changed, and its size; None when it cannot be read."""
    try:
        held = path.stat()
    except OSError:
        return None
    return held.st_mtime_ns, held.st_size


class ServeError(Exception):
    """Why the server could not start: one plain line."""


@dataclass
class Site:
    """The lane files being shown. Lane files that share a folder share one ledger: each run is shown once, with the
    lane file that names its lane."""
    configs: list[lanes.Config]
    _secrets: dict[tuple[int, str], str] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _stamps: dict[int, tuple[int, int] | None] = field(default_factory=dict)
    _chains: dict[Path, tuple[int, float, Chain]] = field(default_factory=dict)   # each ledger's last walk
    _walking: threading.Lock = field(default_factory=threading.Lock)
    _burn: tuple[float, tuple[dict | None, dict | None]] | None = None   # when the meter was last asked, and what it said

    def __post_init__(self) -> None:
        self._stamps = {index: _stamp(config.path) for index, config in enumerate(self.configs)}

    def fresh(self) -> list[lanes.Config]:
        """The lane files as they are now: one that changed on disk since it was read is read again, so a lane added
        while the server runs is shown without a restart. One that no longer loads is kept as it was last read."""
        with self._lock:
            for index, config in enumerate(self.configs):
                now = _stamp(config.path)
                if now == self._stamps.get(index):
                    continue
                self._stamps[index] = now
                try:
                    self.configs[index] = lanes.load(config.path)
                except (lanes.LaneError, OSError):
                    continue
                self._secrets = {key: value for key, value in self._secrets.items() if key[0] != id(config)}
            return list(self.configs)

    def ledgers(self) -> list[tuple[Path, list[lanes.Config]]]:
        found: dict[Path, list[lanes.Config]] = {}
        for config in self.fresh():
            found.setdefault(control.home(config).resolve(), []).append(config)
        return list(found.items())

    @staticmethod
    def _owner(configs: list[lanes.Config], run: Run) -> lanes.Config | None:
        return next((each for each in configs if run.lane in each.lanes or run.lane in each.agree
                     or run.lane in each.joint), None)

    def open(self, run_id: str) -> tuple[lanes.Config, Ledger, Run] | None:
        """The run by that id, its lane file and its ledger (to be closed by the caller); the first lane file given
        wins when two ledgers hold the same id."""
        if not RUN_ID.fullmatch(run_id) or ".." in run_id:
            return None
        for home, configs in self.ledgers():
            path = home / "ledger.db"
            if not path.is_file():
                continue
            ledger = Ledger(path, readonly=True)
            run = ledger.run(run_id)
            config = self._owner(configs, run) if run is not None else None
            if config is not None:
                return config, ledger, run
            ledger.close()
        return None

    def rows(self) -> list[tuple[lanes.Config, Run, dict]]:
        """Every run of every lane file, as the first screen lists it."""
        made = []
        for home, configs in self.ledgers():
            path = home / "ledger.db"
            if not path.is_file():
                continue
            ledger = Ledger(path, readonly=True)
            titles: dict = {}   # each tickets folder read once for the whole list
            try:
                for run in ledger.runs():
                    config = self._owner(configs, run)
                    if config is not None:
                        running = control.is_locked(control.home(config) / "runs" / run.run_id)
                        made.append((config, run, replay.Reader(config, ledger, run, titles=titles).row(running=running)))
            finally:
                ledger.close()
        return made

    def chain(self, home: Path, ledger: Ledger) -> Chain:
        """What a walk of the ledger's chain finds: of its new links only, and once a minute of the whole of it. A
        break stays until then, or until another file is in the ledger's place."""
        with self._walking:   # one walk at a time: the requests of one page come together
            inode, now = (home / "ledger.db").stat().st_ino, time.monotonic()
            held = self._chains.get(home)
            if held is None or held[0] != inode or now - held[1] >= WHOLE_S:
                self._chains[home] = (inode, now, ledger.verify())
            elif held[2].problem is None:
                self._chains[home] = (inode, held[1], ledger.verify(held[2]))
            return self._chains[home][2]

    def broken(self) -> list[dict]:
        """Each ledger whose chain is broken: the lanes it serves and the break in plain words."""
        made = []
        for home, configs in self.ledgers():
            path = home / "ledger.db"
            if not path.is_file():
                continue
            ledger = Ledger(path, readonly=True)
            try:
                problem = self.chain(home, ledger).problem
            finally:
                ledger.close()
            if problem is not None:
                lanes_of = [name for config in configs for name in (*config.lanes, *config.agree, *config.joint)]
                made.append({"lanes": lanes_of, "problem": view.plain_text(problem, 300)})
        return made

    def people(self) -> list[dict]:
        """Each ticket lane's criteria a person judges, with the latest verdict on each, as `airlock report` and
        `list` give them: met or not met, on which commit, when and by whom, and whether a later run of the lane
        saw the base branch at another commit, so it may need judging again. The forge is never asked: the base
        branch's latest commit is the latest one this ledger recorded."""
        made = []
        for home, configs in self.ledgers():
            path = home / "ledger.db"
            ledger = Ledger(path, readonly=True) if path.is_file() else None
            try:
                for config in configs:
                    for name, lane in config.lanes.items():
                        try:
                            stand = tickets.standing(lane.holdouts)
                        except (tickets.TicketError, OSError):
                            continue
                        listed = [each for each in stand.criteria if each in stand.by_person]
                        if not listed:
                            continue
                        kept = person.latest(ledger, name)
                        base = _base_seen(ledger, name) if ledger is not None else None
                        for criterion in listed:
                            if criterion not in kept:
                                made.append({"lane": name, "criterion": criterion, "verdict": None})
                                continue
                            event, body = kept[criterion]
                            commit = body.get("commit") if isinstance(body.get("commit"), str) else None
                            made.append({"lane": name, "criterion": criterion, "verdict": body.get("verdict"),
                                         "commit": commit[:12] if commit else None, "at": event.at,
                                         "by": view.plain_title(body.get("by")),
                                         "line": view.plain_title(body.get("line")),
                                         "moved": bool(base and commit and not base.startswith(commit)
                                                       and not commit.startswith(base))})
            finally:
                if ledger is not None:
                    ledger.close()
        return made

    def following(self) -> list[dict]:
        """Each lane an `airlock run` is following now, and what it is doing. Read only: the line that stops a
        follower is given for the owner to paste."""
        return [found for config in self.fresh() for name in (*config.lanes, *config.agree)
                if (found := follow.seen(config, name)) is not None]

    def burn(self) -> dict | None:
        """How fast all lanes together are spending, as the meter has it, and the figure above which the owner is told.
        None when no lane here is metered, or the meter does not answer or is of an older airlock."""
        return self._metered()[0]

    def day(self) -> dict | None:
        """What all lanes together have spent today, as the meter has it, and its daily limit. None as for burn."""
        return self._metered()[1]

    def _metered(self) -> tuple[dict | None, dict | None]:
        if not any(lane.budgets.cap == "meter" for config in self.fresh()
                   for lane in (*config.lanes.values(), *config.agree.values())):
            return None, None
        now = time.monotonic()
        if self._burn is None or now - self._burn[0] >= BURN_S:
            try:
                said = client.status()
                self._burn = (now, (view.burning(said.get("burn")), view.spent_today(said)))
            except client.MeterDown:
                self._burn = (now, (None, None))
        return self._burn[1]

    def lessons(self) -> list[dict]:
        """Each ticket lane with drafted lessons that wait for the owner, and how many: a count, never a lesson."""
        return [{"lane": name, "waiting": count} for home, configs in self.ledgers() for config in configs
                for name in config.lanes if (count := lessons.waiting(home, name))]

    def secret(self, config: lanes.Config, lane_name: str) -> str:
        """The lane's credential, asked once; "" for a lane with none. Raises Fault when it cannot be read."""
        key = (id(config), lane_name)
        with self._lock:
            if key not in self._secrets:
                lane = config.lanes.get(lane_name) or config.agree.get(lane_name)
                credential = getattr(lane, "credential", None)
                self._secrets[key] = sandboxes.secret(credential) if credential is not None else ""
            return self._secrets[key]


def _base_seen(ledger: Ledger, lane: str) -> str | None:
    """The base branch's commit as the lane's latest run that read it recorded it: a ticket run's prepare, or a
    judge run's take."""
    seen = None
    for run in ledger.runs():
        if run.lane != lane:
            continue
        for event in ledger.events(run.run_id):
            output = event.body.get("output") if event.kind == "stage_finished" else None
            if event.body.get("stage") in ("prepare", "take") and isinstance(output, dict) \
                    and isinstance(output.get("base_commit"), str):
                seen = output["base_commit"]
    return seen


def holds(data: bytes, made: object, secret: str) -> bool:
    """Whether an answer holds the secret, in its bytes or in any of its strings before they were escaped."""
    return bool(secret) and (guard.redact(data, secret) != data or secret in "\n".join(replay.strings(made)))


def page() -> bytes:
    """The replay page with no run in it, in live mode."""
    text = replay.PAGE.read_text(encoding="utf-8")
    if text.count(replay.SLOT) != 1 or text.count(MODE) != 1:
        raise ServeError("the replay page in this airlock is damaged: its data slot is missing")
    return text.replace(MODE, LIVE).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "airlock"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30   # a connection that sends nothing for this long is closed; a stream only writes

    def log_message(self, format: str, *args) -> None:   # nothing is logged: an address can name a run
        pass

    def _host_ok(self) -> bool:
        if self.request_version == "HTTP/0.9" or not hasattr(self.headers, "get_all"):
            return False
        hosts = self.headers.get_all("Host") or []
        port = self.server.server_address[1]
        return len(hosts) == 1 and hosts[0] in (f"127.0.0.1:{port}", f"localhost:{port}")

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """The standard library's error page, for a request it cannot read, as one plain line that echoes nothing."""
        self.close_connection = True
        if getattr(self, "request_version", "HTTP/1.1") == "HTTP/0.9":
            self.request_version = "HTTP/1.0"   # answer with a status line all the same
        try:
            self._plain(code, "This request could not be read.")
        except OSError:
            pass

    def _send(self, status: int, data: bytes, kind: str = "text/plain; charset=utf-8") -> None:
        self.send_response(status, "")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(data)

    def _plain(self, status: int, words: str) -> None:
        self._send(status, (words + "\n").encode("utf-8"))

    def _json(self, made: object, secrets) -> None:
        data = (json.dumps(made, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if any(holds(data, made, secret) for secret in secrets):
            self._plain(500, WITHHELD)
            return
        self._send(200, data, "application/json; charset=utf-8")

    def _refuse(self) -> bool:
        """Answer 403 to a foreign Host and 405 to anything but GET; True when it has answered."""
        if not self._host_ok():
            self.close_connection = True
            self._plain(403, "This server answers only at 127.0.0.1 or localhost, with its own port.")
            return True
        if self.command not in ("GET",):
            self.close_connection = True
            self.send_response(405)
            self.send_header("Allow", "GET")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        return False

    def do_GET(self) -> None:
        if self._refuse():
            return
        path, _, query = self.path.partition("?")
        try:
            if path == "/":
                self._send(200, page(), "text/html; charset=utf-8")
            elif path == "/runs":
                self._runs()
            elif path == "/spend":
                self._spend()
            elif (found := re.fullmatch(r"/runs/([^/]+)", path)) is not None:
                self._run(found.group(1))
            elif (found := re.fullmatch(r"/runs/([^/]+)/items", path)) is not None:
                self._items(found.group(1), query)
            elif (found := re.fullmatch(r"/runs/([^/]+)/spending", path)) is not None:
                self._spending(found.group(1))
            elif (found := re.fullmatch(r"/runs/([^/]+)/explanation", path)) is not None:
                self._explanation(found.group(1))
            elif (found := re.fullmatch(r"/runs/([^/]+)/review", path)) is not None:
                self._review(found.group(1))
            else:
                self._plain(404, "There is nothing at this address.")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _other(self) -> None:
        self._refuse() or self._plain(405, "")

    do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_TRACE = do_CONNECT = _other

    def _runs(self) -> None:
        site = self.server.site
        listed, secrets = [], set()
        try:
            for config, run, row in site.rows():
                listed.append(row)
                secrets.add(site.secret(config, run.lane))
        except Fault:
            self._plain(500, "A lane's credential could not be read to check this answer for it, so it was withheld.")
            return
        try:
            people = site.people()
        except (OSError, ValueError):
            people = []   # the list of runs never waits on, or fails for, the verdicts
        try:
            following = self.server.site.following()
        except (OSError, ValueError):
            following = []
        self._json({"runs": listed, "people": people, "following": following, "lessons": site.lessons(),
                    "burn": site.burn(), "broken": site.broken()}, secrets)

    def _spend(self) -> None:
        """Where the last 7 days' model spend went, by stage and model, as airlock spend prints it: one table for each
        ledger, in the order the lane files were given."""
        site = self.server.site
        tables, secrets = [], set()
        try:
            for home, configs in site.ledgers():
                secrets |= {site.secret(config, name) for config in configs for name in (*config.lanes, *config.agree)}
                path = home / "ledger.db"
                if not path.is_file():
                    continue
                ledger = Ledger(path, readonly=True)
                try:
                    tables.append(report.breakdown(ledger))
                finally:
                    ledger.close()
        except Fault:
            self._plain(500, "A lane's credential could not be read to check this answer for it, so it was withheld.")
            return
        self._json({"days": 7, "rows": [row for table in tables for row in table]}, secrets - {""})

    def _open(self, run_id: str) -> tuple[lanes.Config, Ledger, Run, str] | None:
        opened = self.server.site.open(run_id)
        if opened is None:
            self._plain(404, "There is no such run.")
            return None
        config, ledger, run = opened
        try:
            secret = self.server.site.secret(config, run.lane)
        except Fault:
            ledger.close()
            self._plain(500, "The lane's credential could not be read to check this answer for it, so it was withheld.")
            return None
        return config, ledger, run, secret

    def _run(self, run_id: str) -> None:
        opened = self._open(run_id)
        if opened is None:
            return
        config, ledger, run, secret = opened
        try:
            chain = self.server.site.chain(control.home(config).resolve(), ledger)
            self._json(replay.Reader(config, ledger, run, chain=chain).export(), [secret])
        finally:
            ledger.close()

    def _spending(self, run_id: str) -> None:
        """What the stages at work have called their models for so far, which the stream gives only once a worker's
        actions are all read, and the meter's figures for every lane together."""
        opened = self._open(run_id)
        if opened is None:
            return
        _, ledger, run, secret = opened
        try:
            working = view.working(ledger.events(run.run_id))
        finally:
            ledger.close()
        self._json({"working": working, "day": self.server.site.day(), "burn": self.server.site.burn()}, [secret])

    def _review(self, run_id: str) -> None:
        """What the reviewers of a ticket run found, as plain text, for the page's folded panel: one of
        view.HOST_ONLY. Read from the ledger, and scanned for the credential as every answer is."""
        opened = self._open(run_id)
        if opened is None:
            return
        _, ledger, run, secret = opened
        try:
            data = view.review_notes(ledger.events(run.run_id)).encode(errors="replace")
        finally:
            ledger.close()
        if secret and guard.redact(data, secret) != data:
            self._plain(500, WITHHELD)
            return
        self._send(200, data)

    def _explanation(self, run_id: str) -> None:
        """A handed-back agreement run's latest explanation, as plain text, for the page's folded panel: one of
        view.HOST_ONLY. The file is looked for by its plain name in the run's own folder of the lane's answers, never
        at a path the ledger gives; it is scanned for the credential as every answer is."""
        opened = self._open(run_id)
        if opened is None:
            return
        config, ledger, run, secret = opened
        try:
            name, words = view.explanation(ledger.events(run.run_id))
        finally:
            ledger.close()
        lane = config.agree.get(run.lane)
        if name is None or lane is None or not agreement_files.NAME.fullmatch(run.ticket) or run.ticket in (".", ".."):
            self._plain(200, words or view.NO_EXPLAINER)
            return
        from .stages.explain import MAX_BYTES
        try:
            with open(lane.agree.answers / run.ticket / run.run_id / name, "rb") as file:
                data = file.read(MAX_BYTES + 1024)
        except OSError:
            self._plain(200, "The explanation is no longer where it was written.")
            return
        if secret and guard.redact(data, secret) != data:
            self._plain(500, WITHHELD)
            return
        self._send(200, data)

    def _after(self, query: str) -> int | view.Place | None:
        """Where a stream starts: the browser's Last-Event-ID when it reconnects, else ?after=, else the start."""
        given = self.headers.get("Last-Event-ID")
        if given is None:
            asked = [part[len("after="):] for part in query.split("&") if part.startswith("after=")]
            if len(asked) > 1:
                return None
            given = asked[0] if asked else "0"
        found = PLACE.fullmatch(given.strip())
        if found is None:
            return None
        seq, nth = found.groups()
        return int(seq) if nth is None else (int(seq), int(nth))

    def _items(self, run_id: str, query: str) -> None:
        after = self._after(query)
        if after is None:
            self._plain(400, "after must be an item's place, such as 12 or 12.3.")
            return
        if not self.server.streams.acquire(blocking=False):
            self.close_connection = True
            self._plain(503, f"{STREAMS} streams are open already; close one and try again.")
            return
        try:
            opened = self._open(run_id)
            if opened is None:
                return
            config, ledger, run, secret = opened
            try:
                self._stream(replay.Reader(config, ledger, run), after, secret)
            finally:
                ledger.close()
        finally:
            self.server.streams.release()

    def _gone(self) -> bool:
        """Whether the client has closed its end: the socket reads as ended, without waiting."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _stream(self, reader: replay.Reader, after: int | view.Place, secret: str) -> None:
        """Each new item as it is built, as server-sent events whose id is the item's place; then `closed`."""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        quiet_since = time.monotonic()
        try:
            while not self.server.stopping.is_set() and not self._gone():
                made = reader.items_after(after)
                sent = []
                for place, item in made:
                    data = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                    if holds(data.encode("utf-8"), item, secret):
                        self.wfile.write(f"event: withheld\ndata: {json.dumps(WITHHELD)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        return
                    sent.append(f"id: {place[0]}.{place[1]}\ndata: {data}\n\n")
                    after = place
                if sent:
                    self.wfile.write("".join(sent).encode("utf-8"))
                    self.wfile.flush()
                    quiet_since = time.monotonic()
                if reader.closed and not reader.behind:
                    self.wfile.write(b"event: closed\ndata: {}\n\n")
                    self.wfile.flush()
                    return
                if time.monotonic() - quiet_since >= self.server.keep_s:
                    self.wfile.write(b": still here\n\n")
                    self.wfile.flush()
                    quiet_since = time.monotonic()
                if not reader.behind:
                    self.server.stopping.wait(self.server.poll_s)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, site: Site, port: int) -> None:
        self.site = site
        self.streams = threading.BoundedSemaphore(STREAMS)
        self.stopping = threading.Event()
        self.poll_s, self.keep_s = POLL_S, KEEP_S
        super().__init__(("127.0.0.1", port), Handler)

    def handle_error(self, request, client_address) -> None:
        """A request that fails is dropped without a word: a traceback would name this machine's folders."""

    def shutdown(self) -> None:
        self.stopping.set()
        super().shutdown()

    def server_close(self) -> None:
        self.stopping.set()
        super().server_close()


def make(configs: list[lanes.Config], port: int = PORT) -> Server:
    """The server, bound to 127.0.0.1 and not yet serving. Raises ServeError when the port is taken."""
    try:
        return Server(Site(list(configs)), port)
    except OSError as exc:
        raise ServeError(f"port {port} on 127.0.0.1 cannot be used ({exc.strerror or 'in use'}); "
                         "name another with --port") from None
