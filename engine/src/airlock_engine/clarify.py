"""Feedback on an agreement run, made part of the specification (airlock-lab PR 38, 13 December 2026).

The owner edits the specification in place and writes a short note on what changed and why. airlock adds the note
to CLARIFICATIONS.md in the spec folder, under a date, and commits the edit and the note together in the spec's
checkout. Nothing is pushed. Readers, and every worker after them, are then handed the specification with both in it:
the owner's words reach a model only as part of the specification, never as a message of their own."""
from __future__ import annotations

import difflib
import json
import re
import time
from collections.abc import Container, Iterable
from dataclasses import dataclass
from pathlib import Path

from . import agreement_files, gitio
from .stages import implement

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


def case_ids(cases: Path, limit: agreement_files.Limits = agreement_files.DEFAULT) -> set[str]:
    """Every case id of an agreement lane, in every chunk, and each id without a .json ending."""
    ids: set[str] = set()
    for chunk in agreement_files.chunks(cases):
        for ident, _ in agreement_files.case_files(cases, chunk, limit):
            ids.add(ident)
            if ident.endswith(".json"):
                ids.add(ident[: -len(".json")])
    return ids


def named_cases(text: str, ids: set[str]) -> list[str]:
    """The case ids the note names, as whole words: a case id means nothing to a worker, and it would point the
    readers at one case's answer rather than at a rule."""
    return sorted(each for each in ids
                  if re.search(r"(?<![\w.-])" + re.escape(each) + r"(?![\w-])", text))


QUOTE_WORDS = ("quotes a case's input word for word. Write it as a rule of the specification, in general terms")


def _pieces_of(text: str) -> set[str]:
    """What one case's input holds that a specification must not quote: a JSON case gives each of its string values,
    at any depth, and each object key; any other case gives each of its lines, trimmed."""
    try:
        value = json.loads(text)
    except ValueError:
        return {line.strip() for line in text.splitlines()}
    found: set[str] = set()
    todo = [value]
    while todo:
        each = todo.pop()
        if isinstance(each, str):
            found.add(each)
        elif isinstance(each, list):
            todo += each
        elif isinstance(each, dict):
            found.update(each)
            todo += each.values()
    return found


def case_pieces(cases: Path, quote_min: int, *, only_one_case: bool = False, but: Container[str] = (),
                limit: agreement_files.Limits = agreement_files.DEFAULT) -> set[str]:
    """Every piece of every case input of the lane, in every chunk, at least quote_min characters long. With
    only_one_case, only the pieces that one case alone holds: a value many cases share is the specification's own
    vocabulary (a service's name, a field's name), not one case's. `but` holds cases to leave out, each as
    <chunk>/<case id>; what they hold still shows that a value is shared."""
    seen: dict[str, int] = {}
    left_out: set[str] = set()
    for chunk in agreement_files.chunks(cases):
        for ident, path in agreement_files.case_files(cases, chunk, limit):
            for piece in _pieces_of(path.read_bytes().decode(errors="replace")):
                if len(piece) >= quote_min:
                    seen[piece] = seen.get(piece, 0) + 1
                    if f"{chunk}/{ident}" in but:
                        left_out.add(piece)
    return {piece for piece, count in seen.items() if (not only_one_case or count == 1) and piece not in left_out}


def quoted(lines: Iterable[tuple[int, str]], pieces: set[str]) -> int | None:
    """The number of the first line that holds a piece word for word, or None. A plain substring search, exact and
    case-sensitive: no pattern is built from a case."""
    for number, line in lines:
        if any(piece in line for piece in pieces):
            return number
    return None


def numbered(text: str) -> list[tuple[int, str]]:
    return list(enumerate(text.splitlines(), start=1))


class Unreadable(Refused):
    """The spec folder, or its last commit, could not be read in full to look for a case's input."""


def _committed(spec: Path) -> dict[str, str]:
    """Each file of the spec folder as its checkout's HEAD holds it, by path from the spec folder, as text read with
    replacement. A link's entry gives its target; a submodule gives nothing."""
    listed = gitio._read_capped(["ls-tree", "-r", "-z", "HEAD"], spec)
    if listed is None:
        raise Unreadable("the spec's last commit could not be read to check the edit for a case's input; nothing was "
                         "changed")
    found: dict[str, str] = {}
    for entry in filter(None, listed.split(b"\0")):
        head, _, path = entry.partition(b"\t")
        parts = head.split()
        if len(parts) != 3 or parts[1] != b"blob":
            continue
        blob = gitio._read_capped(["cat-file", "blob", parts[2].decode()], spec)
        if blob is None:
            raise Unreadable("the spec's last commit could not be read to check the edit for a case's input; nothing "
                             "was changed")
        found[path.decode(errors="replace")] = blob.decode(errors="replace")
    return found


def _handed_over(spec: Path) -> list[tuple[str, str]]:
    """Each file of the spec folder as a worker is handed it, by path from the spec folder, as text read with
    replacement, so that a file that is not UTF-8 can neither hide a match nor fail the check."""
    try:
        files = implement._spec_files(spec)
    except implement._Unfit:
        raise Unreadable("the spec folder could not be read to check the edit for a case's input; nothing was "
                         "changed") from None
    return [(relative, path.read_bytes().decode(errors="replace")) for relative, path in files]


def added_lines(spec: Path) -> list[tuple[str, list[tuple[int, str]]]]:
    """The lines the owner's edit adds, file by file: each line of a file that differs from the checkout's HEAD and
    is not in it there, by its line number now, and every line of a file HEAD does not hold (untracked or ignored, it
    is handed to a worker all the same). Removed lines are not given. Read on the host from the owner's own checkout."""
    before = _committed(spec)
    found: list[tuple[str, list[tuple[int, str]]]] = []
    for relative, text in _handed_over(spec):
        now = text.splitlines()
        was = before.get(relative)
        if was is None:
            found.append((relative, list(enumerate(now, start=1))))
            continue
        if was == text:
            continue
        matcher = difflib.SequenceMatcher(None, was.splitlines(), now, autojunk=False)
        lines = [(number + 1, now[number]) for tag, _, _, start, end in matcher.get_opcodes()
                 if tag in ("replace", "insert") for number in range(start, end)]
        if lines:
            found.append((relative, lines))
    return found


def fresh(spec: Path, pieces: set[str]) -> set[str]:
    """The pieces the specification did not hold at its last commit. Only these count as quoting a case: one the
    specification already held was handed to every worker before, so repeating it adds nothing a worker had not read.
    That is how a service's or a field's name, which the specification defines and many cases use, is not taken for
    a quote."""
    held = "\n".join(_committed(spec).values())
    return {piece for piece in pieces if piece not in held}


def edit_quotes(spec: Path, pieces: set[str]) -> str | None:
    """Where the owner's edit first quotes a piece, as `<spec folder>/<file> line N`, or None."""
    for relative, lines in added_lines(spec):
        if (number := quoted(lines, pieces)) is not None:
            return f"{spec.name}/{relative} line {number}"
    return None


def spec_quotes(spec: Path, pieces: set[str]) -> tuple[str, int] | None:
    """Where the spec folder, as a worker is handed it, first quotes a piece, and how many lines quote one."""
    first: str | None = None
    count = 0
    for relative, text in _handed_over(spec):
        near = [piece for piece in pieces if piece in text]   # a piece in no part of the file is in no line of it
        for number, line in numbered(text) if near else ():
            if any(piece in line for piece in near):
                first = first or f"{spec.name}/{relative} line {number}"
                count += 1
    return (first, count) if first is not None else None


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
