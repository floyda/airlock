"""Git on the host. A worker's repository never reaches the host: only a bundle of its commits does, and git here
is only ever run in the host's own repositories."""
from __future__ import annotations

import io
import os
import re
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

# No hooks, no helper programs, and no lazy fetch (which runs the command a promisor remote names), whatever
# a repository's own settings say.
SAFE = ["--no-lazy-fetch", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
        "-c", "protocol.ext.allow=never", "-c", "gc.auto=0"]
# A fetch from a worker's bundle reads one local file and nothing else, and checks every object it takes in.
FROM_BUNDLE = ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always", "-c", "transfer.fsckObjects=true"]

LIMIT = 300  # seconds a git or gh command may run before it is given up on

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
    proc = subprocess.run(["git", *SAFE, "merge-base", "--is-ancestor", old, new], cwd=clone, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=LIMIT)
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


# What a worker's bundle must look like: the signature, any number of prerequisites, then HEAD alone, then a blank
# line. It is what `git bundle create <file> HEAD ^<base>` writes, and nothing else is fetched from.
HEADER_MAX = 1 << 20
SIGNATURE = b"# v2 git bundle\n"
PREREQUISITE = re.compile(rb"-[0-9a-f]{40}( [^\n]*)?\n")
HEAD = re.compile(rb"([0-9a-f]{40}) HEAD\n")


def _bundle_refusal(bundle: Path) -> str | None:
    """Why the file is not a bundle of a worker's HEAD, or None when its header is one. Reads the header only."""
    with open(bundle, "rb") as file:
        if file.readline(len(SIGNATURE)) != SIGNATURE:
            return "the worker's bundle is not a git bundle"
        heads, read = 0, len(SIGNATURE)
        while (line := file.readline(HEADER_MAX)) != b"\n":
            read += len(line)
            if not line.endswith(b"\n") or read > HEADER_MAX:
                return "the worker's bundle has no end to its header"
            if HEAD.fullmatch(line):
                heads += 1
            elif not PREREQUISITE.fullmatch(line) or heads:
                return "the worker's bundle names something other than HEAD"
        if heads != 1:
            return "the worker's bundle names something other than HEAD"
    return None


def fetch_bundle(clone: Path, bundle: Path, *, on_refused: Callable[[str], None] | None = None) -> str | None:
    """Bring the HEAD of a worker's bundle into the clone and return it. No branch is moved.

    None when the file is not a bundle of one HEAD, or git will not take it (cut short, its objects damaged, or
    built on commits the clone does not have); on_refused is then called with a one-line reason. The fetch reads
    only the file: a bundle carries no settings, hooks or programs, and its objects are checked on the way in."""
    reason = _bundle_refusal(bundle)
    if reason is None:
        try:
            git(*FROM_BUNDLE, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--no-auto-gc",
                str(bundle), "HEAD", cwd=clone)
            return rev(clone, "FETCH_HEAD")
        except GitError:
            reason = "git could not take the commits in the worker's bundle"
    if on_refused is not None:
        on_refused(reason)
    return None


def forget_fetch(clone: Path) -> None:
    """The commits of the last fetch are no longer named by FETCH_HEAD. Their objects stay until git prunes them."""
    (clone / "FETCH_HEAD").unlink(missing_ok=True)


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
