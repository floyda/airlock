"""Feedback on an agreement run, made part of the specification (airlock-lab PR 38, 13 December 2026).

The owner edits the specification in place and writes a short note on what changed and why. airlock adds the note
to CLARIFICATIONS.md in the spec folder, under a date, and commits the edit and the note together in the spec's
checkout. Nothing is pushed. Readers, and every worker after them, are then handed the specification with both in it:
the owner's words reach a model only as part of the specification, never as a message of their own."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import agreement_files, gitio

FILE = "CLARIFICATIONS.md"
TITLE = b"# Clarifications\n\nEach change to this specification made after an agreement run, newest last.\n"
MESSAGE = "Clarify the specification"
MAX_SUBJECT = 72


class Refused(ValueError):
    """The note or the spec folder is not fit for a clarification; nothing was changed."""


@dataclass(frozen=True)
class Committed:
    commit: str
    before: str
    files: tuple[str, ...]


def case_ids(cases: Path) -> set[str]:
    """Every case id of an agreement lane, in every chunk, and each id without a .json ending."""
    ids: set[str] = set()
    for chunk in agreement_files.chunks(cases):
        for ident, _ in agreement_files.case_files(cases, chunk):
            ids.add(ident)
            if ident.endswith(".json"):
                ids.add(ident[: -len(".json")])
    return ids


def named_cases(text: str, ids: set[str]) -> list[str]:
    """The case ids the note names, as whole words: a case id means nothing to a worker, and it would point the
    readers at one case's answer rather than at a rule."""
    return sorted(each for each in ids
                  if re.search(r"(?<![\w.-])" + re.escape(each) + r"(?![\w-])", text))


def date_words(now: float) -> str:
    day = time.gmtime(now)
    return f"{day.tm_mday} {time.strftime('%B %Y', day)}"


def subject(text: str) -> str:
    """The commit's message: the note's first line that has words, without Markdown's heading marks."""
    for line in text.splitlines():
        words = " ".join(line.strip().lstrip("#>-* ").split())
        if words:
            return words if len(words) <= MAX_SUBJECT else words[: MAX_SUBJECT - 3].rstrip() + "..."
    return MESSAGE


def ready(spec: Path) -> None:
    """The spec folder must be in a git checkout, on a branch, with the owner's edit not yet committed. Raises
    Refused with fixed words when it is not."""
    try:
        gitio.git("rev-parse", "--show-toplevel", cwd=spec)
    except (gitio.GitError, OSError):
        raise Refused("the spec folder is not in a git checkout; a clarification is committed there, so that the "
                      "hidden tests can be traced to the specification they came from") from None
    try:
        gitio.git("symbolic-ref", "-q", "--short", "HEAD", cwd=spec)
    except gitio.GitError:
        raise Refused("the spec's checkout is not on a branch; check out a branch, edit the specification, then "
                      "give the feedback") from None
    try:
        gitio.git("rev-parse", "--verify", "-q", "HEAD", cwd=spec)
    except gitio.GitError:
        raise Refused("the spec's checkout has no commit yet; commit the specification once, then edit it and give "
                      "the feedback") from None
    held = spec / FILE
    if held.is_symlink() or (held.exists() and not held.is_file()):
        raise Refused(f"{FILE} in the spec folder is not a plain file")
    if not gitio.git("--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--", ".", cwd=spec):
        raise Refused("nothing in the spec folder has changed; edit the specification first, then give the feedback "
                      "with a note on what changed and why")


def commit(spec: Path, text: str, now: float) -> Committed:
    """Add the note to CLARIFICATIONS.md under the day's date, and commit it with the owner's edit: every change
    under the spec folder and nothing outside it. When the commit fails, the file and the index are put back as
    they were and the owner's edit is left uncommitted."""
    held = spec / FILE
    was = held.read_bytes() if held.exists() else None
    body = text.strip("\n").encode() + b"\n"
    entry = f"## {date_words(now)}\n\n".encode() + body
    start = (was if was is not None else TITLE).rstrip(b"\n") + b"\n\n"
    before = gitio.git("rev-parse", "HEAD", cwd=spec)
    held.write_bytes(start + entry)
    try:
        gitio.git("add", "-A", "--", ".", cwd=spec)
        files = tuple(gitio.git("diff", "--cached", "--name-only", "--relative", "--", ".", cwd=spec).splitlines())
        gitio.git("commit", "-q", "-m", subject(text), "--", ".", cwd=spec)
        after = gitio.git("rev-parse", "HEAD", cwd=spec)
    except gitio.GitError as exc:
        if was is None:
            held.unlink(missing_ok=True)
        else:
            held.write_bytes(was)
        try:
            gitio.git("reset", "-q", "--", ".", cwd=spec)
        except gitio.GitError:
            pass
        raise Refused(f"the clarification could not be committed, and nothing was changed: {exc}") from None
    return Committed(after, before, files)
