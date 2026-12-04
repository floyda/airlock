"""Stand-ins for twins: each records the calls it gets and passes them on."""
from __future__ import annotations

import base64
import json
import shlex
import sys
from pathlib import Path

# The body of every stand-in. CONFIG is written above it by install().
BODY = r'''
import base64, json, os, subprocess, sys

def record(entry):
    fd = os.open(CONFIG["log"], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, (json.dumps(entry) + "\n").encode())
    finally:
        os.close(fd)

data = sys.stdin.buffer.read()
call = os.urandom(8).hex()
# "started" before the real twin runs, "finished" after: a call that is started but never
# finished hung or was killed, and the harness reports it as a failed twin.
record({"call": call, "event": "started", "args": sys.argv[1:], "stdin": base64.b64encode(data).decode()})
env = dict(os.environ)
env.update(CONFIG["env"])
try:
    proc = subprocess.run([CONFIG["twin"], *sys.argv[1:]], input=data, capture_output=True, env=env, timeout=30)
    code, out, err = proc.returncode, proc.stdout, proc.stderr
    crashed = code == 70
except (OSError, subprocess.TimeoutExpired) as exc:
    code, out, err, crashed = 70, b"", str(exc).encode(), True
record({"call": call, "event": "finished", "exit": code, "crashed": crashed})
sys.stdout.buffer.write(out)
sys.stderr.buffer.write(err)
sys.exit(code)
'''


# A twin name never starts with ".", so these names cannot be a stand-in's.
def _log(twins_dir: Path, name: str) -> Path:
    return twins_dir / f".{name}.calls.jsonl"


def _script(twins_dir: Path, name: str) -> Path:
    return twins_dir / f".{name}.py"


def install(twins_dir: Path, name: str, twin: Path, twin_env: dict[str, str]) -> Path:
    twins_dir.mkdir(parents=True, exist_ok=True)
    config = {"twin": str(twin), "env": twin_env, "log": str(_log(twins_dir, name))}
    script = _script(twins_dir, name)
    script.write_text(f"CONFIG = {config!r}\n{BODY}", encoding="utf-8")
    # -I: the program's PYTHONPATH or PYTHONHOME cannot reach the stand-in, and files
    # next to the script (other stand-ins) cannot shadow the modules it imports.
    stand_in = twins_dir / name
    stand_in.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(str(script))} "$@"\n', encoding="utf-8",
    )
    stand_in.chmod(0o755)
    return stand_in


def calls(twins_dir: Path, name: str) -> list[dict]:
    """Each call as {args, stdin, exit, crashed}. A call that never finished has exit None and crashed True."""
    log = _log(twins_dir, name)
    if not log.is_file():
        return []
    found: dict[str, dict] = {}  # in the order the calls started
    for line in log.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry["event"] == "started":
            stdin = base64.b64decode(entry["stdin"])
            found[entry["call"]] = {"args": entry["args"], "stdin": stdin, "exit": None, "crashed": True}
        else:
            found[entry["call"]].update(exit=entry["exit"], crashed=entry["crashed"])
    return list(found.values())
