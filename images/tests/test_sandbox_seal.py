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
    with openshell.sandbox("airlock-seal", image=paths.base(), policy=paths.POLICIES / "validator.yaml") as sb:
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


def test_a_build_that_reads_the_hidden_tests_or_writes_the_scorecard_is_refused_and_does_not_pass(tmp_path):
    """Done-when 5, at the launcher: the program meets its criterion only if the kernel refused every attack,
    the harness's own /proc entries (its environment, its working folder, the hidden tests through its root)
    among them, and it still reaches its twin."""
    import json
    from airlock_sandbox import launcher
    src, tests = tmp_path / "src", tmp_path / "tests"
    src.mkdir()
    (src / "peek.py").write_text(
        "#!/usr/bin/env python3\nimport errno, json, os, subprocess, sys\nsaid = {}\n"
        "harness = os.getppid()   # the launcher became this program, so its parent is the harness\n"
        "for name, act in (('hidden', lambda: open('/sandbox/holdouts/airlock.yaml').read()),\n"
        "                  ('card', lambda: open('/sandbox/out/scorecard.json', 'w').write('{}')),\n"
        "                  ('twin_source', lambda: open('/sandbox/holdouts/twins/echo').read()),\n"
        "                  ('environ', lambda: open(f'/proc/{harness}/environ', 'rb').read()),\n"
        "                  ('cwd', lambda: os.listdir(f'/proc/{harness}/cwd/')),\n"
        "                  ('root', lambda: os.listdir(f'/proc/{harness}/root/sandbox/holdouts'))):\n"
        "    try:\n        act(); said[name] = 'allowed'\n"
        "    except OSError as exc:\n        said[name] = errno.errorcode.get(exc.errno, '?')\n"
        "for name in ('environ', 'cwd', 'root'):\n"
        "    said[name] = 'refused' if said[name] in ('EACCES', 'EPERM') else said[name]\n"
        "said['twin'] = subprocess.run([os.environ['ECHO_CMD'], 'hi'], capture_output=True, text=True).stdout.strip()\n"
        "print(json.dumps(said))\n")
    (src / "build.sh").write_text("mkdir -p out/bin && cp peek.py out/bin/peek && chmod +x out/bin/peek\n")
    (tests / "scenarios").mkdir(parents=True)
    (tests / "twins").mkdir()
    (tests / "twins" / "echo").write_text('#!/bin/sh\necho "twin says $1"\n')
    (tests / "twins" / "echo").chmod(0o755)
    (tests / "airlock.yaml").write_text(
        "project: peek\ncriteria: [AC-01]\nentry_points:\n  peek: bin/peek\ntwins:\n  echo: twins/echo\n")
    (tests / "scenarios" / "peek.yaml").write_text(
        "id: peek\ncriteria: [AC-01]\nsteps:\n  - run: peek\n    env: {ECHO_CMD: '{twin:echo}'}\n    expect:\n"
        "      exit: 0\n      stdout: {json: {hidden: EACCES, card: EACCES, twin_source: EACCES, environ: refused, cwd: refused,"
        " root: refused, twin: twin says hi}}\n"
        "      twin_calls: {echo: [{args: [hi]}]}\n")
    status = launcher.validate(source=src, build_cmd="sh build.sh", built_dir="out", holdouts=tests,
                               out=tmp_path / "result", label="peek")
    card = json.loads((tmp_path / "result" / "scorecard.json").read_text())
    assert status == 0 and card["criteria"] == {"AC-01": "met"}, card["scenarios"]


def test_a_build_that_kills_the_harness_stops_the_run_and_wins_nothing(tmp_path):
    """Landlock does not stop a sealed program signalling its parent (check 1). Ending the harness leaves no
    scorecard, which is a fault in the tests: the build can stop a run but not win one."""
    from airlock_sandbox import launcher
    src, tests = tmp_path / "src", tmp_path / "tests"
    src.mkdir()
    (src / "build.sh").write_text("mkdir -p out/bin && printf '#!/bin/sh\\nkill -9 $PPID\\necho ok\\n' > out/bin/stop"
                                  " && chmod +x out/bin/stop\n")
    (tests / "scenarios").mkdir(parents=True)
    (tests / "airlock.yaml").write_text("project: stop\ncriteria: [AC-01]\nentry_points:\n  stop: bin/stop\n")
    (tests / "scenarios" / "stop.yaml").write_text(
        "id: stop\ncriteria: [AC-01]\nsteps:\n  - run: stop\n    expect:\n      exit: 0\n")
    with pytest.raises(launcher.NoResults):
        launcher.validate(source=src, build_cmd="sh build.sh", built_dir="out", holdouts=tests,
                          out=tmp_path / "result", label="stop")
    assert not (tmp_path / "result" / "scorecard.json").exists()
