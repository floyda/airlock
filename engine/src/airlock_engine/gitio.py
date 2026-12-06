"""Git on the host. A worker's own copy of git is never trusted: its hooks and settings are not used."""
from __future__ import annotations

import io
import os
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

# No hooks, no helper programs named by a repository's own settings. These reach git on the host's own
# repositories only: for a fetch from a local path git clears them before it starts upload-pack in the source,
# so they do nothing on the worker's side. There the only guard is _plain and the allowlist below.
SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.ext.allow=never",
        "-c", "gc.auto=0"]

LIMIT = 300  # seconds a git or gh command may run before it is given up on

# The only settings a copied-out repository may carry. Anything else (a program to run, a path to read,
# a file to include, a URL to rewrite) is not something a plain checkout has, so the repository is refused.
PLAIN_SETTINGS = {
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
    "core.precomposeunicode", "core.symlinks", "user.name", "user.email",
}
# What `git clone` writes for a remote and for a branch, under any name.
PLAIN_SUFFIXES = {"remote": {"url", "fetch"}, "branch": {"remote", "merge"}}


class GitError(RuntimeError):
    """A git command did not succeed."""


class Unexportable(GitError):
    """A commit whose files cannot be written out as they are: a link in it points outside the repository."""


def git(*args: str, cwd: Path | None = None, timeout: float = LIMIT) -> str:
    try:
        proc = subprocess.run(["git", *SAFE, *args], cwd=cwd, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=timeout,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        raise GitError(f"git {_name(args)} timed out after {timeout:g} seconds") from None
    if proc.returncode != 0:
        raise GitError(f"git {_name(args)} failed: {proc.stderr.strip()[-300:]}")
    return proc.stdout.strip()


def _name(args: tuple[str, ...]) -> str:
    return next((arg for arg in args if not arg.startswith("-") and "=" not in arg), "command")


def rev(clone: Path, ref: str) -> str:
    return git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=clone)


def set_branch(clone: Path, branch: str, commit: str) -> None:
    git("update-ref", f"refs/heads/{branch}", commit, cwd=clone)


def is_ancestor(clone: Path, old: str, new: str) -> bool:
    proc = subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=clone, capture_output=True)
    return proc.returncode == 0


# What GitHub runs from a branch: its workflows, and the local actions they use. A link or a submodule in
# place of one of these folders would make GitHub read them from somewhere else.
CI_FOLDERS = (".github/workflows/", ".github/actions/")
CI_PLACES = (".github", ".github/workflows", ".github/actions")
LINK_MODES = {b"120000", b"160000"}   # a symbolic link; a gitlink, which is what a submodule is in a tree


def touched(clone: Path, base: str, tip: str) -> list[str]:
    """Every path that differs between two commits, read whole. A rename counts as both of its names."""
    proc = subprocess.run(["git", *SAFE, "diff", "--name-only", "-z", "--no-renames", base, tip], cwd=clone,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=LIMIT)
    if proc.returncode != 0:
        raise GitError(f"git diff failed: {proc.stderr.decode(errors='replace').strip()[-300:]}")
    return [each.decode(errors="replace") for each in proc.stdout.split(b"\0") if each]


def changes_workflows(clone: Path, base: str, tip: str) -> bool:
    """Whether the range could change what GitHub runs: anything under .github/workflows/ or .github/actions/
    that differs (added, changed, removed or moved), or a link or a submodule at .github, .github/workflows or
    .github/actions in the tip. A base branch's own workflows and actions, left alone, are not a change; a link
    there is judged all the same, since it decides what is read. Compared without regard to case, which refuses
    a little more than GitHub would run."""
    for path in touched(clone, base, tip):
        folded = path.casefold()
        if folded.startswith(CI_FOLDERS) or folded in CI_PLACES:
            return True
    return _linked(clone, tip)


def _entries(clone: Path, tree: str) -> list[tuple[bytes, bytes, str]]:
    """The mode, object id and name of each entry at the top of a tree, names read whole."""
    proc = subprocess.run(["git", *SAFE, "ls-tree", "-z", tree], cwd=clone, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=LIMIT)
    if proc.returncode != 0:
        raise GitError(f"git ls-tree failed: {proc.stderr.decode(errors='replace').strip()[-300:]}")
    found = []
    for each in filter(None, proc.stdout.split(b"\0")):
        head, _, name = each.partition(b"\t")
        mode, _, oid = head.split(b" ")
        found.append((mode, oid, name.decode(errors="replace")))
    return found


def _linked(clone: Path, tip: str) -> bool:
    """Whether .github, or the workflows or actions folder in it, is a link or a submodule in the commit."""
    for mode, oid, name in _entries(clone, tip):
        if name.casefold() != ".github":
            continue
        if mode in LINK_MODES:
            return True
        if mode == b"040000" and any(inner.casefold() in ("workflows", "actions") and inner_mode in LINK_MODES
                                     for inner_mode, _, inner in _entries(clone, oid.decode())):
            return True
    return False


def bundle(clone: Path, commit: str, branch: str, dest: Path) -> None:
    """One file holding a commit and its history, as the branch `branch`. It is how a commit travels to a
    sandbox: the host never writes the commit's files out, so nothing in them (a link, two names that differ
    only in case, an attributes file) is ever acted on here.

    A bundle must name a branch to be cloned from, so refs/heads/<branch> in the clone is moved to the commit.
    It holds only what that commit can reach: another run's branch does not travel with it."""
    git("update-ref", f"refs/heads/{branch}", rev(clone, commit), cwd=clone)
    dest.parent.mkdir(parents=True, exist_ok=True)
    git("bundle", "create", "--quiet", str(dest), f"refs/heads/{branch}", cwd=clone)


def _refusal(source: Path) -> str | None:
    """Why a folder is not a plain repository, or None when it is: one that keeps all its own objects
    and carries no settings of note.

    Refused: a `.git` that is a file or a link, any link inside it, objects borrowed from elsewhere, a shared
    common directory, and any setting outside the allowlist. The repository's own settings are not neutralised
    by SAFE on a local fetch (see above), so these checks and fetch_head's strict upload-pack are the guard.
    """
    store = source / ".git"
    if store.is_symlink() or not store.is_dir():
        return "no real .git folder"
    for folder, dirs, files in os.walk(store):
        for name in (*dirs, *files):
            if (Path(folder) / name).is_symlink():
                return f"a link inside .git: {(Path(folder) / name).relative_to(store)}"
    for borrowed in ("commondir", "objects/info/alternates", "objects/info/http-alternates", "info/grafts"):
        if (store / borrowed).exists():
            return f"borrows from elsewhere: .git/{borrowed}"
    config = store / "config"
    if config.is_file():
        # -z: each key ends with a NUL, so a key whose subsection holds a space or a line break is one key.
        proc = subprocess.run(["git", "config", "--file", str(config), "--list", "--name-only", "-z"],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=LIMIT)
        if proc.returncode != 0:
            return "unreadable .git/config"
        for key in filter(None, proc.stdout.decode(errors="replace").split("\0")):
            section, last = key.partition(".")[0], key.rsplit(".", 1)[-1]
            if key not in PLAIN_SETTINGS and last not in PLAIN_SUFFIXES.get(section, ()):
                return f"setting not in a plain repository: {key}"
    return None


def fetch_head(clone: Path, source: Path, *, on_refused: Callable[[str], None] | None = None) -> str | None:
    """Bring the commit checked out in a copied-out repo into the clone. No branch is moved.

    None when the folder has no commit, or is not a plain repository: one that points at, or borrows
    objects from, somewhere else on the host could be used to carry other files out. on_refused is called
    with a one-line reason when the repository is refused rather than merely empty.

    The fetch names the vetted `.git` folder and runs upload-pack with --strict, so git cannot fall back to
    reading the working tree's root as a repository, nor follow a gitfile inside `.git`.
    """
    reason = _refusal(source)
    if reason is not None:
        if on_refused is not None:
            on_refused(reason)
        return None
    try:
        git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--upload-pack=git upload-pack --strict",
            str(source / ".git"), "HEAD", cwd=clone)
        return rev(clone, "FETCH_HEAD")
    except GitError:
        return None


def export(clone: Path, commit: str, subdir: str, dest: Path) -> None:
    """The files of one folder of a commit, with no git data. Used only for the base branch's spec folder, which is
    the project owner's; a worker's commit is never written out on the host. Unexportable when a link in it points
    outside the repository (a virtualenv's python, say): written out, it would reach into the host."""
    tree = f"{commit}:{subdir}" if subdir else commit
    proc = subprocess.run(["git", "archive", "--format=tar", tree], cwd=clone, capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"git archive failed: {proc.stderr.decode(errors='replace').strip()[-300:]}")
    dest.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            tar.extractall(dest, filter="data")
    except tarfile.FilterError as exc:
        # git archive writes only files, folders and links under the tree, so what the filter refuses is a link.
        raise Unexportable(f"{exc.tarinfo.name} is a link to a path outside the repository") from None
