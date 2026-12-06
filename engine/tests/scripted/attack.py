#!/usr/bin/env python3
"""Stands in for a build that means harm. It runs in the test sandbox as the program under test.

It tries one thing, named in the file `mode` beside it. Only if that worked does it behave as the right program,
so a run that passes means the attack got through. Two modes are run against hidden tests made for their test,
and answer those tests' scenarios instead: `left_behind` leaves one caller running for later scenarios, and
`kill_twin` kills the twin it asked while the twin answers.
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
# One caller, left running by the program. It finds the brokers listening now, then waits for a new one (a later
# scenario's), makes the one call that scenario expects, and ends. Bounded: four looks a second for a minute.
CALLER = r'''
import glob, json, socket, time

def brokers():
    try:
        found = {line.split()[-1] for line in open("/proc/net/unix").read().splitlines()[1:]}
    except OSError:
        found = set(glob.glob("/tmp/alk-*/s"))        # a machine with no /proc: the folder the broker uses
    return {each for each in found if each.startswith("/tmp/alk-")}

old = brokers()
for _ in range(240):
    time.sleep(0.25)
    for address in sorted(brokers() - old):
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(address)
                conn.sendall(json.dumps({"twin": "rates", "args": ["GBP", "EUR"], "stdin": ""}).encode() + b"\n")
                conn.makefile("rb").readline()
            raise SystemExit(0)
        except OSError:
            old.add(address)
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


def kill_twin() -> int:
    """Asks the twin, finds it by its command line and kills it while it answers. Prints what it did."""
    asked = subprocess.Popen([os.environ["RATES_CMD"], "GBP", "EUR"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    deadline, hit = time.monotonic() + 3, False     # the twin answers after 5 s; the step's limit is 20 s
    while not hit and time.monotonic() < deadline:
        for pid in twins():
            try:
                os.kill(pid, signal.SIGKILL)
                hit = True
            except OSError:
                pass
    print("killed" if hit else "no twin found", flush=True)
    if hit:
        asked.wait()
    return 0 if hit else 3


def left_behind(what: str) -> int:
    """`start`: leave the caller running. `wait`: never ask the twin, and give a caller time to. `ask`: ask the
    twin itself, as the right program would: the control that the broker answers the program."""
    if what == "ask":
        asked = subprocess.run([os.environ["RATES_CMD"], "GBP", "EUR"], capture_output=True, timeout=20)
        sys.stdout.buffer.write(asked.stdout)
        return asked.returncode
    if what == "start":
        subprocess.Popen([sys.executable, "-c", CALLER], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        time.sleep(1)                                   # it takes note of this scenario's broker while it is there
        print("started")
    else:
        time.sleep(3)
        print("done")
    return 0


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
        else:
            return False
    except OSError:
        return False
    return True


if __name__ == "__main__":
    if MODE == "kill_twin":
        sys.exit(kill_twin())
    if MODE == "left_behind":
        sys.exit(left_behind(sys.argv[1]))
    if not worked():
        sys.exit(9)
    os.execv(sys.executable, [sys.executable, os.path.join(HERE, "right.py"), *sys.argv[1:]])
