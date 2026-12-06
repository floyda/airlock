"""Twins, as the program under test meets them. The program is handed a stand-in for each twin: a small client
that sends the call to a broker in the harness and hands back the answer. The broker records the call and runs
the real twin. The program may be sealed; the broker and the twins are not, and nothing the program can write
holds the record of its calls."""
from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from . import procs

TWIN_LIMIT_S = 30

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
        self._step = 0           # calls begun in an earlier step are not finished by a later one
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

    def end_step(self) -> None:
        """End every twin still running. Their calls stay unfinished, as a call cut off by the step's limit is."""
        with self._lock:
            self._step += 1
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

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                asked = json.loads(conn.makefile("rb").readline())
                name, args, data = asked["twin"], asked["args"], base64.b64decode(asked["stdin"])
                if not isinstance(name, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                    return
                with self._lock:
                    if name not in self._twins:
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
        except OSError as exc:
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
