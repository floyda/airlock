"""The words a lane refuses in what a worker commits, and takes out of a worker's summary: the owner's plain strings,
in any letter case, and the hidden tests' criterion ids as whole words. Matching is plain searching for a string,
never a regular expression made from the owner's text or the worker's, so no text can make it slow."""
from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Sequence
from pathlib import Path

from . import lanes, tickets

REMOVED = "[removed]"
WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _fold(text: str) -> str:
    """Lower case, one character for one, so a place in the folded text is the same place in the text."""
    if len(low := text.lower()) == len(text):
        return low
    return "".join(low if len(low := char.lower()) == 1 else char for char in text)


class Matcher:
    """Finds the lane's words and criterion ids in a text, by plain searching for each as a string."""

    def __init__(self, words: Sequence[str], criteria: Sequence[str]) -> None:
        self._listed = [(word, _fold(word), False) for word in words] + \
                       [(ident, _fold(ident), True) for ident in criteria]

    def __bool__(self) -> bool:
        return bool(self._listed)

    @staticmethod
    def _whole(text: str, start: int, end: int) -> bool:
        return (start == 0 or text[start - 1] not in WORD_CHARS) and (end == len(text) or text[end] not in WORD_CHARS)

    def _next(self, text: str, folded: str, word: str, whole: bool, start: int) -> int:
        """Where the word is next found from start, as a whole word when asked; -1 when it is not."""
        at = folded.find(word, start)
        while at != -1 and whole and not self._whole(text, at, at + len(word)):
            at = folded.find(word, at + 1)
        return at

    def first_at(self, text: str) -> tuple[int, str] | None:
        """Where the first match starts and the word, as the lane gives it; None when there is none. Each word is
        looked for once, from the start, and only its first place is kept."""
        folded = _fold(text)
        best: tuple[int, int, str] | None = None
        for given, word, whole in self._listed:
            at = self._next(text, folded, word, whole, 0)
            if at != -1 and (best is None or (at, -len(word)) < best[:2]):
                best = (at, -len(word), given)
        return (best[0], best[2]) if best else None

    def found(self, text: str) -> set[str]:
        """Every word, as the lane gives it, that the text holds."""
        folded = _fold(text)
        return {given for given, word, whole in self._listed if self._next(text, folded, word, whole, 0) != -1}

    def first(self, text: str) -> str | None:
        """The word, as the lane gives it, that comes first in the text; None when there is none."""
        found = self.first_at(text)
        return found[1] if found else None

    def redact(self, text: str) -> tuple[str, int]:
        """The text with each match replaced by [removed], and how many were replaced. Where two overlap, the one
        that starts first, and of two that start at one place the longer, is taken."""
        folded = _fold(text)
        spans: list[tuple[int, int]] = []
        for _, word, whole in self._listed:
            at = self._next(text, folded, word, whole, 0)
            while at != -1:
                spans.append((at, at + len(word)))
                at = self._next(text, folded, word, whole, at + 1)
        out: list[str] = []
        at = count = 0
        for start, end in sorted(spans, key=lambda span: (span[0], -span[1])):
            if start < at:
                continue
            out += [text[at:start], REMOVED]
            at, count = end, count + 1
        out.append(text[at:])
        return "".join(out), count


def for_lane(lane: lanes.Lane, gate: Sequence[str] | None = None) -> Matcher:
    """The lane's matcher: its footprint's words and, when it says so, criterion ids, read on the host. gate, when
    given, limits the ids to the ticket's own: a refusal names the word it found, so a worker must not be able to
    learn from one an id it was never told. With `criteria: all` the gate does not limit them: the owner chose
    that for a spec that names every id, which `check` and `prepare` make sure of, so a refusal names only an id
    the worker has read. Without a gate every id in the hidden tests is matched, for text that stays on the host
    or is only taken out. Empty on a lane that refuses nothing."""
    footprint = lane.footprint
    if footprint is None:
        return Matcher((), ())
    criteria = sorted(tickets.criteria(lane.holdouts)) if footprint.criteria else []
    if gate is not None and footprint.criteria != "all":
        criteria = [each for each in criteria if each in gate]
    return Matcher(footprint.words, criteria)


def for_ticket(lane: lanes.Lane, known: Iterable[str]) -> Matcher:
    """What a ticket's title and body may not hold on a lane whose plain pull request body starts with them as
    written: the lane's words, and with `criteria` set the hidden tests' criterion ids (known). Empty on a lane
    without `body: plain`, or with neither `words` nor `criteria`: such a ticket is then not refused."""
    footprint = lane.footprint
    if footprint is None or footprint.body != "plain":
        return Matcher((), ())
    return Matcher(footprint.words, sorted(known) if footprint.criteria else ())


class SpecUnreadable(Exception):
    """The spec folder cannot be read through, or holds a link."""


def unnamed(spec: Path, ids: Iterable[str]) -> list[str]:
    """The criterion ids that no file in the spec folder holds as a whole word, sorted. Files are read as the worker
    is handed them: every file but a `.git`, as UTF-8 with any byte that is not replaced. A link, or anything
    that cannot be read, raises SpecUnreadable: the check is never skipped."""
    left = set(ids)

    def stop(_: OSError) -> None:
        raise SpecUnreadable

    try:
        if not stat.S_ISDIR(os.stat(spec).st_mode):
            raise SpecUnreadable
        for top, folders, files in os.walk(spec, onerror=stop):
            folders[:] = sorted(name for name in folders if name.casefold() != ".git")
            for name in (*folders, *sorted(files)):
                path = Path(top) / name
                held = os.lstat(path)
                if stat.S_ISLNK(held.st_mode):
                    raise SpecUnreadable
                if stat.S_ISREG(held.st_mode) and name.casefold() != ".git" and left:
                    left -= Matcher((), sorted(left)).found(path.read_bytes().decode("utf-8", "replace"))
    except OSError:
        raise SpecUnreadable from None
    return sorted(left)
