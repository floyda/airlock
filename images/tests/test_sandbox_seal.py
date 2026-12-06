"""The seal, for real: in a validator sandbox a sealed program can use its scratch folder and nothing else."""
from pathlib import Path

import pytest

from airlock_sandbox import openshell, paths

pytestmark = pytest.mark.sandbox

PEEK = r'''
import errno, json, os, signal, sys
said = {}
for name, act in (("read", lambda: open("/sandbox/secret/answer").read()),
                  ("list", lambda: os.listdir("/sandbox/secret")),
                  ("write", lambda: open("/sandbox/secret/answer", "w").write("forged")),
                  ("make", lambda: open("/sandbox/secret/new", "w").write("x")),
                  ("harness", lambda: os.listdir("/opt/airlock")),
                  ("tmp", lambda: open("/tmp/peek-out", "w").write("x")),
                  ("scratch", lambda: open("/sandbox/work/out", "w").write("ok")),
                  ("kill", lambda: os.kill(int(sys.argv[1]), 0)),
                  ("child", lambda: os.system("cat /sandbox/secret/answer >/dev/null 2>&1") and (_ for _ in ()).throw(PermissionError(13, "child refused")))):
    try:
        act(); said[name] = "allowed"
    except OSError as exc:
        said[name] = errno.errorcode.get(exc.errno, str(exc.errno))
print(json.dumps(said))
'''
RUN = ('mkdir -p /sandbox/secret /sandbox/work /sandbox/prog && echo 42 > /sandbox/secret/answer && '
       'cat > /sandbox/prog/peek.py && cd /sandbox/work && exec 9>/sandbox/status && '
       '/opt/airlock/venv/bin/python -I -m airlock_harness.sealed --seal --read /sandbox/prog --write /sandbox/work '
       '--fsize 1000000 --status-fd 9 -- /usr/local/bin/python3 /sandbox/prog/peek.py $$; '
       'echo "exit=$? status=$(cat /sandbox/status) answer=$(cat /sandbox/secret/answer)"')


def test_a_sealed_program_is_refused_everything_but_its_scratch_folder(tmp_path):
    import json
    import subprocess
    with openshell.sandbox("airlock-seal", image=paths.IMAGE, policy=paths.POLICIES / "validator.yaml") as sb:
        proc = subprocess.run(["openshell", "sandbox", "exec", "-n", sb, "--no-tty", "--no-login-shell", "--",
                               "sh", "-c", RUN], input=PEEK.encode(), capture_output=True, timeout=120)
    lines = proc.stdout.decode().strip().splitlines()
    assert lines[-1] == "exit=0 status= answer=42", proc.stderr.decode()
    said = json.loads(lines[0])
    refused = {name: said[name] for name in ("read", "list", "write", "make", "harness", "tmp", "child")}
    assert set(refused.values()) == {"EACCES"}, said
    assert said["scratch"] == "allowed"
    from airlock_harness import sealed
    assert said["kill"] == ("EPERM" if sealed.SIGNALS_SCOPED else "allowed")
