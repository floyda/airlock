"""The words a lane refuses in what a worker commits, and takes out of a worker's summary: the owner's plain strings,
in any letter case, and the hidden tests' criterion ids as whole words. Matching is plain searching for a string,
never a regular expression made from the owner's text or the worker's, so no text can make it slow."""
from __future__ import annotations

from collections.abc import Sequence

from . import lanes, tickets

REMOVED = "[removed]"
WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _fold(text: str) -> str:
    """Lower case, one character for one, so a place in the folded text is the same place in the text."""
    return "".join(low if len(low := char.lower()) == 1 else char for char in text)


class Matcher:
    """Finds the lane's words and criterion ids in a text."""

    def __init__(self, words: Sequence[str], criteria: Sequence[str]) -> None:
        self._words = [(word, _fold(word)) for word in words]
        self._criteria = [(ident, _fold(ident)) for ident in criteria]

    def __bool__(self) -> bool:
        return bool(self._words or self._criteria)

    def _spans(self, text: str) -> list[tuple[int, int, str]]:
        """Each match as its start, its end and the word as the lane gives it, in order of where it starts."""
        folded = _fold(text)
        found: list[tuple[int, int, str]] = []
        for given, word, whole in [(g, w, False) for g, w in self._words] + [(g, w, True) for g, w in self._criteria]:
            start = folded.find(word)
            while start != -1:
                end = start + len(word)
                if not whole or ((start == 0 or text[start - 1] not in WORD_CHARS)
                                 and (end == len(text) or text[end] not in WORD_CHARS)):
                    found.append((start, end, given))
                start = folded.find(word, start + 1)
        return sorted(found)

    def first(self, text: str) -> str | None:
        """The word, as the lane gives it, that comes first in the text; None when there is none."""
        spans = self._spans(text)
        return spans[0][2] if spans else None

    def redact(self, text: str) -> tuple[str, int]:
        """The text with each match replaced by [removed], and how many were replaced. Where two overlap, the one
        that starts first is taken."""
        out: list[str] = []
        at = count = 0
        for start, end, _ in self._spans(text):
            if start < at:
                continue
            out += [text[at:start], REMOVED]
            at, count = end, count + 1
        out.append(text[at:])
        return "".join(out), count


def for_lane(lane: lanes.Lane) -> Matcher:
    """The lane's matcher: its footprint's words and, when it says so, the hidden tests' criterion ids, read on the
    host. Empty on a lane that refuses nothing."""
    footprint = lane.footprint
    if footprint is None:
        return Matcher((), ())
    criteria = sorted(tickets.criteria(lane.holdouts)) if footprint.criteria else []
    return Matcher(footprint.words, criteria)
