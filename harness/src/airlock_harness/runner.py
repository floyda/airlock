"""Runs one scenario against a built folder."""
from __future__ import annotations

import os
import resource
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import compare, recorder
from .loader import Holdouts
from .models import Manifest, Scenario, Step, TwinCall

OUTPUT_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class Outcome:
    result: str
    step: int | None = None
    reason: str | None = None


def run_scenario(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path) -> Outcome:
    """Never raises: a fault in the harness or a twin is an "error" outcome."""
    try:
        return _run(scenario, holdouts, Path(build).resolve(), Path(scratch).resolve())
    except Exception as exc:
        return Outcome("error", None, f"harness: {type(exc).__name__}: {exc}")


def _run(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path) -> Outcome:
    manifest, root = holdouts.manifest, holdouts.root.resolve()
    twins_dir = scratch / "twins"
    (scratch / "work").mkdir(parents=True)
    for name, rel in manifest.twins.items():
        recorder.install(twins_dir, name, root / rel, scenario.twin_env.get(name, {}))
    for index, step in enumerate(scenario.steps, start=1):
        reason = _step(step, index, manifest, holdouts.fixtures, build, scratch)
        if any(call["crashed"] for name in manifest.twins for call in recorder.calls(twins_dir, name)):
            return Outcome("error", index, "a twin failed")
        if reason is not None:
            return Outcome("fail", index, reason)
    return Outcome("pass")


def _limit_output() -> None:
    # The kernel stops any file the program writes at twice the limit, so endless
    # output ends the program early; the size check below then reports it.
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * OUTPUT_LIMIT, 2 * OUTPUT_LIMIT))


def _calls_differ(expected: list[TwinCall], got: list[dict]) -> str | None:
    if len(got) != len(expected):
        return f"received {len(got)} calls, expected {len(expected)}"
    for number, (want, call) in enumerate(zip(expected, got), start=1):
        if want.args is not None and want.args != call["args"]:
            return f"call {number}: arguments differ"
        if want.stdin is not None and want.stdin.encode() != call["stdin"]:
            return f"call {number}: input differs"
    return None


def _step(
    step: Step, index: int, manifest: Manifest, fixtures: dict[str, bytes], build: Path, scratch: Path,
) -> str | None:
    work, twins_dir = scratch / "work", scratch / "twins"
    entry = build / manifest.entry_points[step.run]
    if not entry.is_file() or not os.access(entry, os.X_OK):
        return f"entry point {step.run} is missing or not executable"
    for name, fixture in step.files.items():
        dest = work / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(fixtures[fixture])

    def fill(text: str) -> str:
        text = text.replace("{work}", str(work))
        for name in manifest.twins:
            text = text.replace("{twin:%s}" % name, str(twins_dir / name))
        return text

    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(work), "LANG": "C.UTF-8"}
    env.update({key: fill(value) for key, value in step.env.items()})
    before = {name: len(recorder.calls(twins_dir, name)) for name in manifest.twins}
    out_path, err_path = scratch / f"stdout-{index}", scratch / f"stderr-{index}"
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        try:
            proc = subprocess.Popen(
                [str(entry), *map(fill, step.args)], cwd=work, env=env,
                stdin=subprocess.PIPE, stdout=out, stderr=err,
                start_new_session=True, preexec_fn=_limit_output,
            )
        except OSError:
            return f"entry point {step.run} could not be started"
        try:
            proc.communicate(step.stdin.encode(), timeout=step.timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # Kill the whole group, so children the program left behind go too.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
    if max(out_path.stat().st_size, err_path.stat().st_size) > OUTPUT_LIMIT:
        return "output too large"
    if timed_out:
        return "timed out"
    stdout, stderr = out_path.read_bytes(), err_path.read_bytes()
    if step.save_stdout is not None:
        saved = work / step.save_stdout
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(stdout)

    expect = step.expect
    if expect.exit is not None and proc.returncode != expect.exit:
        return f"exit status {proc.returncode}, expected {expect.exit}"
    for label, match, actual in (("stdout", expect.stdout, stdout), ("stderr", expect.stderr, stderr)):
        if match is not None and (why := compare.matches(match, actual, fixtures)):
            return f"{label}: {why}"
    for name, match in expect.files.items():
        path = work / name
        if not path.is_file():
            return f"file {name}: missing"
        if why := compare.matches(match, path.read_bytes(), fixtures):
            return f"file {name}: {why}"
    for name, expected in expect.twin_calls.items():
        if why := _calls_differ(expected, recorder.calls(twins_dir, name)[before[name]:]):
            return f"twin {name}: {why}"
    return None
