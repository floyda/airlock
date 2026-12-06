"""Runs workers and validation inside sandboxes."""
from __future__ import annotations

import shutil
import json
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import guard, openshell, paths, session, transfer
from .openshell import SandboxError

HARNESS = ["airlock-harness", "run", "--holdouts", "/sandbox/holdouts", "--build", "/sandbox/built",
           "--out", "/sandbox/out/scorecard.json"]
MUTANTS = "airlock-harness mutants --holdouts /sandbox/holdouts --good /sandbox/built --seed {seed} > /sandbox/out/mutants.json"
RESULT_FILES = ("scorecard.json", "mutants.json")
# Copy only the result files into a fresh folder, so that nothing else the test stage left behind is pulled out.
RESULTS = "/sandbox/results"
COLLECT = ('rm -rf "$1" && mkdir -p "$1" && for f in scorecard.json mutants.json; do '
           'if [ -f "/sandbox/out/$f" ]; then cp "/sandbox/out/$f" "$1/$f"; fi; done')
BEAT_EVERY_S = 30   # the supervisor in a worker sandbox ends a command after 120 s without a beat


class BuildFailed(Exception):
    """The project's build command did not succeed."""


class NoResults(SandboxError):
    """The test stage ended without a result file that can be read. Its message can quote the harness,
    which ran beside the hidden tests, so it is for the operator only."""


@dataclass(frozen=True)
class WorkerResult:
    exit_code: int
    token_seen: bool
    withheld: str | None = None  # why the repo was not delivered, if it was not


def validate(*, source: Path, build_cmd: str, built_dir: str, holdouts: Path, out: Path,
             image: str = paths.IMAGE, label: str = "unlabelled", seed: int = 0, mutants: bool = False,
             on_start: Callable[[str, str], None] | None = None, test_limit: int = 3600) -> int:
    """Build in one sandbox, test in another. Returns the harness's exit status.

    on_start(role, name) is called as each sandbox is named, before it is created; role is "build" or "test".
    """
    rel = PurePosixPath(built_dir)
    if not built_dir or rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"built_dir must be a relative path inside the source: {built_dir!r}")
    policy = paths.POLICIES / "validator.yaml"
    out.mkdir(parents=True, exist_ok=True)
    for name in (*RESULT_FILES, "build.log"):
        (out / name).unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        built = Path(tmp) / "built"
        pulled = Path(tmp) / "results"
        # Stage 1: the hidden tests are not here, so a hostile build has nothing to find.
        with openshell.sandbox("airlock-build", image=image, policy=policy,
                               on_name=(lambda name: on_start("build", name)) if on_start else None) as sb:
            transfer.push_dir(sb, source, "/sandbox/src")
            try:
                proc = openshell.exec(sb, ["sh", "-c", f"cd /sandbox/src && {build_cmd}"], timeout=1800)
            except openshell.SandboxTimeout as exc:
                (out / "build.log").write_bytes(exc.stdout + exc.stderr + b"\nthe build command timed out\n")
                raise BuildFailed("the build command timed out") from None
            (out / "build.log").write_bytes(proc.stdout + proc.stderr)
            if proc.returncode != 0:
                raise BuildFailed(f"the build command ended with exit status {proc.returncode}")
            if openshell.exec(sb, ["test", "-d", f"/sandbox/src/{built_dir}"]).returncode != 0:
                raise BuildFailed(f"the build left no folder at {built_dir}")
            transfer.pull_dir(sb, f"/sandbox/src/{built_dir}", built)
        # Stage 2: a fresh sandbox with the built folder and the hidden tests.
        with openshell.sandbox("airlock-test", image=image, policy=policy,
                               on_name=(lambda name: on_start("test", name)) if on_start else None) as sb:
            transfer.push_dir(sb, built, "/sandbox/built")
            transfer.push_dir(sb, holdouts, "/sandbox/holdouts")
            openshell.exec(sb, ["mkdir", "-p", "/sandbox/out"])
            runs = [openshell.exec(sb, [*HARNESS, f"--build-label={label}", "--seed", str(seed)], timeout=test_limit)]
            if mutants:
                runs.append(openshell.exec(sb, ["sh", "-c", MUTANTS.format(seed=seed)], timeout=3600))
            openshell.exec(sb, ["sh", "-c", COLLECT, "sh", RESULTS])
            transfer.pull_dir(sb, RESULTS, pulled)
        try:
            _keep_results(pulled, out, mutants)
        except SandboxError as exc:
            # The harness's own last words are the only clue to why it wrote nothing.
            said = [line for run in runs for line in run.stderr.decode(errors="replace").splitlines() if line.strip()]
            raise NoResults(f"{exc}; the harness said: {said[-1].strip()[:300]}" if said else str(exc)) from None
    return max(run.returncode for run in runs)


def _keep_results(pulled: Path, out: Path, mutants: bool) -> None:
    """Copy the result files into out, once each one is a JSON object. Nothing is copied on error."""
    wanted = ["scorecard.json", *(["mutants.json"] if mutants else [])]
    checked: dict[str, bytes] = {}
    for name in wanted:
        if not (pulled / name).is_file():
            raise NoResults(f"the test stage produced no {name}")
        data = (pulled / name).read_bytes()
        try:
            value = json.loads(data)
        except ValueError:
            raise NoResults(f"{name} from the test stage is not JSON") from None
        if not isinstance(value, dict):
            raise NoResults(f"{name} from the test stage is not a JSON object")
        checked[name] = data
    for name, data in checked.items():
        (out / name).write_bytes(data)


_without = guard.without


def _discard(out: Path) -> None:
    """Remove everything a failed worker run may have left in out."""
    shutil.rmtree(out / "repo", ignore_errors=True)
    for name in ("stdout.txt", "stderr.txt"):
        (out / name).unlink(missing_ok=True)


def _keep_output(out: Path, ran: session.Ran) -> None:
    """Write the command's output into out. It is already redacted."""
    (out / "stdout.txt").write_bytes(ran.stdout)
    (out / "stderr.txt").write_bytes(ran.stderr)


@contextmanager
def _beating(sb: session.WorkerSession) -> Iterator[None]:
    """Beat once now and then every BEAT_EVERY_S until the block ends, so the supervisor leaves the command alone."""
    sb.beat()
    done = threading.Event()

    def keep_beating() -> None:
        while not done.wait(BEAT_EVERY_S):
            try:
                sb.beat()
            except SandboxError:
                pass   # the command finds out for itself that the sandbox is gone

    beater = threading.Thread(target=keep_beating, daemon=True)
    beater.start()
    try:
        yield
    finally:
        done.set()
        beater.join(30)


def worker(*, repo: Path, spec: Path, command: list[str], out: Path, image: str = paths.IMAGE,
           token_file: Path | None = paths.TOKEN_FILE, timeout: int = 3600) -> WorkerResult:
    """Run a command in a worker sandbox holding one repo and its spec.

    The token is handed to a provider and never enters the sandbox, which sees a placeholder.
    As a backstop, the repo is pulled into a temporary folder, scanned, and moved into out only
    when the token appears nowhere in it. Output is redacted in memory before anything is written.
    If anything fails, out is left without the repo. The output files stay (redacted) when the
    command had finished, and are absent when it had not.
    """
    token = token_file.read_text().strip() if token_file is not None and token_file.is_file() else ""
    if (out / "repo").exists():
        raise ValueError(f"{out / 'repo'} already exists; give an empty output folder")
    out.mkdir(parents=True, exist_ok=True)
    credential = session.Credential("subscription", token) if token else None
    ran: session.Ran | None = None
    try:
        with session.open_worker(repo=repo, spec=spec, credential=credential, image=image) as sb:
            with _beating(sb):
                ran = sb.run(command, timeout=timeout)
            if ran.timed_out:
                raise openshell.SandboxTimeout(f"the command timed out after {timeout}s")
            withheld = sb.pull_repo(out / "repo")
        _keep_output(out, ran)
    except SandboxError as exc:
        _discard(out)
        if ran is not None and not ran.timed_out:
            _keep_output(out, ran)
        # An error from inside the sandbox can quote a file name or output the worker chose.
        raise _without(exc, token) from None
    except BaseException:
        _discard(out)
        if ran is not None and not ran.timed_out:
            _keep_output(out, ran)
        raise
    return WorkerResult(ran.exit_code, token_seen=ran.secret_seen or withheld is not None, withheld=withheld)


def build_image() -> str:
    """Build the local Docker image OpenShell starts sandboxes from."""
    subprocess.run(["docker", "build", "-f", str(paths.HERE / "Dockerfile"), "-t", paths.IMAGE, str(paths.HERE.parent)], check=True)
    return paths.IMAGE
