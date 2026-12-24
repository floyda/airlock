"""Starts a program the harness did not write under a Landlock rule set of its own.

The launcher (`python -I -m airlock_harness.sealed ... -- program args`) seals itself and then becomes the
program, so the program and everything it starts can read and run the system folders and the folders named
with --read, write under the folders named with --write, and touch nothing else: not the hidden tests, not
the scorecard, not the harness. The rule set nests inside whatever the sandbox already enforces.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import resource
import signal
import struct
import sys
from collections.abc import Sequence
from pathlib import Path

# Check 1 (6 December): on the sandbox kernel the signal scope was accepted but a sealed process still signalled
# its parent and a sibling, so it is not asked for. A sealed program can end the harness, the broker or a twin;
# that must end the run as a fault, never as a pass.
SIGNALS_SCOPED = False
# The Landlock version the seal was proven on. Below it a sealed program could truncate files it may only read
# (before 3) or reach abstract sockets outside its rule set (before 6), so a seal is not made at all.
NEEDED = 6

CREATE_RULESET, ADD_RULE, RESTRICT_SELF = 444, 445, 446   # the same numbers on every Linux architecture
PR_SET_NO_NEW_PRIVS = 38
EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
MAKE_REG, REFER, TRUNCATE, IOCTL_DEV = 1 << 8, 1 << 13, 1 << 14, 1 << 15
READ = EXECUTE | READ_FILE | READ_DIR
FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV   # all a rule on a single file may carry
SCOPE_ABSTRACT_SOCKET, SCOPE_SIGNAL = 1 << 0, 1 << 1
BIND_TCP, CONNECT_TCP = 1 << 0, 1 << 1   # from Landlock 4; refused when no rule allows a port
# What any program needs: its interpreter and libraries, and the few device and proc files Python opens.
SYSTEM = ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt/python", "/proc", "/dev/urandom")
DEVICES = ("/dev/null",)   # read and write


def interpreter(beside: Sequence[Path] = ()) -> tuple[Path, ...]:
    """The Python install the harness runs on, which a twin's stand-in runs on too. In the test image it is under
    /opt/python already; elsewhere (a uv-installed Python on a developer's machine) it can be anywhere. It is
    left out when it holds the harness itself or any folder in beside (those the seal names), so it never lets a
    sealed program read the harness, the hidden tests or another program's folder."""
    base = Path(os.path.realpath(sys.base_prefix))
    inside = [Path(os.path.realpath(__file__)), *(Path(os.path.realpath(each)) for each in beside)]
    if base == Path(base.anchor) or any(each.is_relative_to(base) for each in inside):
        return ()
    return (base,)


class Unsealable(OSError):
    """Landlock was asked for and could not be applied."""


def search_path() -> str:
    """The PATH a program the harness did not write is given: the harness's own, less the harness's virtualenv,
    so that `python3` there is never the harness's interpreter, which a sealed program may not read."""
    folders = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin").split(os.pathsep)
    if sys.prefix != sys.base_prefix:
        own = Path(os.path.realpath(sys.prefix))
        folders = [each for each in folders if not (each and Path(os.path.realpath(each)).is_relative_to(own))]
    return os.pathsep.join(folders)


def _syscall(number: int, *args: object) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    got = libc.syscall(number, *args)
    if got < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return got


def abi() -> int:
    """The kernel's Landlock version, or 0 when it has none."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        return _syscall(CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    except OSError:
        return 0


def available() -> bool:
    return abi() >= NEEDED


def handled(version: int) -> int:
    """Every file-system right this kernel version can deny. All of them are handled, so all are denied by default."""
    rights = (1 << 13) - 1
    if version >= 2:
        rights |= REFER
    if version >= 3:
        rights |= TRUNCATE
    if version >= 5:
        rights |= IOCTL_DEV
    return rights


def scoped(version: int) -> int:
    """What a sealed process may not do to processes outside its rule set."""
    if version < 6:
        return 0
    return SCOPE_ABSTRACT_SOCKET | (SCOPE_SIGNAL if SIGNALS_SCOPED else 0)


def rights(wanted: int, *, is_dir: bool, version: int) -> int:
    wanted &= handled(version)
    return wanted if is_dir else wanted & FILE_RIGHTS


def restrict(read: Sequence[Path], write: Sequence[Path], *, tcp: bool = True) -> None:
    """Seal the calling process, for good. Without tcp, it may neither open a TCP port nor connect to one. Raises
    Unsealable when the kernel cannot do it."""
    version = abi()
    if version < 1:
        raise Unsealable(0, "Landlock is not available on this kernel")
    if version < NEEDED:
        raise Unsealable(0, f"Landlock ABI {NEEDED} is needed; this kernel has {version}")
    try:
        net = 0 if tcp else BIND_TCP | CONNECT_TCP
        attr = struct.pack("QQQ", handled(version), net, scoped(version))[:8 if version < 4 else 16 if version < 6 else 24]
        ruleset = _syscall(CREATE_RULESET, attr, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
        allowed = [(Path(each), READ) for each in (*SYSTEM, *interpreter([*read, *write]), *read)]
        allowed += [(Path(each), READ | WRITE_FILE) for each in DEVICES]
        allowed += [(Path(each), handled(version)) for each in write]
        for path, wanted in allowed:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                continue   # a system folder this image does not have
            try:
                rule = struct.pack("=Qi", rights(wanted, is_dir=path.is_dir(), version=version), fd)
                _syscall(ADD_RULE, ruleset, ctypes.c_int(1), rule, ctypes.c_uint32(0))
            finally:
                os.close(fd)
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        _syscall(RESTRICT_SELF, ruleset, ctypes.c_uint32(0))
        os.close(ruleset)
    except OSError as exc:
        raise Unsealable(exc.errno or 0, f"Landlock could not be applied: {exc.strerror or exc}") from None


def command(program: Sequence[str], *, read: Sequence[Path], write: Sequence[Path], seal: bool, fsize: int,
            status_fd: int, tcp: bool = True) -> list[str]:
    """The command line that runs program through the launcher. -I: nothing in the program's environment or
    working folder can change what the launcher imports."""
    argv = [sys.executable, "-I", "-m", "airlock_harness.sealed"] + (["--seal"] if seal else [])
    argv += [] if tcp else ["--no-tcp"]
    for flag, paths in (("--read", read), ("--write", write)):
        for each in paths:
            argv += [flag, str(each)]
    return [*argv, "--fsize", str(fsize), "--status-fd", str(status_fd), "--", *program]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="airlock_harness.sealed")
    parser.add_argument("--seal", action="store_true")
    parser.add_argument("--no-tcp", action="store_true")
    parser.add_argument("--read", action="append", default=[], type=Path)
    parser.add_argument("--write", action="append", default=[], type=Path)
    parser.add_argument("--fsize", type=int, required=True)
    parser.add_argument("--status-fd", type=int, required=True)
    parser.add_argument("program", nargs="+")
    args = parser.parse_args(argv)
    os.set_inheritable(args.status_fd, False)   # closed when the program starts, so only a failure here writes to it
    try:
        # The kernel stops any file the program writes at this size, so endless output ends the program early.
        resource.setrlimit(resource.RLIMIT_FSIZE, (args.fsize, args.fsize))
        if args.seal:
            restrict(args.read, args.write, tcp=not args.no_tcp)
        # Python ignores these at start-up, and an ignored signal stays ignored across exec: without them the
        # program would carry on writing past the output limit, or into a pipe nobody reads.
        for each in (signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(each, signal.SIG_DFL)
    except Unsealable:
        os.write(args.status_fd, b"s")
        return 127
    except Exception:
        # Any other failure before the program starts is the launcher's: never an exit status the caller could
        # read as the program's own.
        os.write(args.status_fd, b"x")
        return 127
    try:
        os.execv(args.program[0], args.program)
    except OSError:
        os.write(args.status_fd, b"x")
        return 127


if __name__ == "__main__":
    raise SystemExit(main())
