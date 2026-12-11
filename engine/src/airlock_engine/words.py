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
    learn from one an id it was never told. Without it every id in the hidden tests is matched, for text that
    stays on the host or is only taken out. Empty on a lane that refuses nothing."""
    footprint = lane.footprint
    if footprint is None:
        return Matcher((), ())
    criteria = sorted(tickets.criteria(lane.holdouts)) if footprint.criteria else []
    if gate is not None:
        criteria = [each for each in criteria if each in gate]
    return Matcher(footprint.words, criteria)
