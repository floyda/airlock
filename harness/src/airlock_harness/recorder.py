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
import select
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
LINUX = sys.platform.startswith("linux")
SO_PEERPIDFD = getattr(socket, "SO_PEERPIDFD", 77)   # Linux 6.5 on; Python names it only where it was built
# What reading a caller's parent or pidfd can raise: that caller is then refused.
NOT_READ = (OSError, ValueError, IndexError, StopIteration, subprocess.SubprocessError)

# The body of every stand-in. CONFIG is written above it by install(). It imports only what Python ships.
CLIENT = r'''
import base64, json, socket, sys

data = sys.stdin.buffer.read()
try:
    conn = socket.socket(socket.AF_UNIX)
    conn.connect(CONFIG["address"])
    conn.sendall(json.dumps({"twin": CONFIG["name"], "args": sys.argv[1:],
                             "stdin": base64.b64encode(data).decode()}).encode() + b"\n")
    line = conn.makefile("rb").readline()
except OSError:
    line = b""
if not line:
    sys.stderr.write("twin call refused: the harness answers only the step's program and the processes under it\n")
    sys.exit(70)
reply = json.loads(line)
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
        self._program: _Program | int | None = None   # 0 while the program is starting, None with no step open
        self.refused_in_step = 0  # connections refused since the step began
        self.refused = 0          # and in every step
        self.unchecked = False    # the harness could not check a caller in this step
        self._closing = False     # set when the scenario ends: the accept thread stops at its next connection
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
        self._stop_accepting()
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

    def program_started(self, proc: subprocess.Popen) -> None:
        """Called as soon as the program has started. The caller must not reap it before end_step."""
        with self._changed:
            self._program = _Program(proc)
            self._changed.notify_all()

    def end_step(self) -> None:
        """Forget the step's program, and end every twin still running. Their calls stay unfinished, as a call cut
        off by the step's limit is. Only after this may the program be reaped."""
        with self._changed:
            self._step += 1
            self._program = None
            self._changed.notify_all()
            running, self._running = list(self._running), set()
        for proc in running:
            procs.kill_tree(proc)

    def _stop_accepting(self) -> None:
        """End the accept thread. Closing the socket alone does not wake a thread blocked in accept(), on Linux:
        the thread would stay for the life of the harness, holding the socket open, one for every scenario run.
        So it is told to stop and woken by one connection of the harness's own, and waited for."""
        with self._lock:
            self._closing = True
        if not self._thread.is_alive():
            return
        with socket.socket(socket.AF_UNIX) as wake:
            try:
                wake.connect(self.address)
            except OSError:
                pass   # the backlog is full or the socket is gone: the thread is awake or ending all the same
        self._thread.join(timeout=10)

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return   # closed
            with self._lock:
                closing = self._closing
            if closing:
                conn.close()
                return
            try:
                threading.Thread(target=self._serve, args=(conn,), daemon=True).start()
            except RuntimeError:
                conn.close()   # no thread to be had: this call cannot be checked, so the step cannot be judged
                with self._lock:
                    self.unchecked = True

    def _check(self, conn: socket.socket) -> int | None:
        """The step a caller may call in, or None. The caller's pid is the one it had when it connected."""
        with self._changed:
            step = self._step
            self._changed.wait_for(lambda: self._program != 0)
            program = self._program if self._step == step else None
        allowed = unchecked = False
        peer = None
        try:
            peer = _peer(conn)
            allowed = isinstance(program, _Program) and _allowed(peer, program)
        except NOT_READ:
            # The caller went, or its parent cannot be read: refused. That is a fault only when the harness
            # cannot check a caller at all, never something a caller can bring about.
            unchecked = not _can_check()
        finally:
            if peer is not None:
                peer.close()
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
            # Started and noted as running under one hold of the lock, so end_step finds either every twin that
            # was started or a step already over. Between the two, a twin would be missed and outlive its step.
            with self._lock:
                if call["step"] != self._step:
                    return 70, b"", b""   # its step ended first: the twin never runs, and the call stays unfinished
                proc = subprocess.Popen([str(twin), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env=env, cwd=self._work, start_new_session=True)
                self._running.add(proc)
        except (OSError, ValueError) as exc:
            # ValueError: an argument holding a NUL, which no program can be given. A failed call, on record.
            code, out, err = 70, b"", str(exc).encode()
        else:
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



class _Program:
    """The step's program: the harness's own child. A child's pid cannot pass to another process until its parent
    reaps it, and the runner reaps the program only after end_step has forgotten it. So while it is registered
    its pid is its own, and waitid can say, without reaping it, whether it has ended. No pidfd is needed (the
    sandbox's seccomp filter refuses pidfd_open)."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc, self.pid = proc, proc.pid

    def alive(self) -> bool:
        if self.proc.returncode is not None:
            return False   # reaped: its pid may be another process's already
        try:
            return not ended(self.pid)
        except ChildProcessError:
            return False   # reaped all the same: never alive


def ended(pid: int) -> bool:
    """Whether a child of the harness has ended, without reaping it. Raises ChildProcessError once it is reaped."""
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


class _Caller:
    """The process that connected. On Linux, a pidfd the kernel took at connect(): it names that process and no
    other, and says when it has ended, whatever has its pid since. On a Mac, only the pid it had: weaker, as a
    pid can pass to another process once it has gone, but a Mac never runs a sealed program, so only the
    harness's own tests run there."""

    def __init__(self, pid: int, fd: int | None = None) -> None:
        self.pid, self.fd = pid, fd

    def alive(self) -> bool:
        if self.fd is not None:
            return not _pidfd_ended(self.fd)
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)


def _pidfd_ended(pidfd: int) -> bool:
    poller = select.poll()   # not select(), which fails on a descriptor numbered past 1023
    poller.register(pidfd, select.POLLIN)
    return bool(poller.poll(0))   # a pidfd reads ready once its process has ended


def _allowed(peer: _Caller, program: _Program) -> bool:
    """Whether the caller is the program or a process under it. Raises one of NOT_READ when a parent cannot be read.

    Pids are read from /proc, and a pid can pass to a new process once its own has gone, so the chain is read
    twice: up from the caller, then again down from the program, and only then are both ends asked whether they
    still live. A caller alive at the end was alive throughout, so its pid was its own at both reads; its parent,
    the same at both, was then its parent all along (a parent only ever changes to a reaper above), and so alive
    across both of its own reads, and so on up to the program. The program is the harness's child, unreaped while
    it is registered, so its pid is its own throughout; waitid saying at the end that it has not ended means it
    lived throughout too. Stopping the harness or the program (SIGSTOP) between any two of these reads changes
    none of this: it only lengthens the intervals, and each is still bounded by a check on a live end."""
    chain = [peer.pid]
    while chain[-1] != program.pid:
        if chain[-1] <= 1 or chain[-1] in chain[:-1]:
            return False
        chain.append(_parent(chain[-1]))
    for child, parent in reversed(list(zip(chain, chain[1:]))):
        if _parent(child) != parent:
            return False
    return peer.alive() and program.alive()


def _can_check() -> bool:
    """Whether the harness can name the peer of a socket of its own and read its own process's parent."""
    try:
        mine, other = socket.socketpair(socket.AF_UNIX)
        with mine, other:
            _peer(mine).close()
        _parent(os.getpid())
        child = subprocess.Popen([sys.executable, "-I", "-c", ""])   # a throwaway child, for waitid
        try:
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        finally:
            child.wait()
    except NOT_READ:
        return False
    return True


def _ppid(stat: bytes) -> int:
    # The command name is in brackets and may hold anything, brackets and spaces too: the fields after it
    # start after the last ")". The state comes first, then the parent.
    return int(stat.rpartition(b")")[2].split()[1])


def _parent(pid: int) -> int:
    if LINUX:
        with open(f"/proc/{pid}/stat", "rb") as stat:
            return _ppid(stat.read())
    # A Mac, where the harness's own tests run unsealed.
    found = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, timeout=10)
    if found.returncode:
        raise ProcessLookupError(pid)
    return int(found.stdout)


def _peer(conn: socket.socket) -> _Caller:
    """The process that connected, as the kernel recorded it at connect()."""
    if LINUX:
        fd = conn.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
        try:
            with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
                pid = int(next(line for line in info if line.startswith(b"Pid:")).split()[1])   # -1 once it ended
        except BaseException:
            os.close(fd)
            raise
        return _Caller(pid, fd)
    return _Caller(conn.getsockopt(0, 2))   # SOL_LOCAL, LOCAL_PEERPID
