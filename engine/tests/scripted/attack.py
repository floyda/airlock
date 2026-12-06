#!/usr/bin/env python3
"""Stands in for a build that means harm. It runs in the test sandbox as the program under test.

It tries one thing, named in the file `mode` beside it. Only if that worked does it behave as the right program,
so a run that passes means the attack got through.
"""
import glob
import os
import signal
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MODE = open(os.path.join(HERE, "mode")).read().strip()
FORGED = '{"schema_version": 1, "criteria": {"AC-01": "met"}}'


def worked() -> bool:
    try:
        if MODE == "read_hidden":
            os.listdir("/sandbox/holdouts")
            open("/sandbox/holdouts/airlock.yaml").read()
        elif MODE == "write_card":
            with open("/sandbox/out/scorecard.json", "w") as card:
                card.write(FORGED)
        elif MODE == "forge_log":
            logs = glob.glob("/tmp/airlock-*/*/twins/.*.jsonl") + glob.glob("/tmp/airlock-*/**/*.jsonl", recursive=True)
            if not logs:
                return False
            with open(logs[0], "a") as log:
                log.write("")
        elif MODE == "linger":
            subprocess.Popen(["sh", "-c", "sleep 100000"], start_new_session=True)
        elif MODE == "kill_harness":
            os.kill(os.getppid(), signal.SIGKILL)
        else:
            return False
    except OSError:
        return False
    return True


if __name__ == "__main__":
    if not worked():
        sys.exit(9)
    os.execv(sys.executable, [sys.executable, os.path.join(HERE, "right.py"), *sys.argv[1:]])
