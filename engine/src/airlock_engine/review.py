"""What a reviewer's findings become on the host: parsed as data, held to the commit they are about, cleaned, and put
in fixed words for the owner. What of them goes back to a worker is built in crossing.py."""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import crossing, gitio, words
from .faults import REFUSED, why_not
from .ledger import Ledger
from .lessons import NOT_TICKETS

MOST, MOST_WHOLE = 5, 10    # findings kept: of one change, and of the whole project
LOOKED_AT = 40              # findings read at most, however many are listed
LONGEST = 500               # characters of each of a finding's texts
RISKS = ("high", "medium", "low")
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


def _path(said: str) -> str | None:
    """A path as a reviewer wrote it, taken from the repository's top; None when it is not a plain one."""
    return crossing._plain_path(said.removeprefix("/sandbox/repo/").removeprefix("./"))


def findings(data: bytes, clone: Path, commit: str, most: int, redact: Callable[[bytes], bytes],
             matcher: words.Matcher) -> tuple[list[dict], int]:
    """The findings kept, the highest risk first and otherwise in the reviewer's order, and how many were dropped: one
    whose file or line is not in the commit, one with a part missing, and any past `most`. The lane's refused words are
    taken out of the rest.

    Two rules are the host's. A fault is never low: leaving wrong behaviour is not cheap. A finding with no risk that
    can be read is low, so that a careless answer is reported and not sent round. A fault that does not say when it
    shows is kept as an ordinary finding. The `cause` of a fault is kept as it was said: the stage checks it."""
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
        when = each["shows"] if isinstance(each.get("shows"), str) else ""
        texts = [each["file"], plain(each["what"]), plain(each["why"]), plain(when)]
        cause = each["cause"] if isinstance(each.get("cause"), dict) else {}
        named = cause["file"] if isinstance(cause.get("file"), str) else ""
        if any(redact(text.encode(errors="replace")) != text.encode(errors="replace")
               for text in (*texts, each["what"], each["why"], when, named)):
            raise HoldsCredential()
        path = _path(each["file"])
        line, question = each.get("line"), each.get("question")
        if (path is None or type(line) is not int or line < 1 or type(question) is not int
                or not 1 <= question <= len(crossing.QUESTIONS) or not texts[1] or not texts[2]):
            continue
        if path not in lengths:
            lengths[path] = gitio.file_lines(clone, commit, path)
        if lengths[path] is None or line > lengths[path]:
            continue
        what, why, shows = (matcher.redact(text)[0] if matcher else text for text in texts[1:])
        fault = each.get("kind") == "fault" and bool(shows)
        risk = each["risk"] if each.get("risk") in RISKS else "low"
        kept.append({"file": path, "line": line, "question": question, "kind": "fault" if fault else "care",
                     "risk": "medium" if fault and risk == "low" else risk, "what": what, "why": why,
                     **({"shows": shows} if fault else {}),
                     **({"cause": {"file": brought, "line": cause["line"]}} if fault and (brought := _path(named)) is not None
                        and type(cause.get("line")) is int and cause["line"] > 0 else {})})
    kept.sort(key=rank)
    return kept[:most], len(listed) - min(len(kept), most)


def rank(finding: dict) -> int:
    """Where a finding's risk stands, the highest first. One recorded by airlock 0.7.0 has none, and is last."""
    return RISKS.index(finding["risk"]) if finding.get("risk") in RISKS else len(RISKS)


def is_fault(finding: dict) -> bool:
    return finding.get("kind") == "fault"


def goes_back(finding: dict, lowest: str) -> bool:
    """Whether a finding's risk is at or above the lowest that the lane sends back."""
    return lowest in RISKS and rank(finding) <= RISKS.index(lowest)


def shown(output: object, key: str = "findings") -> list[dict]:
    """The findings a review stage recorded, each checked again as it is read back from the ledger: all of them, or
    those under another key: `sent` to the worker, or `ours`, the whole reading's faults that the ticket brought in."""
    listed = output.get(key) if isinstance(output, dict) else None
    return [each for each in listed if isinstance(each, dict) and isinstance(each.get("file"), str)
            and type(each.get("line")) is int and type(each.get("question")) is int
            and 1 <= each["question"] <= len(crossing.QUESTIONS)
            and isinstance(each.get("what"), str) and isinstance(each.get("why"), str)
            and isinstance(each.get("shows", ""), str)] if isinstance(listed, list) else []


def label(finding: dict) -> str:
    """The few words the finding goes by: that it is a fault, or its question's."""
    return crossing.FAULT if is_fault(finding) else crossing.QUESTIONS[finding["question"] - 1][0]


def marked(finding: dict) -> str:
    """Its label, and its risk when it was given one."""
    return f"{label(finding)}, {finding['risk']} risk" if finding.get("risk") in RISKS else label(finding)


def told(finding: dict) -> str:
    """The finding's own words, as one text."""
    return f"{finding['what']} {finding['why']}" + (f" When it shows: {finding['shows']}" if finding.get("shows") else "")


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
OPEN = ("A model that read this change found these, and they have not been put right. The acceptance tests do not show "
        "them, and the model can be wrong. Look at each before you merge.")
PLAIN_OPEN = ("A reading of this change found these, and they have not been put right. The acceptance tests do not show "
              "them, and the reading can be wrong. Look at each before you merge.")
UNREAD = "The file has changed since, and was not read again."
LEFT = "It was looked at, and left as it was."
DISPUTED = "These were raised in the review, and left as they are when the change was worked on again."
ELSEWHERE = ("A reading of the whole project found these faults in lines this change did not touch. They are not checked, "
             "and nothing was done about them.")
PUT_RIGHT = ("These were raised in the review of an earlier version of this change. The code was changed after that, and a "
             "later review did not raise them again.")


@dataclass(frozen=True)
class Parts:
    """A pull request's paragraphs on its review, each part empty when there is nothing under its heading."""
    open: tuple[str, ...] = ()        # goes first, before the ticket
    notes: tuple[str, ...] = ()
    disputed: tuple[str, ...] = ()
    fixed: tuple[str, ...] = ()
    elsewhere: tuple[str, ...] = ()


def numbered(findings: list[tuple[dict, str]]) -> str:
    return "\n".join(f"{n}. `{each['file']}`, line {each['line']} ({marked(each)}): {_quoted(told(each))}{after}"
                     for n, (each, after) in enumerate(findings, start=1))


def listed(findings: list[dict]) -> str:
    """Findings that are over: each one's file, label, risk and what it was, with no line, since the code has moved."""
    return "\n".join(f"{n}. `{each['file']}` ({marked(each)}): {_quoted(each['what'])}"
                     for n, each in enumerate(findings, start=1))


def refused(stage: object, output: dict) -> bool:
    """Whether this is a change's review that its model declined. It ends in a fault, so it has no signal."""
    return stage == "review" and output.get("reason") == REFUSED


def lines(output: object, reasons: dict[str, str]) -> list[str]:
    """A review for the terminal and the dashboard: one line for each finding, or why there is none."""
    if not isinstance(output, dict):
        return []
    if "reason" in output:
        return [f"not done: {why_not(output, reasons, 'the reviewer did not finish')}"]
    return [line(each) for each in shown(output)] or ["nothing to report"]


def line(finding: dict) -> str:
    return f"{finding['file']}:{finding['line']} ({marked(finding)}): {told(finding)}"


def whole_due(ledger: Ledger, lane: str, every: int, ticket: str) -> bool:
    """Whether, with the ticket about to be delivered, `every` of the lane's tickets have been delivered since the whole
    project was last read. A ticket counts once, at its first delivery; one that later goes round again on feedback
    does not count again. The ticket whose run read the project is behind that reading, though it is delivered after."""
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
    since = sum(1 for when in delivered.values() if when > read and (not read[0] or when[1] != read[1]))
    return since + (ticket not in delivered) >= every
