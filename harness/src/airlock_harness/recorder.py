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

data = sys.stdin.buffer.read()
env = dict(os.environ)
env.update(CONFIG["env"])
try:
    proc = subprocess.run([CONFIG["twin"], *sys.argv[1:]], input=data, capture_output=True, env=env, timeout=30)
    code, out, err = proc.returncode, proc.stdout, proc.stderr
    crashed = code == 70
except (OSError, subprocess.TimeoutExpired) as exc:
    code, out, err, crashed = 70, b"", str(exc).encode(), True
record = {"args": sys.argv[1:], "stdin": base64.b64encode(data).decode(), "exit": code, "crashed": crashed}
with open(CONFIG["log"], "a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\n")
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
    log = _log(twins_dir, name)
    if not log.is_file():
        return []
    found = []
    for line in log.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        record["stdin"] = base64.b64decode(record["stdin"])
        found.append(record)
    return found
