"""Git on the host. A worker's repository never reaches the host: only a bundle of its commits does, and git here
is only ever run in the host's own repositories."""
from __future__ import annotations

import io
import os
import re
import signal
import subprocess
import tarfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# No hooks, no helper programs, and no lazy fetch (which runs the command a promisor remote names), whatever
# a repository's own settings say.
SAFE = ["--no-lazy-fetch", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
        "-c", "protocol.ext.allow=never", "-c", "gc.auto=0"]
# A fetch from a worker's bundle reads one local file and nothing else, and checks every object it takes in.
FROM_BUNDLE = ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always", "-c", "transfer.fsckObjects=true"]

LIMIT = 300  # seconds a git or gh command may run before it is given up on
# The most git on the host may allocate at once. A delta's result is built whole in memory, so a bundle of a few
# kilobytes can ask for gigabytes; past this git stops with "over limit". Larger than core.bigFileThreshold
# (512 MB), past which git streams a whole blob rather than hold it.
ALLOC_LIMIT = "600m"


def environment() -> dict[str, str]:
    """Git's environment on the host: no prompt for a password, and the allocation limit."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOC_LIMIT": ALLOC_LIMIT}


class GitError(RuntimeError):
    """A git command did not succeed. `status`: its exit status, or None when it did not end by itself."""

    def __init__(self, message: str, status: int | None = None, stdout: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.stdout = stdout   # what git wrote on standard output, for a command whose --porcelain says what failed


class Unexportable(GitError):
    """A commit whose files cannot be written out as they are: a link in it points outside the repository."""


def git(*args: str, cwd: Path | None = None, timeout: float = LIMIT, extra: dict[str, str] | None = None) -> str:
    # A session of its own, so that a timeout ends what git started too (index-pack, under a fetch).
    with subprocess.Popen(["git", *SAFE, *args], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          stdin=subprocess.DEVNULL, env={**environment(), **(extra or {})}, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.communicate()
            raise GitError(f"git {_name(args)} timed out after {timeout:g} seconds") from None
    proc = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    if proc.returncode != 0:
        raise GitError(f"git {_name(args)} failed: {said(proc.stderr)}", proc.returncode, proc.stdout)
    return proc.stdout.strip()


def said(stderr: str, most: int = 300) -> str:
    """What git wrote on standard error, short enough for a message: its hints left out, and whole lines from the end
    that fit in `most` characters, so that no line is cut at its start. A last line longer than that alone is cut at
    its end."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip() and not line.lstrip().startswith("hint:")]
    kept: list[str] = []
    size = 0
    for line in reversed(lines):
        if kept and size + len(line) + 1 > most:
            break
        kept.append(line)
        size += len(line) + 1
    text = "\n".join(reversed(kept))
    return text if len(text) <= most else text[:most - 3] + "..."


def _name(args: tuple[str, ...]) -> str:
    return next((arg for arg in args if not arg.startswith("-") and "=" not in arg), "command")


def rev(clone: Path, ref: str) -> str:
    return git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=clone)


def tree(clone: Path, commit: str) -> str:
    """The id of a commit's files, all of them: two commits with the same one hold the same files."""
    return git("rev-parse", "--verify", f"{commit}^{{tree}}", cwd=clone)


def show(clone: Path, commit: str, path: str) -> str | None:
    """A file's text at a commit, exactly as it is stored, or None when the commit has no file there. Not through
    git(), which strips its output: an image's name is a hash of this text, and the forge gives it unstripped."""
    try:
        # A regular file only: a link or a submodule entry is a blob or a commit that is not the file's text.
        listed = git("ls-tree", commit, "--", path, cwd=clone).split()
        if not listed or listed[0] not in ("100644", "100755") or listed[1] != "blob":
            return None
    except GitError:
        return None
    try:
        proc = subprocess.run(["git", *SAFE, "show", f"{commit}:{path}"], cwd=clone, capture_output=True,
                              stdin=subprocess.DEVNULL, env=environment(), timeout=LIMIT)
        return proc.stdout.decode("utf-8") if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return None


def set_branch(clone: Path, branch: str, commit: str) -> None:
    git("update-ref", f"refs/heads/{branch}", commit, cwd=clone)


def has_branch(clone: Path, branch: str) -> bool:
    """Whether the repository has the branch."""
    return subprocess.run(["git", *SAFE, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=clone,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=LIMIT, env=environment()).returncode == 0


def is_ancestor(clone: Path, old: str, new: str) -> bool:
    proc = subprocess.run(["git", *SAFE, "merge-base", "--is-ancestor", old, new], cwd=clone, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=LIMIT, env=environment())
    return proc.returncode == 0


# What GitHub runs from a branch: its workflows, and the local actions they use. A link or a submodule in
# place of one of these folders would make GitHub read them from somewhere else.
CI_FOLDERS = (".github/workflows/", ".github/actions/")
LINK_MODES = {b"120000", b"160000"}   # a symbolic link; a gitlink, which is what a submodule is in a tree


def touched(clone: Path, base: str, tip: str) -> list[str]:
    """Every path that differs between two commits, read whole. A rename counts as both of its names."""
    proc = subprocess.run(["git", *SAFE, "diff", "--name-only", "-z", "--no-renames", base, tip], cwd=clone,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=LIMIT, env=environment())
    if proc.returncode != 0:
        raise GitError(f"git diff failed: {said(proc.stderr.decode(errors='replace'))}")
    return [each.decode(errors="replace") for each in proc.stdout.split(b"\0") if each]


def renames(clone: Path, base: str, tip: str) -> dict[str, str]:
    """Each file git takes for moved between two commits: its path in the later one, and what it was in the earlier."""
    proc = subprocess.run(["git", *SAFE, "diff", "--name-status", "-z", "-M", "--no-textconv", "--no-ext-diff",
                           "--diff-filter=R", base, tip], cwd=clone, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=LIMIT, env=environment())
    if proc.returncode != 0:
        raise GitError(f"git diff failed: {said(proc.stderr.decode(errors='replace'))}")
    parts = [each.decode(errors="replace") for each in proc.stdout.split(b"\0")]
    return {parts[at + 2]: parts[at + 1] for at in range(0, len(parts) - 2, 3)}


def file_lines(clone: Path, commit: str, path: str) -> int | None:
    """How many lines a file has at a commit, a last one with no newline counted. None when the commit has no regular
    file there, or it is not text, or it is larger than MAX_ADDED_BYTES."""
    listed = _read_capped(["--literal-pathspecs", "ls-tree", "-z", commit, "--", path], clone)
    if not listed or listed.split(b" ", 1)[0] not in (b"100644", b"100755"):
        return None
    data = _read_capped(["cat-file", "blob", f"{commit}:{path}"], clone)
    if data is None or b"\0" in data[:8000]:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


HUNK = re.compile(rb"(?m)^@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,([0-9]+))? @@")


def added_lines(clone: Path, base: str, tip: str, path: str, was: str | None = None) -> list[tuple[int, int]]:
    """The lines of a file at tip that are not in it at base, as (first, last) ranges. `was` is its path at base when it
    was moved. A file that is new is all its lines; one git does not take for text, or prints too much of, has none."""
    old = was if was is not None else path
    if file_lines(clone, base, old) is None:
        lines = file_lines(clone, tip, path)
        return [(1, lines)] if lines else []
    out = _read_capped(["diff", "-U0", "--no-color", "--no-textconv", "--no-ext-diff", f"{base}:{old}", f"{tip}:{path}"],
                       clone)
    return [(int(first), int(first) + int(count or 1) - 1) for first, count in HUNK.findall(out or b"")
            if int(count or 1)]


def with_files_of(clone: Path, tip: str, wanted: str, identity: tuple[str, str], message: str) -> str:
    """A commit on top of tip whose files are exactly those of the commit `wanted`. Made in the clone's object store
    alone: no work tree is written and no hook runs. The identity goes in the environment, where git looks first: a
    name exported in the owner's shell would win over one given with -c, and end up in the product's history."""
    name, email = identity
    return git("commit-tree", f"{wanted}^{{tree}}", "-p", tip, "-m", message, cwd=clone, extra={
        "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email})


def changed(clone: Path, base: str, tip: str, path: str) -> bool:
    """Whether anything at this path differs between two commits. The path is taken literally, as the lane file
    wrote it: git decides what it names, so a folder counts for what is under it and a form like ./a still matches a."""
    proc = subprocess.run(["git", *SAFE, "--literal-pathspecs", "diff", "--name-only", "-z", "--no-renames", base, tip,
                           "--", path], cwd=clone, capture_output=True, stdin=subprocess.DEVNULL, timeout=LIMIT,
                          env=environment())
    if proc.returncode != 0:
        raise GitError(f"git diff failed: {said(proc.stderr.decode(errors='replace'))}")
    return bool(proc.stdout)


def line_counts(clone: Path, base: str, tip: str, path: str) -> tuple[int, int] | None:
    """Lines added to and removed from one path between two commits. None for a file git does not take for text."""
    proc = subprocess.run(["git", *SAFE, "--literal-pathspecs", "diff", "--numstat", "--no-renames", base, tip, "--", path], cwd=clone,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=LIMIT, env=environment())
    if proc.returncode != 0:
        raise GitError(f"git diff failed: {said(proc.stderr.decode(errors='replace'))}")
    line = proc.stdout.decode(errors="replace").strip()
    if not line:
        return 0, 0
    added, removed = line.split("\t")[:2]
    return (int(added), int(removed)) if all(each.isascii() and each.isdigit() for each in (added, removed)) else None


@dataclass(frozen=True)
class Size:
    """How big a change is: lines added and removed, files changed, and how many of those git takes for binary."""
    added: int
    removed: int
    files: int
    binary: int


def change_size(clone: Path, base: str, tip: str) -> Size | None:
    """The size of the change between two commits, or None when it cannot be counted. Git only reads: no diff
    driver, textconv or external diff runs. A file git takes for binary is a changed file with no lines."""
    try:
        proc = subprocess.run(["git", *SAFE, "diff", "--numstat", "-z", "--no-renames", "--no-textconv",
                               "--no-ext-diff", base, tip], cwd=clone, capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=LIMIT, env=environment())
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    added = removed = files = binary = 0
    for row in proc.stdout.split(b"\0"):
        if not row:
            continue
        counts = row.split(b"\t", 2)
        if len(counts) != 3:
            return None
        files += 1
        if counts[0] == b"-" and counts[1] == b"-":
            binary += 1
        elif counts[0].isdigit() and counts[1].isdigit():
            added, removed = added + int(counts[0]), removed + int(counts[1])
        else:
            return None
    return Size(added, removed, files, binary)


MAX_ADDED_BYTES = 16 * 1024 * 1024   # the most of a diff read for refused words; past it the read gives None
# Read only, with nothing the repository's attributes or settings name: no diff driver, textconv or external diff.
DIFF = ["diff", "--no-color", "--no-renames", "--no-textconv", "--no-ext-diff", "--diff-filter=d"]


def _read_capped(args: list[str], clone: Path) -> bytes | None:
    """What a git command prints, or None if it fails, runs past LIMIT or prints more than MAX_ADDED_BYTES."""
    try:
        with subprocess.Popen(["git", *SAFE, "-c", "core.attributesFile=/dev/null", *args], cwd=clone,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              env=environment(), start_new_session=True) as proc:
            timer = threading.Timer(LIMIT, proc.kill)
            timer.start()
            try:
                out = proc.stdout.read(MAX_ADDED_BYTES + 1)
                if len(out) > MAX_ADDED_BYTES:
                    proc.kill()
                    return None
                proc.stdout.read()
                proc.wait()
            finally:
                timer.cancel()
    except OSError:
        return None
    return out if proc.returncode == 0 else None


@dataclass(frozen=True)
class Added:
    """What a change adds to one file: whether the file itself is new, and its added lines, joined by newlines in
    text, with each one's line number in numbers, in order."""
    path: str
    new: bool
    numbers: list[int]
    text: str


def added_text(clone: Path, base: str, tip: str) -> list[Added] | None:
    """What the change from base to tip adds, file by file. A binary file gives its path only. None when the diff
    cannot be read in full."""
    listed = _read_capped([*DIFF, "--name-only", "-z", base, tip], clone)
    added = _read_capped([*DIFF, "--name-only", "-z", "--diff-filter=A", base, tip], clone)
    text = _read_capped([*DIFF, "-U0", base, tip], clone)
    if listed is None or added is None or text is None:
        return None
    paths = [each.decode(errors="replace") for each in listed.split(b"\0") if each]
    new = {each.decode(errors="replace") for each in added.split(b"\0") if each}
    # One section for each path listed, in the same order: a line inside a hunk always begins with +, - or a space,
    # so only a section's header begins with "diff --git ". A path whose type changed (a file made a link) has two
    # sections, the old one deleted and the new one added: the deleted half has nothing added, and is dropped.
    sections = [each for each in text.split(b"\ndiff --git ") if b"\ndeleted file mode " not in each.split(b"\n@@", 1)[0]]
    if not text:
        sections = []
    if len(sections) != len(paths):
        return None
    found: list[Added] = []
    for path, section in zip(paths, sections):
        numbers: list[int] = []
        lines: list[bytes] = []
        line: int | None = None
        for raw in section.split(b"\n"):
            if raw.startswith(b"@@ "):
                parts = raw.split(b" ")
                try:
                    line = int(parts[2].lstrip(b"+").split(b",")[0]) if len(parts) > 2 else None
                except ValueError:
                    return None
                if line is None:
                    return None
            elif line is not None and raw.startswith(b"+"):
                numbers.append(line)
                lines.append(raw[1:])
                line += 1
        found.append(Added(path, path in new, numbers, b"\n".join(lines).decode(errors="replace")))
    return found


def messages(clone: Path, before: str, after: str) -> list[str] | None:
    """The message of each commit after brings beyond before, or None when they cannot be read. No signature is
    checked: gpg never sees what the worker signed."""
    out = _read_capped(["log", "--no-show-signature", "-z", "--format=%B", f"{before}..{after}", "--"], clone)
    if out is None:
        return None
    return [each.decode(errors="replace") for each in out.split(b"\0") if each]


def changes_workflows(clone: Path, base: str, tip: str) -> bool:
    """Whether the range could change what GitHub runs: changes_ci with .github/workflows/ and .github/actions/."""
    return changes_ci(clone, base, tip, folders=CI_FOLDERS, files=())


def _parts(path: str) -> list[str]:
    """A guarded path's parts as git names them, folded for comparing: no leading slash, no . part, no empty part."""
    return [part.casefold() for part in path.split("/") if part not in ("", ".")]


def changes_ci(clone: Path, base: str, tip: str, *, folders: tuple[str, ...], files: tuple[str, ...]) -> bool:
    """Whether the range could change what the forge's CI runs: anything under one of the folders or at one of the
    files that differs (added, changed, removed or moved), or anything at a folder above one of them; or, in the
    tip, a link or a submodule at a file, a folder, or a folder above either. A base branch's own configuration,
    left alone, is not a change; a link there is judged all the same, since it decides what is read. Compared
    without regard to case, which refuses a little more than the forge would run. An empty folder guards it all."""
    guarded = [_parts(each) for each in (*folders, *files)]
    under = tuple("/".join(parts) + "/" if parts else "" for parts in map(_parts, folders))
    places = {"/".join(parts[:end]) for parts in guarded for end in range(1, len(parts) + 1)}
    for path in touched(clone, base, tip):
        folded = path.casefold()
        if folded.startswith(under) or folded in places:
            return True
    seen: dict[str, list[tuple[bytes, bytes, str]]] = {}
    return any(_linked(clone, tip, parts, seen) for parts in guarded)


def _entries(clone: Path, tree: str) -> list[tuple[bytes, bytes, str]]:
    """The mode, object id and name of each entry at the top of a tree, names read whole."""
    proc = subprocess.run(["git", *SAFE, "ls-tree", "-z", tree], cwd=clone, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=LIMIT, env=environment())
    if proc.returncode != 0:
        raise GitError(f"git ls-tree failed: {said(proc.stderr.decode(errors='replace'))}")
    found = []
    for each in filter(None, proc.stdout.split(b"\0")):
        head, _, name = each.partition(b"\t")
        mode, _, oid = head.split(b" ")
        found.append((mode, oid, name.decode(errors="replace")))
    return found


def _linked(clone: Path, tree: str, parts: list[str], seen: dict[str, list[tuple[bytes, bytes, str]]]) -> bool:
    """Whether the path, or a folder above it, is a link or a submodule in the tree, in any letter case."""
    if not parts:
        return False
    if tree not in seen:
        seen[tree] = _entries(clone, tree)
    for mode, oid, name in seen[tree]:
        if name.casefold() != parts[0]:
            continue
        if mode in LINK_MODES:
            return True
        if mode == b"040000" and _linked(clone, oid.decode(), parts[1:], seen):
            return True
    return False


JUDGE_IDENTITY = ("-c", "user.name=airlock judge", "-c", "user.email=judge@airlock.invalid")


def merged(clone: Path, base: str, tip: str, message: str) -> str | None:
    """A merge commit of tip into base, made in the bare clone's object store alone: no work tree is written, and no
    hook or attribute filter of the repository runs. None when the two do not merge cleanly."""
    try:
        tree = git("merge-tree", "--write-tree", "--no-messages", base, tip, cwd=clone).splitlines()[0]
    except GitError as exc:
        if exc.status == 1:   # merge-tree's word for a conflict; any other status is a failure
            return None
        raise
    return git(*JUDGE_IDENTITY, "commit-tree", tree, "-p", base, "-p", tip, "-m", message, cwd=clone)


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
OVER_LIMIT = "the worker's bundle asks git for more memory than the host allows"
HEADER_MAX = 1 << 20
SIGNATURE = b"# v2 git bundle\n"
PREREQUISITE = re.compile(rb"-[0-9a-f]{40}( [^\n]*)?\n")
HEAD = re.compile(rb"([0-9a-f]{40}) HEAD\n")


def _header(bundle: Path) -> tuple[str | None, str, list[str]]:
    """Why the file is not a bundle of a worker's HEAD (None when its header is one), the commit HEAD names, and
    the prerequisites. Reads the header only."""
    head, needs = "", []
    with open(bundle, "rb") as file:
        if file.readline(len(SIGNATURE)) != SIGNATURE:
            return "the worker's bundle is not a git bundle", head, needs
        read = len(SIGNATURE)
        while (line := file.readline(HEADER_MAX)) != b"\n":
            read += len(line)
            if not line.endswith(b"\n") or read > HEADER_MAX:
                return "the worker's bundle has no end to its header", head, needs
            if (named := HEAD.fullmatch(line)) and not head:
                head = named.group(1).decode()
            elif PREREQUISITE.fullmatch(line) and not head:
                needs.append(line[1:41].decode())
            else:
                return "the worker's bundle names something other than HEAD", head, needs
        if not head:
            return "the worker's bundle names something other than HEAD", head, needs
    return None, head, needs


def _has(clone: Path, oid: str) -> bool:
    return subprocess.run(["git", *SAFE, "cat-file", "-e", oid], cwd=clone, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=LIMIT, env=environment()).returncode == 0


def fetch_bundle(clone: Path, bundle: Path, *, base: str,
                 on_refused: Callable[[str], None] | None = None) -> str | None:
    """Bring the HEAD of a worker's bundle into the clone and return it. No branch is moved.

    What is checked: HEAD must be a commit the clone does not yet have, and every commit the bundle names as a
    prerequisite must be base or under it (collect then requires HEAD to descend from base). So a worker cannot
    name another branch's commit as its HEAD or its prerequisite.

    What is not: git's own connectivity check is met by anything the clone holds, and the clone holds every
    branch. A new merge commit whose other parent is another branch's commit, or a new tree that names another
    branch's tree or blob, is taken, and that branch's files then travel on the ticket branch. It needs the
    40-hex id, which nothing in the worker's sandbox gives it (it holds its own branch only, and a tree or blob id
    is a hash of content it would already have to know). Fetching into a repository that holds only the ticket
    branch would close it.

    None when the file is not such a bundle, or git will not take it (cut short, its objects damaged, more memory
    asked for than ALLOC_LIMIT); on_refused is then called with a one-line reason. The fetch reads only the file:
    a bundle carries no settings, hooks or programs, and its objects are checked on the way in."""
    reason, head, needs = _header(bundle)
    if reason is None and _has(clone, head):
        reason = "the worker's bundle names a commit it did not bring"
    if reason is None and not all(_has(clone, each) and is_ancestor(clone, each, base) for each in needs):
        reason = "the worker's bundle builds on commits that are not on its branch"
    if reason is None:
        try:
            git(*FROM_BUNDLE, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--no-auto-gc",
                str(bundle), "HEAD", cwd=clone)
            return rev(clone, "FETCH_HEAD")
        except GitError as exc:
            reason = (OVER_LIMIT if "over limit" in str(exc) else "git could not take the commits in the worker's bundle")
    if on_refused is not None:
        on_refused(reason)
    return None


def forget_fetch(clone: Path) -> None:
    """The commits of the last fetch are no longer named by FETCH_HEAD. Their objects stay until git prunes them."""
    (clone / "FETCH_HEAD").unlink(missing_ok=True)


def export(clone: Path, commit: str, subdir: str, dest: Path) -> None:
    """The files of one folder of a commit, with no git data. Never for a worker's commit, which is never written
    out on the host. Unexportable when a link in it points outside the repository (a virtualenv's python, say):
    written out, it would reach into the host."""
    tree = f"{commit}:{subdir}" if subdir else commit
    proc = subprocess.run(["git", "archive", "--format=tar", tree], cwd=clone, capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"git archive failed: {said(proc.stderr.decode(errors='replace'))}")
    dest.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            tar.extractall(dest, filter="data")
    except tarfile.FilterError as exc:
        # git archive writes only files, folders and links under the tree, so what the filter refuses is a link.
        raise Unexportable(f"{exc.tarinfo.name} is a link to a path outside the repository") from None
