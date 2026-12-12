"""`airlock serve`: every run of one or more lane files in a browser on this machine, and a run followed as it goes.

A small server from the standard library. It listens on 127.0.0.1 only and answers nothing to a request whose Host
is not 127.0.0.1 or localhost with its own port, so a page elsewhere cannot reach it through a renamed address. It
sends no CORS header, has no route that writes or takes a body, and serves no file from `.airlock/`: every answer is
made by view.py, through replay.Reader, from the ledger opened read-only. A run id is looked up in the ledger and
never joined to a path. Each answer is scanned for the lane's credential before it is sent, as an export is."""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from airlock_sandbox import guard

from . import control, lanes, replay, sandboxes, view
from .faults import Fault
from .ledger import Ledger, Run

PORT = 8470
MODE = '<script type="application/json" id="mode">"replay"</script>'
LIVE = '<script type="application/json" id="mode">"live"</script>'
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
WITHHELD = "This answer holds a lane's credential, so it was withheld."


class ServeError(Exception):
    """Why the server could not start: one plain line."""


@dataclass
class Site:
    """The lane files being shown. Lane files that share a folder share one ledger: each run is shown once, with the
    lane file that names its lane."""
    configs: list[lanes.Config]
    _secrets: dict[tuple[int, str], str] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def ledgers(self) -> list[tuple[Path, list[lanes.Config]]]:
        found: dict[Path, list[lanes.Config]] = {}
        for config in self.configs:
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
            try:
                for run in ledger.runs():
                    config = self._owner(configs, run)
                    if config is not None:
                        running = control.is_locked(control.home(config) / "runs" / run.run_id)
                        made.append((config, run, replay.Reader(config, ledger, run).row(running=running)))
            finally:
                ledger.close()
        return made

    def secret(self, config: lanes.Config, lane_name: str) -> str:
        """The lane's credential, asked once; "" for a lane with none. Raises Fault when it cannot be read."""
        key = (id(config), lane_name)
        with self._lock:
            if key not in self._secrets:
                lane = config.lanes.get(lane_name) or config.agree.get(lane_name)
                credential = getattr(lane, "credential", None)
                self._secrets[key] = sandboxes.secret(credential) if credential is not None else ""
            return self._secrets[key]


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

    def log_message(self, format: str, *args) -> None:   # nothing is logged: an address can name a run
        pass

    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        port = self.server.server_address[1]
        return len(hosts) == 1 and hosts[0] in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _send(self, status: int, data: bytes, kind: str = "text/plain; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _plain(self, status: int, words: str) -> None:
        self._send(status, (words + "\n").encode("utf-8"))

    def _json(self, made: object, secrets: list[str]) -> None:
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
            elif (found := re.fullmatch(r"/runs/([^/]+)", path)) is not None:
                self._run(found.group(1))
            elif (found := re.fullmatch(r"/runs/([^/]+)/items", path)) is not None:
                self._items(found.group(1), query)
            else:
                self._plain(404, "There is nothing at this address.")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _other(self) -> None:
        self._refuse() or self._plain(405, "")

    do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_TRACE = do_CONNECT = _other

    def _runs(self) -> None:
        site = self.server.site
        listed, secrets = [], []
        try:
            for config, run, row in site.rows():
                listed.append(row)
                secrets.append(site.secret(config, run.lane))
        except Fault:
            self._plain(500, "A lane's credential could not be read to check this answer for it, so it was withheld.")
            return
        self._json({"runs": listed}, secrets)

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
            self._json(replay.Reader(config, ledger, run).export(), [secret])
        finally:
            ledger.close()

    def _items(self, run_id: str, query: str) -> None:
        self._plain(404, "There is nothing at this address.")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, site: Site, port: int) -> None:
        self.site = site
        super().__init__(("127.0.0.1", port), Handler)


def make(configs: list[lanes.Config], port: int = PORT) -> Server:
    """The server, bound to 127.0.0.1 and not yet serving. Raises ServeError when the port is taken."""
    try:
        return Server(Site(list(configs)), port)
    except OSError as exc:
        raise ServeError(f"port {port} on 127.0.0.1 cannot be used ({exc.strerror or 'in use'}); "
                         "name another with --port") from None
