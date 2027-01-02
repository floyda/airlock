"""Marks: which functions of the product a change to the rules touches, written by whoever changes the rules and kept
beside the hidden tests, never in the specification. Here the change is cut into its edits, each named by a hash of
its words, and the marks are held to them, so that no edit is forgotten and no old mark is used for a new change. Host
side, no model (airlock-lab design note 2027-01-01-airlock-map-of-marks-design.md)."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

FILE = "marks.json"             # its name when the lane does not say: beside the cases folder
MAX_BYTES = 1024 * 1024
NAME = re.compile(r"[0-9a-f]{6}(-[1-9][0-9]*)?")
PLACE = re.compile(r"[\w.$#@+-]{1,120}:[\w$#]{1,120}")   # as the harness's trace.py names a function
FORMAT = "the answer format"    # where the edit of a changed answer format is said to be
HOW = ('{"edits": [{"edit": "3f9a1c", "places": ["file:function"], "why": "..."}], "refused_inputs": false}')


class MarksError(ValueError):
    """The marks cannot be used. The message is fixed words and the writer's own names."""


@dataclass(frozen=True)
class Edit:
    """One unbroken passage of changed lines."""
    name: str    # six hexadecimal digits; with -2, -3 when the same words changed in the same way again
    where: str   # the file it is in, or FORMAT
    words: str   # its first words: as they are now, or as they were when they are gone


@dataclass(frozen=True)
class Marks:
    edits: Mapping[str, tuple[str, ...]]   # each edit's places; none when it touches no older test
    refused_inputs: bool
    hash: str

    def missing(self, edits: Iterable[Edit]) -> list[Edit]:
        """The edits that have no entry."""
        return [each for each in edits if each.name not in self.edits]

    def places(self, edits: Iterable[Edit]) -> list[str]:
        """Every function marked for these edits."""
        return sorted({place for each in edits for place in self.edits.get(each.name, ())})


def _named(found: list[tuple[str, str, str]]) -> list[Edit]:
    """Each passage by the hash of its file and words. The line numbers are not in it, so an edit elsewhere in the
    file leaves the name as it was."""
    made: list[Edit] = []
    count: dict[str, int] = {}
    for where, changed, words in found:
        name = hashlib.sha256(f"{where}\0{changed}".encode()).hexdigest()[:6]
        count[name] = count.get(name, 0) + 1
        made.append(Edit(name if count[name] == 1 else f"{name}-{count[name]}", where, words))
    return made


def _plain(lines: list[str]) -> list[str]:
    return [said for line in lines if (said := " ".join(line.split()))]


def edits(before: Mapping[str, bytes], after: Mapping[str, bytes]) -> list[Edit]:
    """Each passage that differs between two versions of the specification's files, in order. Blank lines and the
    spaces in a line are no words. A file that is not text is one edit."""
    found: list[tuple[str, str, str]] = []
    for name in sorted({*before, *after}):
        was, now = before.get(name, b""), after.get(name, b"")
        if was == now and (name in before) == (name in after):
            continue
        try:
            old, new = was.decode("utf-8").splitlines(), now.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            found.append((name, hashlib.sha256(was + b"\0" + now).hexdigest(), "a file that is not text"))
            continue
        for kind, a, b, c, d in difflib.SequenceMatcher(None, old, new).get_opcodes():
            if kind == "equal":
                continue
            gone, came = _plain(old[a:b]), _plain(new[c:d])
            if gone != came:
                found.append((name, "\n".join([*(f"-{each}" for each in gone), *(f"+{each}" for each in came)]),
                              " ".join(came or gone)))
    return _named(found)


def format_edit(listed: bytes) -> list[Edit]:
    """A changed answer format is one edit, from the list of what changed in it (format_change.listed)."""
    text = listed.decode("utf-8")
    return _named([(FORMAT, text, " ".join(text.split()))]) if text.strip() else []


def _entry(each: object) -> tuple[str, tuple[str, ...]]:
    if not isinstance(each, dict) or not {"edit", "places"} <= set(each) or not set(each) <= {"edit", "places", "why"}:
        raise MarksError("each entry has edit and places, and may have why")
    name, places, why = each["edit"], each["places"], each.get("why", "")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise MarksError("an entry's edit is the name airlock check gives it, such as 3f9a1c")
    if not isinstance(why, str):
        raise MarksError(f"edit {name}: why is text")
    if not isinstance(places, list) or not all(isinstance(place, str) and PLACE.fullmatch(place) for place in places):
        raise MarksError(f"edit {name}: places is a list of functions, each as file:function, the file with no folder "
                         "and no extension")
    if not places and not why.strip():
        raise MarksError(f"edit {name}: it has no place, so why must say why no older test can change")
    return name, tuple(places)


def load(path: Path) -> Marks | None:
    """The marks in the file, or None when it is not there. Raises MarksError when they cannot be used."""
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raise MarksError(f"{path} cannot be read") from None
    if len(data) > MAX_BYTES:
        raise MarksError(f"{path.name} is over 1 MB")
    try:
        said = json.loads(data)
    except (ValueError, RecursionError):
        raise MarksError(f"{path.name} is not JSON") from None
    if not isinstance(said, dict) or set(said) != {"edits", "refused_inputs"} or not isinstance(said["edits"], list):
        raise MarksError(f"{path.name} is not of this form: {HOW}")
    if not isinstance(said["refused_inputs"], bool):
        raise MarksError("refused_inputs is true or false")
    found: dict[str, tuple[str, ...]] = {}
    for each in said["edits"]:
        name, places = _entry(each)
        if name in found:
            raise MarksError(f"edit {name} has two entries")
        found[name] = places
    return Marks(found, said["refused_inputs"], "sha256:" + hashlib.sha256(data).hexdigest())
