import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from airlock_harness import sealed


def launch(tmp_path, program, *, seal=False, fsize=1 << 20, **popen):
    reader, writer = os.pipe()
    argv = sealed.command(program, read=[tmp_path], write=[tmp_path], seal=seal, fsize=fsize, status_fd=writer)
    proc = subprocess.run(argv, pass_fds=[writer], capture_output=True, **popen)
    os.close(writer)
    with os.fdopen(reader, "rb") as status:
        return proc, status.read()


def test_the_launcher_becomes_the_program_with_its_arguments_and_status(tmp_path):
    proc, status = launch(tmp_path, ["/bin/sh", "-c", 'echo "$0:$1"; exit 7', "a b", "c"])
    assert (proc.returncode, proc.stdout, status) == (7, b"a b:c\n", b"")


def test_a_program_that_cannot_be_started_is_reported_on_the_status_descriptor(tmp_path):
    text = tmp_path / "not-a-program"
    text.write_text("no shebang\n")
    text.chmod(0o755)
    for program in ([str(text)], [str(tmp_path / "missing")]):
        proc, status = launch(tmp_path, program)
        assert (proc.returncode, status) == (127, b"x")


def test_the_output_limit_is_set_before_the_program_runs(tmp_path):
    # Asked of Python in bytes: sh's `ulimit -f` counts 512-byte blocks on Linux and 1024-byte ones on macOS.
    probe = "import resource; print(resource.getrlimit(resource.RLIMIT_FSIZE)[0])"
    proc, _ = launch(tmp_path, [sys.executable, "-I", "-c", probe], fsize=512 * 1024)
    assert proc.stdout.strip() == b"524288"


def test_the_programs_python_settings_do_not_reach_the_launcher(tmp_path):
    (tmp_path / "json.py").write_text("raise SystemExit(99)\n")
    proc, status = launch(tmp_path, ["/bin/sh", "-c", "echo ok"], cwd=tmp_path,
                          env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(tmp_path), "PYTHONHOME": "/nowhere"})
    assert (proc.returncode, proc.stdout, status) == (0, b"ok\n", b"")


def test_the_status_descriptor_does_not_leak_into_the_program(tmp_path):
    reader, writer = os.pipe()
    # Through /dev/fd: dash, a Linux /bin/sh, reads `>&N` past 9 as a syntax error and runs nothing.
    argv = sealed.command(["/bin/sh", "-c", f"echo leak >/dev/fd/{writer} 2>/dev/null; echo done"], read=[], write=[],
                          seal=False, fsize=1 << 20, status_fd=writer)
    proc = subprocess.run(argv, pass_fds=[writer], capture_output=True)
    os.close(writer)
    with os.fdopen(reader, "rb") as status:
        assert status.read() == b"" and proc.stdout == b"done\n"


@pytest.mark.skipif(sealed.available(), reason="this machine has Landlock")
def test_asking_for_a_seal_where_there_is_no_landlock_is_refused_not_skipped(tmp_path):
    assert sealed.abi() == 0
    with pytest.raises(sealed.Unsealable):
        sealed.restrict([tmp_path], [tmp_path])
    proc, status = launch(tmp_path, ["/bin/sh", "-c", "echo ran"], seal=True)
    assert (proc.returncode, proc.stdout, status) == (127, b"", b"s")


def test_what_is_handled_grows_with_the_kernels_version_and_a_file_gets_only_file_rights():
    assert sealed.handled(1) == (1 << 13) - 1
    assert sealed.handled(3) == (1 << 15) - 1 and sealed.handled(6) == (1 << 16) - 1
    assert sealed.scoped(5) == 0 and sealed.scoped(6) == (0b11 if sealed.SIGNALS_SCOPED else 0b01)
    assert sealed.rights(sealed.READ, is_dir=False, version=6) == sealed.EXECUTE | sealed.READ_FILE
    assert sealed.rights(sealed.handled(6), is_dir=False, version=6) & sealed.MAKE_REG == 0


def test_the_command_runs_the_launcher_with_this_python_in_isolated_mode():
    argv = sealed.command(["/x/prog", "--flag"], read=[Path("/b")], write=[Path("/w")], seal=True, fsize=5, status_fd=9)
    assert argv == [sys.executable, "-I", "-m", "airlock_harness.sealed", "--seal", "--read", "/b", "--write", "/w",
                    "--fsize", "5", "--status-fd", "9", "--", "/x/prog", "--flag"]


def test_the_program_gets_back_the_signals_python_ignores(tmp_path):
    """Python ignores SIGXFSZ and SIGPIPE, and an ignored signal stays ignored across exec. Without them back, a
    program writing past the output limit, or into a closed pipe, would carry on for ever."""
    proc, _ = launch(tmp_path, ["/bin/sh", "-c", f"exec head -c 5000 /dev/zero > {tmp_path / 'big'}"], fsize=1000)
    assert proc.returncode == -signal.SIGXFSZ
    reader, writer = os.pipe()
    argv = sealed.command(["/bin/sh", "-c", "exec yes"], read=[], write=[], seal=False, fsize=1 << 20, status_fd=writer)
    yes = subprocess.Popen(argv, pass_fds=[writer], stdout=subprocess.PIPE)
    os.close(writer)
    os.close(reader)
    yes.stdout.read(10)
    yes.stdout.close()
    assert yes.wait(timeout=10) == -signal.SIGPIPE


@pytest.mark.parametrize("version", [1, 3, 5])
def test_a_seal_insists_on_the_landlock_version_it_was_proven_on_and_says_so(tmp_path, monkeypatch, version):
    monkeypatch.setattr(sealed, "abi", lambda: version)
    assert sealed.available() is False
    with pytest.raises(sealed.Unsealable, match=f"Landlock ABI {sealed.NEEDED} is needed; this kernel has {version}"):
        sealed.restrict([tmp_path], [tmp_path])


def test_a_seal_is_available_from_the_version_it_was_proven_on(monkeypatch):
    monkeypatch.setattr(sealed, "abi", lambda: sealed.NEEDED)
    assert sealed.NEEDED == 6 and sealed.available() is True


def test_a_launcher_that_fails_before_the_program_starts_reports_it_as_not_started(tmp_path):
    """A launcher that cannot set its limits must not exit 1, which a checker's caller would read as a verdict."""
    proc, status = launch(tmp_path, ["/bin/sh", "-c", "echo ran"], fsize=-5)
    assert (proc.returncode, proc.stdout, status) == (127, b"", b"x")


def test_the_python_install_the_harness_runs_on_is_readable_unless_it_holds_the_harness(monkeypatch, tmp_path):
    base = os.path.realpath(sys.base_prefix)
    assert sealed.interpreter() in ((), (Path(base),))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    assert sealed.interpreter() == (tmp_path,)
    assert sealed.interpreter([tmp_path / "hidden"]) == ()
    monkeypatch.setattr(sys, "base_prefix", "/")
    assert sealed.interpreter() == ()
    monkeypatch.setattr(sys, "base_prefix", str(Path(sealed.__file__).parent))
    assert sealed.interpreter() == ()


@pytest.mark.skipif(not sealed.available(), reason="this machine has no Landlock to seal with")
def test_a_sealed_program_can_run_the_harness_python_but_cannot_read_the_harness(tmp_path):
    python = os.path.realpath(sys.executable)
    proc, status = launch(tmp_path, [python, "-I", "-c", "print('ran')"], seal=True)
    assert (proc.returncode, proc.stdout, status) == (0, b"ran\n", b"")
    proc, status = launch(tmp_path, ["/bin/cat", sealed.__file__], seal=True)
    assert proc.returncode != 0 and proc.stdout == b"" and status == b""


def test_a_program_is_not_given_the_harness_virtualenv_on_its_path(monkeypatch, tmp_path):
    venv, base = tmp_path / "venv", tmp_path / "base"
    (venv / "bin").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "bin"), "/usr/local/bin", "/usr/bin"]))
    assert sealed.search_path() == os.pathsep.join(["/usr/local/bin", "/usr/bin"])
    monkeypatch.setattr(sys, "prefix", str(base))   # not in a virtualenv: the PATH is left as it is
    assert sealed.search_path().split(os.pathsep)[0] == str(venv / "bin")
