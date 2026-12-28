"""What a reviewer's findings become on the host: parsed as data, held to the commit they are about, cleaned, and put
in fixed words for the owner. Nothing here reaches a worker."""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import crossing, gitio, words
from .ledger import Ledger
from .lessons import NOT_TICKETS

MOST, MOST_WHOLE = 5, 10    # findings kept: of one change, and of the whole project
LOOKED_AT = 40              # findings read at most, however many are listed
LONGEST = 500               # characters of each of a finding's two texts
WHOLE = "review_whole"      # the stage that reads the whole project
LINK = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://\S*|\bwww\.\S+|\bmailto:\S+")


class Unreadable(ValueError):
    """The reviewer's file is not a list of findings."""


class HoldsCredential(ValueError):
    """The reviewer's file spells the credential once it is decoded."""


def plain(text: str) -> str:
    """A finding's words on one line: no control or hidden character, no link, and cut to length."""
    kept = "".join(" " if char.isspace() else char for char in text
                   if char.isspace() or unicodedata.category(char)[0] != "C")
    kept = " ".join(LINK.sub("(link removed)", kept).split())
    return kept if len(kept) <= LONGEST else kept[:LONGEST - 3].rstrip() + "..."


def findings(data: bytes, clone: Path, commit: str, most: int, redact: Callable[[bytes], bytes],
             matcher: words.Matcher) -> tuple[list[dict], int]:
    """The findings kept, in the reviewer's order, and how many were dropped: one whose file or line is not in the
    commit, one with a part missing, and any past `most`. The lane's refused words are taken out of the rest."""
    try:
        said = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Unreadable() from None
    listed = said.get("findings") if isinstance(said, dict) else None
    if not isinstance(listed, list):
        raise Unreadable()
    kept: list[dict] = []
    lengths: dict[str, int | None] = {}
    for each in listed[:LOOKED_AT]:
        if not isinstance(each, dict) or not all(isinstance(each.get(key), str) for key in ("file", "what", "why")):
            continue
        texts = [each["file"], plain(each["what"]), plain(each["why"])]
        if any(redact(text.encode(errors="replace")) != text.encode(errors="replace")
               for text in (*texts, each["what"], each["why"])):
            raise HoldsCredential()
        path = crossing._plain_path(each["file"].removeprefix("/sandbox/repo/").removeprefix("./"))
        line, question = each.get("line"), each.get("question")
        if (path is None or type(line) is not int or line < 1 or type(question) is not int
                or not 1 <= question <= len(crossing.QUESTIONS) or not texts[1] or not texts[2]):
            continue
        if path not in lengths:
            lengths[path] = gitio.file_lines(clone, commit, path)
        if lengths[path] is None or line > lengths[path]:
            continue
        kept.append({"file": path, "line": line, "question": question,
                     **{key: matcher.redact(text)[0] if matcher else text for key, text in zip(("what", "why"), texts[1:])}})
    return kept[:most], len(listed) - min(len(kept), most)


def shown(output: object) -> list[dict]:
    """The findings a review stage recorded, each checked again as it is read back from the ledger."""
    listed = output.get("findings") if isinstance(output, dict) else None
    return [each for each in listed if isinstance(each, dict) and isinstance(each.get("file"), str)
            and type(each.get("line")) is int and type(each.get("question")) is int
            and 1 <= each["question"] <= len(crossing.QUESTIONS)
            and isinstance(each.get("what"), str) and isinstance(each.get("why"), str)] if isinstance(listed, list) else []


def label(finding: dict) -> str:
    """The few words the finding's question goes by."""
    return crossing.QUESTIONS[finding["question"] - 1][0]


def _quoted(text: str) -> str:
    """A finding's words as Markdown that says only what they say: no mark-up, mention or reference works in them."""
    text = re.sub(r"@(?=\S)", "@ ", text)
    text = re.sub(r"([#!])(?=\d)", r"\1 ", text)
    text = re.sub(r"(?i)\b(gh)-(?=\d)", r"\1 ", text)
    return re.sub(r"([\\`*_{}\[\]<>|~&#!$])", r"\\\1", text)


NOTHING = "Nothing to report."
HEAD = ("A model read this change for what tests do not show. Its notes are not checked, and none of them held the "
        "change back.")


PLAIN_HEAD = "Notes from a reading of this change. They are not checked, and none of them held the change back."


def section(output: object, reasons: dict[str, str], *, bare: bool = False) -> list[str]:
    """The paragraphs of the pull request's "Review notes", or none when no review was made. bare gives them with no
    word of the tool, for a plain body."""
    if not isinstance(output, dict):
        return []
    if "reason" in output and bare:
        return ["This change was not reviewed."]
    if "reason" in output:
        return [f"This change was not reviewed: {reasons.get(output['reason'], 'the review did not finish')}."]
    kept = shown(output)
    if not kept:
        return [NOTHING]
    return [PLAIN_HEAD if bare else HEAD, "\n".join(f"{n}. `{each['file']}`, line {each['line']} ({label(each)}): {_quoted(each['what'])} "
                            f"{_quoted(each['why'])}" for n, each in enumerate(kept, start=1))]


def lines(output: object, reasons: dict[str, str]) -> list[str]:
    """The same for the terminal and the dashboard: one line for each finding, or why there is none."""
    if not isinstance(output, dict):
        return []
    if "reason" in output:
        return [f"not done: {reasons.get(output['reason'], 'the reviewer did not finish')}"]
    return [f"{each['file']}:{each['line']} ({label(each)}): {each['what']} {each['why']}"
            for each in shown(output)] or ["nothing to report"]


def whole_due(ledger: Ledger, lane: str, every: int) -> bool:
    """Whether `every` of the lane's tickets have been delivered since the whole project was last read. A ticket counts
    once, at its first delivery; one that later goes round again on feedback does not count again."""
    if every < 1:
        return False
    delivered: dict[str, tuple] = {}
    read: tuple = ("", 0, 0)
    for number, run in enumerate(ledger.runs()):
        if run.lane != lane or run.ticket in NOT_TICKETS:
            continue
        for event in ledger.events(run.run_id):
            if event.kind != "stage_finished":
                continue
            when = (event.at, number, event.seq)
            body = event.body
            if (body.get("stage"), body.get("signal")) == ("deliver", "delivered"):
                delivered[run.ticket] = min(when, delivered.get(run.ticket, when))
            elif body.get("stage") == WHOLE and (body.get("output") or {}).get("settled") is True:
                read = max(read, when)
    return sum(1 for when in delivered.values() if when > read) >= every
