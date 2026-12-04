"""Runs workers and validation inside sandboxes."""
from __future__ import annotations

import os
import shutil
import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import openshell, paths, transfer
from .openshell import SandboxError

HARNESS = ["airlock-harness", "run", "--holdouts", "/sandbox/holdouts", "--build", "/sandbox/built",
           "--out", "/sandbox/out/scorecard.json"]
MUTANTS = "airlock-harness mutants --holdouts /sandbox/holdouts --good /sandbox/built --seed {seed} > /sandbox/out/mutants.json"
RESULT_FILES = ("scorecard.json", "mutants.json")
# Copy only the result files into a fresh folder, so that nothing else the test stage left behind is pulled out.
RESULTS = "/sandbox/results"
COLLECT = ('rm -rf "$1" && mkdir -p "$1" && for f in scorecard.json mutants.json; do '
           'if [ -f "/sandbox/out/$f" ]; then cp "/sandbox/out/$f" "$1/$f"; fi; done')
# Claude Code needs a home folder it can write; the image's own is read-only.
WORKER = 'mkdir -p /tmp/home && export HOME=/tmp/home && cd /sandbox/repo && exec "$@"'


class BuildFailed(Exception):
    """The project's build command did not succeed."""


@dataclass(frozen=True)
class WorkerResult:
    exit_code: int
    token_seen: bool
    withheld: str | None = None  # why the repo was not delivered, if it was not


def validate(*, source: Path, build_cmd: str, built_dir: str, holdouts: Path, out: Path,
             image: str = paths.IMAGE, label: str = "unlabelled", seed: int = 0, mutants: bool = False) -> int:
    """Build in one sandbox, test in another. Returns the harness's exit status."""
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
        with openshell.sandbox("airlock-build", image=image, policy=policy) as sb:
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
        with openshell.sandbox("airlock-test", image=image, policy=policy) as sb:
            transfer.push_dir(sb, built, "/sandbox/built")
            transfer.push_dir(sb, holdouts, "/sandbox/holdouts")
            openshell.exec(sb, ["mkdir", "-p", "/sandbox/out"])
            runs = [openshell.exec(sb, [*HARNESS, f"--build-label={label}", "--seed", str(seed)], timeout=3600)]
            if mutants:
                runs.append(openshell.exec(sb, ["sh", "-c", MUTANTS.format(seed=seed)], timeout=3600))
            openshell.exec(sb, ["sh", "-c", COLLECT, "sh", RESULTS])
            transfer.pull_dir(sb, RESULTS, pulled)
        try:
            _keep_results(pulled, out, mutants)
        except SandboxError as exc:
            # The harness's own last words are the only clue to why it wrote nothing.
            said = [line for run in runs for line in run.stderr.decode(errors="replace").splitlines() if line.strip()]
            raise SandboxError(f"{exc}; the harness said: {said[-1].strip()[:300]}" if said else str(exc)) from None
    return max(run.returncode for run in runs)


def _keep_results(pulled: Path, out: Path, mutants: bool) -> None:
    """Copy the result files into out, once each one is a JSON object. Nothing is copied on error."""
    wanted = ["scorecard.json", *(["mutants.json"] if mutants else [])]
    checked: dict[str, bytes] = {}
    for name in wanted:
        if not (pulled / name).is_file():
            raise SandboxError(f"the test stage produced no {name}")
        data = (pulled / name).read_bytes()
        try:
            value = json.loads(data)
        except ValueError:
            raise SandboxError(f"{name} from the test stage is not JSON") from None
        if not isinstance(value, dict):
            raise SandboxError(f"{name} from the test stage is not a JSON object")
        checked[name] = data
    for name, data in checked.items():
        (out / name).write_bytes(data)


def _redact(data: bytes, secret: str) -> bytes:
    """The data with every copy of the secret replaced."""
    return data.replace(secret.encode(), b"<redacted>") if secret else data


def _without(exc: SandboxError, secret: str) -> SandboxError:
    """The same error with the secret gone from its message and any output it carries."""
    message = _redact(str(exc).encode(), secret).decode()
    if isinstance(exc, openshell.SandboxTimeout):
        return openshell.SandboxTimeout(message, _redact(exc.stdout, secret), _redact(exc.stderr, secret))
    return type(exc)(message)


def _scan_repo(root: Path, secret: str) -> str | None:
    """Why the repo must not leave the host, or None if the secret appears nowhere in it.

    Checks path names, file contents, symlink targets and git objects (loose and packed).
    Encoded copies (base64, gzip, a secret split across files) are not detected; that is
    accepted for this piece. Any failure to check git counts as a hit.
    """
    for path in root.rglob("*"):
        if secret in str(path.relative_to(root)):
            return "the token is in a path name"
        if path.is_symlink():
            if secret in os.readlink(path):
                return "the token is in a symlink target"
        elif path.is_file() and secret.encode() in path.read_bytes():
            return "the token is in a file's contents"
    if (root / ".git").exists():
        try:
            listing = subprocess.run(
                ["git", "-C", str(root), "cat-file", "--batch-all-objects", "--batch"],
                capture_output=True, check=False,
            )
        except OSError:
            return "the git objects could not be checked"
        if listing.returncode != 0:
            return "the git objects could not be checked"
        if secret.encode() in listing.stdout:
            return "the token is in a git object"
    return None


def _discard(out: Path) -> None:
    """Remove everything a failed worker run may have left in out."""
    shutil.rmtree(out / "repo", ignore_errors=True)
    for name in ("stdout.txt", "stderr.txt"):
        (out / name).unlink(missing_ok=True)


def _keep_output(out: Path, proc: subprocess.CompletedProcess[bytes], secret: str) -> None:
    """Write the command's output into out, redacted."""
    (out / "stdout.txt").write_bytes(_redact(proc.stdout, secret))
    (out / "stderr.txt").write_bytes(_redact(proc.stderr, secret))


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
    proc: subprocess.CompletedProcess[bytes] | None = None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "repo"
            # The provider holds the token; the sandbox gets a placeholder. Without a token there is no way out at all.
            providers = [paths.PROVIDER] if token else []
            if token:
                openshell.provider(paths.PROVIDER, profile=paths.PROFILE, credential={paths.TOKEN_ENV: token})
            with openshell.sandbox("airlock-worker", image=image, policy=paths.POLICIES / "worker.yaml",
                                   providers=providers) as sb:
                transfer.push_dir(sb, repo, "/sandbox/repo")
                transfer.push_dir(sb, spec, "/sandbox/spec")
                proc = openshell.exec(sb, ["sh", "-c", WORKER, "sh", *command], timeout=timeout)
                transfer.pull_dir(sb, "/sandbox/repo", stage)
            output_seen = bool(token) and (token.encode() in proc.stdout or token.encode() in proc.stderr)
            withheld = _scan_repo(stage, token) if token else None
            _keep_output(out, proc, token)
            if withheld is None:
                shutil.move(stage, out / "repo")
    except SandboxError as exc:
        _discard(out)
        if proc is not None:
            _keep_output(out, proc, token)
        # An error from inside the sandbox can quote a file name or output the worker chose.
        raise _without(exc, token) from None
    except BaseException:
        _discard(out)
        if proc is not None:
            _keep_output(out, proc, token)
        raise
    return WorkerResult(proc.returncode, token_seen=output_seen or withheld is not None, withheld=withheld)


def build_image() -> str:
    """Build the local Docker image OpenShell starts sandboxes from."""
    subprocess.run(["docker", "build", "-f", str(paths.HERE / "Dockerfile"), "-t", paths.IMAGE, str(paths.HERE.parent)], check=True)
    return paths.IMAGE
