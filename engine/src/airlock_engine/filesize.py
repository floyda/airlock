"""The file size limit of a lane with `quality.size`: which of the files a ticket changed are too long, and what the
pull request and the report say of them. Lengths are read from git as data; nothing a worker wrote is run."""
from __future__ import annotations

import glob
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from . import gitio
from .lanes import FileSize

MOST = 20   # files named, to a worker or to the owner; a change that breaks the limit in more names the longest
# Why a file is delivered over the limit: the size or review stage's `why`, or what became of the rounds that were to
# shorten it. `tidied` is in ledgers of airlock 0.7.0, which sent a worker round once only.
WHY = {
    "tidied": "One round to shorten it was not enough.",
    "no_attempt": "No attempt was left to shorten it.",
    "no_money": "Too little of the cost limit was left to shorten it.",
    "unreviewed": "The ticket was handed back before it was shortened.",
    "disputed": "The ticket was handed back before it was shortened.",
    "error": "The ticket was handed back before it was shortened.",
    "unchanged": "A round to shorten it changed nothing.",
    "went_back": "The version with it shortened did not pass, so this change goes back to the version that did.",
}


def matches(path: str, patterns: Iterable[str]) -> bool:
    """Whether a path fits one of the patterns: one with no slash a file's name in any folder, one with a slash the
    whole path. `*` stays within a folder; `**` as a whole part crosses them, and matches none too."""
    for pattern in patterns:
        found = glob.translate(pattern, recursive=True, include_hidden=True, seps="/")
        if re.match(found, path if "/" in pattern else path.rsplit("/", 1)[-1]):
            return True
    return False


def too_long(clone: Path, base: str, tip: str, limit: FileSize) -> list[dict]:
    """Each file the ticket changed that is over the limit at the tip and longer than it was at the base, the longest
    first: its path, its lines now and its lines then. A file that was moved is compared with what it was."""
    found = []
    moved = gitio.renames(clone, base, tip)
    for path in gitio.touched(clone, base, tip):
        if not matches(path, limit.files) or matches(path, limit.skip):
            continue
        lines = gitio.file_lines(clone, tip, path)
        if lines is None or lines <= limit.file_lines:
            continue
        before = gitio.file_lines(clone, base, moved.get(path, path)) or 0
        if lines > before:
            found.append({"path": path, "lines": lines, "before": before})
    return sorted(found, key=lambda each: (-each["lines"], each["path"]))[:MOST]


def final(signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict]) -> dict | None:
    """What the run's last look at the limit found, with why a file it names is delivered as it is. When that look
    sent the worker round and no later attempt passed, the attempt it looked at is the one delivered."""
    looked = max((iteration for stage, iteration in outputs if stage == "size"), default=None)
    if looked is None:
        return None
    output = outputs[("size", looked)]
    if signals.get(("size", looked)) == "over":
        # The review that followed on the same attempt may have found that no round could be started after all.
        if (why := outputs.get(("review", looked), {}).get("why")) is not None:
            return {**output, "why": why}
        back = any(stage == "restore" and iteration > looked for stage, iteration in outputs)
        return {**output, "why": "went_back" if back else "unchanged"}
    return output


def lines(output: dict | None) -> list[str]:
    """One line for each file delivered over the limit. Nothing when there is none, or the output cannot be read."""
    if output is None or not isinstance(output.get("files"), list):
        return []
    why = WHY.get(output.get("why"), "")
    return [f"The file `{each['path']}` is {each['lines']} lines long, over the project's limit of "
            f"{output.get('limit')}, and this change made it longer. {why}".rstrip()
            for each in output["files"] if isinstance(each, dict) and isinstance(each.get("lines"), int)
            and isinstance(each.get("path"), str) and "`" not in each["path"] and each["path"].isprintable()]
