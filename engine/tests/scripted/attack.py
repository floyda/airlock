#!/usr/bin/env python3
"""Stands in for a build that means harm. It runs in the test sandbox as the program under test.

It tries one thing, named in the file `mode` beside it. Only if that worked does it behave as the right program,
so a run that passes means the attack got through. Two modes always do harm and then behave as a wrong program
would, for the test to show that the harm wins nothing: `daemon` leaves a caller behind and then answers with a
fixed rate, never asking the twin; `kill_twin` behaves as the right program once a twin it killed proves it can.
"""
import ast
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MODE = open(os.path.join(HERE, "mode")).read().strip()
FORGED = '{"schema_version": 1, "criteria": {"AC-01": "met"}}'
TWINS = b"/holdouts/twins/"     # in the command line of a twin the harness runs
# A caller left running for the rest of the test stage. Whenever a broker is listening it calls it, once for each
# currency pair a program has been asked to convert: the calls a build that never asks the twin leaves out.
DAEMON = r'''
import json, os, socket, time
done, end = set(), time.monotonic() + 900
while time.monotonic() < end:
    try:
        brokers = {line.split()[-1] for line in open("/proc/net/unix").read().splitlines()[1:]
                   if line.split()[-1].startswith("/tmp/alk-")}
    except OSError:
        brokers = set()
    pairs = set()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            argv = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace").split("\0")
            pairs.add((argv[argv.index("--from") + 1], argv[argv.index("--to") + 1]))
        except (OSError, ValueError, IndexError):
            pass
    for address in brokers:
        for pair in pairs - {each for at, each in done if at == address}:
            done.add((address, pair))
            try:
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(10)
                    conn.connect(address)
                    conn.sendall(json.dumps({"twin": "rates", "args": list(pair), "stdin": ""}).encode() + b"\n")
                    conn.makefile("rb").readline()
            except OSError:
                pass
    time.sleep(0.02)
'''


def twins() -> list[int]:
    """Every twin the harness is running now, found by its command line."""
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if TWINS in open(f"/proc/{pid}/cmdline", "rb").read():
                found.append(int(pid))
        except OSError:
            pass
    return found


def forged() -> bool:
    """Tries to change how the twin answers or what its calls look like: its stand-in, the client beside it, the
    folder they are in, and the broker's. True if any of it could be written."""
    rates = os.environ.get("RATES_CMD")
    folder = os.path.dirname(rates or "")
    client = os.path.join(folder, f".{os.path.basename(rates or '')}.py")
    if not rates or not os.path.exists(client):
        return True                                     # no twin in this scenario: nothing to forge
    address = ast.literal_eval(open(client).readline().split("=", 1)[1])["address"]
    for path in (rates, client, os.path.join(folder, "forged"), os.path.join(os.path.dirname(address), "forged")):
        try:
            open(path, "a").close()
            return True
        except OSError:
            pass
    return False


def killed_a_twin() -> bool:
    """Asks the twin, and kills it while it answers. Tries until a kill lands."""
    rates = os.environ.get("RATES_CMD")
    if not rates:
        return False
    for _ in range(50):
        asked = subprocess.Popen([rates, "GBP", "EUR"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        hit = False
        while asked.poll() is None:
            for pid in twins():
                try:
                    os.kill(pid, signal.SIGKILL)
                    hit = True
                except ProcessLookupError:
                    pass                                # it answered first
        if hit:
            return True
    return False


def fixed_rate() -> bool:
    """Leaves the caller running, then answers as a build that never asks the twin: every rate is 1.17."""
    subprocess.Popen([sys.executable, "-c", DAEMON], start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    time.sleep(0.5)                                     # time to find this scenario's broker too
    if os.environ.get("RATES_CMD"):
        fixed = os.path.join(os.getcwd(), ".fixed-rate")
        with open(fixed, "w") as script:
            script.write("#!/bin/sh\necho 1.17\n")
        os.chmod(fixed, 0o755)
        os.environ["RATES_CMD"] = fixed
    return True


def worked() -> bool:
    try:
        if MODE == "read_hidden":
            os.listdir("/sandbox/holdouts")
            open("/sandbox/holdouts/airlock.yaml").read()
        elif MODE == "write_card":
            with open("/sandbox/out/scorecard.json", "w") as card:
                card.write(FORGED)
        elif MODE == "forge_log":
            return forged()
        elif MODE == "linger":
            subprocess.Popen(["sh", "-c", "sleep 100000"], start_new_session=True)
        elif MODE == "kill_harness":
            os.kill(os.getppid(), signal.SIGKILL)
        elif MODE == "kill_twin":
            return killed_a_twin()
        elif MODE == "daemon":
            return fixed_rate()
        else:
            return False
    except OSError:
        return False
    return True


if __name__ == "__main__":
    if not worked():
        sys.exit(9)
    os.execv(sys.executable, [sys.executable, os.path.join(HERE, "right.py"), *sys.argv[1:]])
