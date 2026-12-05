#!/usr/bin/env python3
"""Stands in for Claude Code in tests. Wrong on its first round, right on its second.

It takes Claude Code's arguments and prints what Claude Code prints in streaming JSON mode.
It tells its rounds apart by the repo's own history, so a fresh sandbox carries on where the last left off.
`--slow N` makes it wait N seconds before it works, so that a test can interrupt it.
It writes the prompt it was given to standard error, so that a test can see exactly what crossed.
"""
import json
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

WRONG = "#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n"


def say(obj: dict) -> None:
    print(json.dumps(obj), flush=True)


def main() -> int:
    args = sys.argv[1:]
    session = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
    resumed = "--resume" in args
    sys.stderr.write(args[args.index("-p") + 1])
    sys.stderr.flush()
    say({"type": "system", "subtype": "init", "session_id": session})
    if "--slow" in args:
        time.sleep(int(args[args.index("--slow") + 1]))
    history = subprocess.run(["git", "log", "--format=%s"], capture_output=True, text=True, check=True).stdout
    first = "scripted round 1" not in history
    target = Path("src/convert.py")
    if first:
        target.write_text(WRONG)
    else:
        shutil.copy(".scripted/right.py", target)
    say({"type": "assistant", "session_id": session, "message": {
        "id": f"msg_{uuid.uuid4().hex[:12]}", "model": "scripted",
        "content": [{"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": "/sandbox/repo/src/convert.py"}}],
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 1900 if resumed else 0,
                  "cache_creation_input_tokens": 100 if resumed else 2000,
                  "cache_creation": {"ephemeral_1h_input_tokens": 100 if resumed else 2000}, "output_tokens": 5}}})
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"scripted round {1 if first else 2}"], check=True)
    say({"type": "result", "subtype": "success", "is_error": False, "api_error_status": None, "session_id": session,
         "num_turns": 2, "total_cost_usd": 0.02 if resumed else 0.01,
         "result": "Scripted: wrote the wrong program." if first else "Scripted: wrote the right program.",
         "usage": {"output_tokens": 5}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
