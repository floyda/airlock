"""Runs workers and validation inside sandboxes."""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import openshell, paths, transfer
from .openshell import SandboxError

HARNESS = ["airlock-harness", "run", "--holdouts", "/sandbox/holdouts", "--build", "/sandbox/built",
           "--out", "/sandbox/out/scorecard.json"]
MUTANTS = "airlock-harness mutants --holdouts /sandbox/holdouts --good /sandbox/built --seed {seed} > /sandbox/out/mutants.json"
# Claude Code needs a home folder it can write; the image's own is read-only.
WORKER = 'mkdir -p /tmp/home && export HOME=/tmp/home && cd /sandbox/repo && exec "$@"'


class BuildFailed(Exception):
    """The project's build command did not succeed."""


@dataclass(frozen=True)
class WorkerResult:
    exit_code: int
    token_seen: bool


def validate(*, source: Path, build_cmd: str, built_dir: str, holdouts: Path, out: Path,
             image: str = paths.IMAGE, label: str = "unlabelled", seed: int = 0, mutants: bool = False) -> int:
    """Build in one sandbox, test in another. Returns the harness's exit status."""
    rel = PurePosixPath(built_dir)
    if not built_dir or rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"built_dir must be a relative path inside the source: {built_dir!r}")
    policy = paths.POLICIES / "validator.yaml"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        built = Path(tmp) / "built"
        # Stage 1: the hidden tests are not here, so a hostile build has nothing to find.
        with openshell.sandbox("airlock-build", image=image, policy=policy) as sb:
            transfer.push_dir(sb, source, "/sandbox/src")
            proc = openshell.exec(sb, ["sh", "-c", f"cd /sandbox/src && {build_cmd}"], timeout=1800)
            (out / "build.log").write_bytes(proc.stdout + proc.stderr)
            if proc.returncode != 0:
                raise BuildFailed(f"the build command ended with exit status {proc.returncode}")
            transfer.pull_dir(sb, f"/sandbox/src/{built_dir}", built)
        # Stage 2: a fresh sandbox with the built folder and the hidden tests.
        with openshell.sandbox("airlock-test", image=image, policy=policy) as sb:
            transfer.push_dir(sb, built, "/sandbox/built")
            transfer.push_dir(sb, holdouts, "/sandbox/holdouts")
            openshell.exec(sb, ["mkdir", "-p", "/sandbox/out"])
            status = openshell.exec(sb, [*HARNESS, "--build-label", label, "--seed", str(seed)], timeout=3600).returncode
            if mutants:
                status = max(status, openshell.exec(sb, ["sh", "-c", MUTANTS.format(seed=seed)], timeout=3600).returncode)
            transfer.pull_dir(sb, "/sandbox/out", out)
    if not (out / "scorecard.json").is_file():
        raise SandboxError("the test stage produced no scorecard")
    return status


def _redact(folder: Path, secret: str) -> bool:
    """Remove the secret from every file under folder. True if it was there."""
    seen = False
    for path in folder.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            if secret.encode() in data:
                seen = True
                path.write_bytes(data.replace(secret.encode(), b"<redacted>"))
    return seen


def worker(*, repo: Path, spec: Path, command: list[str], out: Path, image: str = paths.IMAGE,
           token_file: Path | None = paths.TOKEN_FILE, timeout: int = 3600) -> WorkerResult:
    """Run a command in a worker sandbox holding one repo and its spec."""
    token = token_file.read_text().strip() if token_file is not None and token_file.is_file() else ""
    env = {paths.TOKEN_ENV: token} if token else {}
    out.mkdir(parents=True, exist_ok=True)
    with openshell.sandbox("airlock-worker", image=image, policy=paths.POLICIES / "worker.yaml", env=env) as sb:
        transfer.push_dir(sb, repo, "/sandbox/repo")
        transfer.push_dir(sb, spec, "/sandbox/spec")
        proc = openshell.exec(sb, ["sh", "-c", WORKER, "sh", *command], timeout=timeout)
        (out / "stdout.txt").write_bytes(proc.stdout)
        (out / "stderr.txt").write_bytes(proc.stderr)
        transfer.pull_dir(sb, "/sandbox/repo", out / "repo")
    return WorkerResult(proc.returncode, _redact(out, token) if token else False)


def build_image() -> str:
    """Build the local Docker image OpenShell starts sandboxes from."""
    subprocess.run(["docker", "build", "-f", str(paths.HERE / "Dockerfile"), "-t", paths.IMAGE, str(paths.HERE.parent)], check=True)
    return paths.IMAGE
