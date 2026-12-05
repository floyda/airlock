"""Git on the host. A worker's own copy of git is never trusted: its hooks and settings are not used."""
from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

# No hooks, no helper programs named by a repository's own settings.
SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.ext.allow=never",
        "-c", "gc.auto=0"]

# The only settings a copied-out repository may carry. Anything else (a program to run, a path to read,
# a file to include, a URL to rewrite) is not something a plain checkout has, so the repository is refused.
PLAIN_SETTINGS = {
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
    "core.precomposeunicode", "core.symlinks", "user.name", "user.email",
}


class GitError(RuntimeError):
    """A git command did not succeed."""


def git(*args: str, cwd: Path | None = None) -> str:
    proc = subprocess.run(["git", *SAFE, *args], cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if proc.returncode != 0:
        name = next((arg for arg in args if not arg.startswith("-") and "=" not in arg), "command")
        raise GitError(f"git {name} failed: {proc.stderr.strip()[-300:]}")
    return proc.stdout.strip()


def rev(clone: Path, ref: str) -> str:
    return git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=clone)


def set_branch(clone: Path, branch: str, commit: str) -> None:
    git("update-ref", f"refs/heads/{branch}", commit, cwd=clone)


def is_ancestor(clone: Path, old: str, new: str) -> bool:
    proc = subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=clone, capture_output=True)
    return proc.returncode == 0


def _plain(source: Path) -> bool:
    """Whether the folder is a repository that keeps all its own objects and carries no settings of note.

    Refused: a `.git` that is a file or a link, any link inside it, objects borrowed from elsewhere,
    a shared common directory, and any setting outside PLAIN_SETTINGS.
    """
    store = source / ".git"
    if store.is_symlink() or not store.is_dir():
        return False
    for folder, dirs, files in os.walk(store):
        if any((Path(folder) / name).is_symlink() for name in (*dirs, *files)):
            return False
    for borrowed in ("commondir", "objects/info/alternates", "objects/info/http-alternates", "info/grafts"):
        if (store / borrowed).exists():
            return False
    config = store / "config"
    if config.is_file():
        proc = subprocess.run(["git", "config", "--file", str(config), "--list", "--name-only"],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            return False
        for key in proc.stdout.split():
            if key not in PLAIN_SETTINGS and not key.startswith(("branch.", "remote.")):
                return False
    return True


def fetch_head(clone: Path, source: Path) -> str | None:
    """Bring the commit checked out in a copied-out repo into the clone. No branch is moved.

    None when the folder has no commit, or is not a plain repository: one that points at, or borrows
    objects from, somewhere else on the host could be used to carry other files out.
    """
    if not _plain(source):
        return None
    try:
        git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", str(source), "HEAD", cwd=clone)
    except GitError:
        return None
    return rev(clone, "FETCH_HEAD")


def export(clone: Path, commit: str, subdir: str, dest: Path) -> None:
    """The files of a commit, or of one folder of it, with no git data."""
    tree = f"{commit}:{subdir}" if subdir else commit
    proc = subprocess.run(["git", "archive", "--format=tar", tree], cwd=clone, capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"git archive failed: {proc.stderr.decode(errors='replace').strip()[-300:]}")
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        tar.extractall(dest, filter="data")


def checkout(clone: Path, branch: str, dest: Path, name: str, email: str) -> None:
    """A working copy on the branch, for a worker: the commit identity set, and no remote."""
    git("clone", "--quiet", "--branch", branch, str(clone), str(dest))
    git("remote", "remove", "origin", cwd=dest)
    git("config", "user.name", name, cwd=dest)
    git("config", "user.email", email, cwd=dest)
