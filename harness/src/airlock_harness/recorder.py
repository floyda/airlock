"""Twins, as the program under test meets them. The program is handed a stand-in for each twin: a small client
that sends the call to a broker in the harness and hands back the answer. The broker records the call and runs
the real twin. The program may be sealed; the broker and the twins are not, and nothing the program can write
holds the record of its calls.

The broker answers only the step's program and the processes it started that are still its descendants. A process
left running by an earlier step or scenario, or one the program detached (a double fork, `setsid`), is refused:
its connection is closed unanswered, it is not recorded, and its twin never runs."""
from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from . import procs

TWIN_LIMIT_S = 30
NOT_READ = (OSError, ValueError, IndexError, subprocess.SubprocessError)   # a parent or a peer that could not be read

# The body of every stand-in. CONFIG is written above it by install(). It imports only what Python ships.
CLIENT = r'''
import base64, json, socket, sys

data = sys.stdin.buffer.read()
conn = socket.socket(socket.AF_UNIX)
conn.connect(CONFIG["address"])
conn.sendall(json.dumps({"twin": CONFIG["name"], "args": sys.argv[1:],
                         "stdin": base64.b64encode(data).decode()}).encode() + b"\n")
reply = json.loads(conn.makefile("rb").readline() or b'{"exit": 70, "stdout": "", "stderr": ""}')
sys.stdout.buffer.write(base64.b64decode(reply["stdout"]))
sys.stderr.buffer.write(base64.b64decode(reply["stderr"]))
sys.stdout.flush()
sys.exit(reply["exit"])
'''


class Broker:
    """Runs the twins for one scenario. Use as a context manager."""

    def __init__(self) -> None:
        # Twins run unsealed, so they run in a folder of their own (mode 0700) that the program has no right to:
        # a relative path in a twin never meets a link the program planted in its working folder.
        self._work = tempfile.mkdtemp(prefix="alk-twins-")
        self._twins: dict[str, tuple[Path, dict[str, str]]] = {}
        self._calls: dict[str, list[dict]] = {}
        self._running: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._step = 0           # calls begun in an earlier step are not finished by a later one
        self._program: int | None = None   # the step's program; 0 while it is starting, None with no step open
        self.refused_in_step = 0  # connections refused since the step began
        self.refused = 0          # and in every step
        self.unchecked = False    # the harness could not check a caller in this step
        # A socket's path is limited to about a hundred bytes, so it lives in a short folder of its own.
        self._folder = tempfile.mkdtemp(prefix="alk-", dir="/tmp")
        self.address = os.path.join(self._folder, "s")
        self._server = socket.socket(socket.AF_UNIX)
        self._server.bind(self.address)
        self._server.listen(64)
        self._thread = threading.Thread(target=self._accept, daemon=True)

    def __enter__(self) -> Broker:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.end_step()
        self._server.close()
        for name in ("s", ""):
            try:
                (os.unlink if name else os.rmdir)(os.path.join(self._folder, name))
            except OSError:
                pass
        shutil.rmtree(self._work, ignore_errors=True)

    def install(self, twins_dir: Path, name: str, twin: Path, twin_env: dict[str, str]) -> Path:
        """Write the stand-in for a twin and return its path. A twin name never starts with ".", so the
        stand-in's script cannot be another twin's stand-in."""
        twins_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._twins[name] = (twin, dict(twin_env))
            self._calls.setdefault(name, [])
        script = twins_dir / f".{name}.py"
        script.write_text(f"CONFIG = {({'address': self.address, 'name': name})!r}\n{CLIENT}", encoding="utf-8")
        # The base interpreter, not the harness's own environment: a sealed program cannot read that.
        # -I: the program's PYTHONPATH or PYTHONHOME cannot reach the stand-in, nor can files beside it.
        python = os.path.realpath(sys.executable)
        stand_in = twins_dir / name
        stand_in.write_text(f'#!/bin/sh\nexec {shlex.quote(python)} -I {shlex.quote(str(script))} "$@"\n',
                            encoding="utf-8")
        stand_in.chmod(0o755)
        return stand_in

    def calls(self, name: str) -> list[dict]:
        """Each call as {args, stdin, exit, crashed}. A call that never finished has exit None and crashed True."""
        with self._lock:
            return [{key: call[key] for key in ("args", "stdin", "exit", "crashed")} for call in self._calls.get(name, [])]

    def begin_step(self) -> None:
        """Called before the step's program starts. A call made before program_started waits for it."""
        with self._lock:
            self._program, self.refused_in_step, self.unchecked = 0, 0, False

    def program_started(self, pid: int) -> None:
        with self._changed:
            self._program = pid
            self._changed.notify_all()

    def end_step(self) -> None:
        """Forget the step's program, and end every twin still running. Their calls stay unfinished, as a call cut
        off by the step's limit is."""
        with self._changed:
            self._step += 1
            self._program = None
            self._changed.notify_all()
            running, self._running = list(self._running), set()
        for proc in running:
            procs.kill_tree(proc)

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return   # closed
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _check(self, conn: socket.socket) -> int | None:
        """The step a caller may call in, or None. The caller's pid is the one it had when it connected."""
        with self._changed:
            step = self._step
            self._changed.wait_for(lambda: self._program != 0)
            program = self._program if self._step == step else None
        allowed = unchecked = False
        try:
            allowed = bool(program) and _descends(_peer(conn), program)
        except NOT_READ:
            # The caller went, or its parent cannot be read: refused. That is a fault only when the harness
            # cannot check a caller at all, never something a caller can bring about.
            unchecked = not _can_check()
        with self._lock:
            if allowed and self._step == step:
                return step
            self.refused_in_step += 1
            self.refused += 1
            if self._step == step:
                self.unchecked = self.unchecked or unchecked
        return None

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            if (step := self._check(conn)) is None:
                return   # not the step's program: closed unanswered, and not recorded
            try:
                asked = json.loads(conn.makefile("rb").readline())
                name, args, data = asked["twin"], asked["args"], base64.b64decode(asked["stdin"])
                if not isinstance(name, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                    return
                with self._lock:
                    if name not in self._twins or self._step != step:
                        return
                    twin, twin_env = self._twins[name]
                    call = {"args": args, "stdin": data, "exit": None, "crashed": True, "step": self._step}
                    self._calls[name].append(call)
            except (ValueError, KeyError, TypeError, OSError):
                return   # not a call: the caller gets no answer
            code, out, err = self._run(twin, twin_env, args, data, call)
            try:
                conn.sendall(json.dumps({"exit": code, "stdout": base64.b64encode(out).decode(),
                                         "stderr": base64.b64encode(err).decode()}).encode() + b"\n")
            except OSError:
                pass   # the caller gave up; the call is on record all the same

    def _run(self, twin: Path, twin_env: dict[str, str], args: list[str], data: bytes, call: dict) -> tuple[int, bytes, bytes]:
        # The twin's environment is the harness's own and the scenario's settings. Nothing the caller chose.
        env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "LANG": "C.UTF-8", **twin_env}
        try:
            proc = subprocess.Popen([str(twin), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env, cwd=self._work, start_new_session=True)
        except (OSError, ValueError) as exc:
            # ValueError: an argument holding a NUL, which no program can be given. A failed call, on record.
            code, out, err = 70, b"", str(exc).encode()
        else:
            with self._lock:
                self._running.add(proc)
            try:
                out, err = proc.communicate(data, timeout=TWIN_LIMIT_S)
                code = proc.returncode
            except subprocess.TimeoutExpired:
                procs.kill_tree(proc)
                code, out, err = 70, b"", b"the twin ran past its time limit"
            with self._lock:
                self._running.discard(proc)
                if call["step"] != self._step:
                    return 70, b"", b""   # ended with its step: the call stays unfinished
        with self._lock:
            # A twin ended by a signal crashed: a sealed program can still signal it (check 1), and must not
            # be able to turn that into an answer.
            call.update(exit=code, crashed=code == 70 or code < 0)
        return code, out, err


def _descends(pid: int, program: int) -> bool:
    """Whether pid is the program or a process under it. Raises one of NOT_READ when a parent cannot be read."""
    seen = set()
    while pid > 1 and pid not in seen:
        if pid == program:
            return True
        seen.add(pid)
        pid = _parent(pid)
    return False


def _can_check() -> bool:
    """Whether the harness can name the peer of a socket of its own and read its own process's parent."""
    try:
        mine, other = socket.socketpair(socket.AF_UNIX)
        with mine, other:
            _peer(mine)
        _parent(os.getpid())
    except NOT_READ:
        return False
    return True


def _ppid(stat: bytes) -> int:
    # The command name is in brackets and may hold anything, brackets and spaces too: the fields after it
    # start after the last ")". The state comes first, then the parent.
    return int(stat.rpartition(b")")[2].split()[1])


def _parent(pid: int) -> int:
    if sys.platform.startswith("linux"):
        with open(f"/proc/{pid}/stat", "rb") as stat:
            return _ppid(stat.read())
    # A Mac, where the harness's own tests run unsealed.
    found = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, timeout=10)
    if found.returncode:
        raise ProcessLookupError(pid)
    return int(found.stdout)


def _peer(conn: socket.socket) -> int:
    """The pid of the process that connected, as the kernel saw it then."""
    if sys.platform.startswith("linux"):
        pid, _uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        return pid
    return conn.getsockopt(0, 2)   # SOL_LOCAL, LOCAL_PEERPID: a Mac
