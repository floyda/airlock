"""Intake from a folder: one Markdown file per ticket, with a short header."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FIELDS = {"id", "title", "gate", "leave_out", "because"}
MAX_BECAUSE = 300
MAX_ENTRY_POINTS = 64
MAX_ENTRY_PATH = 255
ENTRY_PATH = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")


class TicketError(ValueError):
    """The ticket file cannot be used."""


@dataclass(frozen=True)
class Ticket:
    id: str
    title: str
    gate: tuple[str, ...]   # the criteria the ticket must meet; their wording lives in the spec
    body: str               # given to the worker as written
    path: Path
    leave_out: tuple[str, ...] = ()   # criteria earlier tickets delivered that this one is not judged on
    because: str | None = None        # why, in the owner's words; for the owner's report, never for a worker


def load(path: Path) -> Ticket:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TicketError(f"cannot be read: {exc}") from None
    parts = text.split("---\n", 2)
    if len(parts) != 3 or parts[0] != "":
        raise TicketError("needs a header between two lines of ---")
    try:
        header = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        raise TicketError("the header is not YAML") from None
    if not isinstance(header, dict):
        raise TicketError("the header is not a mapping")
    if extra := sorted(set(header) - FIELDS):
        raise TicketError(f"the header has a field that is not known: {extra[0]}")
    ident, title, gate = header.get("id"), header.get("title"), header.get("gate")
    if not isinstance(ident, str) or not NAME.fullmatch(ident):
        raise TicketError("id must be 1 to 64 characters from A-Z a-z 0-9 . _ -")
    if not isinstance(title, str) or not title.strip():
        raise TicketError("title is missing")
    if not isinstance(gate, list) or not gate or not all(isinstance(c, str) and NAME.fullmatch(c) for c in gate):
        raise TicketError("gate must be a list of at least one criterion id")
    if len(set(gate)) != len(gate):
        raise TicketError("gate names a criterion more than once")
    leave_out, because = header.get("leave_out", []), header.get("because")
    if not isinstance(leave_out, list) or not all(isinstance(c, str) and NAME.fullmatch(c) for c in leave_out):
        raise TicketError("leave_out must be a list of criterion ids")
    if len(set(leave_out)) != len(leave_out):
        raise TicketError("leave_out names a criterion more than once")
    if both := sorted(set(leave_out) & set(gate)):
        raise TicketError(f"{both[0]} is both in the gate and left out")
    if leave_out and not (isinstance(because, str) and because.strip()):
        raise TicketError("leave_out needs a because: one line saying why")
    if because is not None:
        if not leave_out:
            raise TicketError("because goes with leave_out")
        if not isinstance(because, str) or len(because) > MAX_BECAUSE or "\n" in because.strip() or \
                not because.strip().isprintable():
            raise TicketError(f"because is one line of plain text, at most {MAX_BECAUSE} characters")
    return Ticket(ident, title.strip(), tuple(gate), parts[2].lstrip("\n"), path, tuple(leave_out),
                  because.strip() if isinstance(because, str) else None)


def load_all(folder: Path) -> list[Path]:
    """The ticket files, in name order."""
    return sorted(folder.glob("*.md"))


def criteria(holdouts: Path) -> set[str]:
    """Every criterion the hidden tests cover, from their manifest."""
    manifest = holdouts / "airlock.yaml"
    # The hidden tests' text is never quoted: a fault names the file and, where there is one, the place.
    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except OSError as exc:
        raise TicketError(f"{manifest}: cannot be read: {exc.strerror or type(exc).__name__}") from None
    except UnicodeDecodeError as exc:
        raise TicketError(f"{manifest}: is not UTF-8 text (byte {exc.start})") from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        place = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
        raise TicketError(f"{manifest}: cannot be read as YAML{place}") from None
    found = data.get("criteria") if isinstance(data, dict) else None
    if not isinstance(found, list) or not all(isinstance(each, str) and each for each in found):
        raise TicketError(f"{manifest}: needs a criteria list of criterion ids")
    return set(found)


@dataclass(frozen=True)
class Standing:
    """The manifest's criteria in its order, and the ones it sets aside: retired, and judged by a person."""
    criteria: tuple[str, ...]
    retired: frozenset[str]
    by_person: frozenset[str]

    def judged(self) -> tuple[str, ...]:
        return tuple(each for each in self.criteria if each not in self.retired and each not in self.by_person)


def standing(holdouts: Path) -> Standing:
    """Every criterion in the manifest, in order, with its retired and by_person lists. Raises TicketError as
    criteria() does; a list that is not a list of ids is refused in the same fixed words."""
    criteria(holdouts)   # the same faults, in the same words
    data = yaml.safe_load((holdouts / "airlock.yaml").read_text(encoding="utf-8"))
    found = {}
    for key in ("retired", "by_person"):
        listed = data.get(key, [])
        if not isinstance(listed, list) or not all(isinstance(each, str) and each for each in listed):
            raise TicketError(f"{holdouts / 'airlock.yaml'}: {key} must be a list of criterion ids")
        found[key] = frozenset(listed)
    return Standing(tuple(dict.fromkeys(data["criteria"])), found["retired"], found["by_person"])


# libyaml's parser, about ten times as fast on thousands of hidden tests; PyYAML's own where it was built without it.
_FAST = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_NAMED: dict[bytes, frozenset[str]] = {}   # what a scenario file names, by the hash of its bytes, for this process alone


def _names(data: bytes) -> frozenset[str]:
    """The criteria a written scenario names, from its file's bytes. The same bytes are parsed once."""
    key = hashlib.sha256(data).digest()
    if key not in _NAMED:
        try:
            said = yaml.load(data.decode("utf-8"), Loader=_FAST)
        except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
            said = None
        listed = said.get("criteria") if isinstance(said, dict) else None
        _NAMED[key] = frozenset(each for each in listed if isinstance(each, str)) if isinstance(listed, list) \
            else frozenset()
    return _NAMED[key]


def named_in(scenario: Path) -> frozenset[str]:
    """The criteria one written scenario names; none when the file is not there or cannot be read."""
    try:
        return _names(scenario.read_bytes())
    except OSError:
        return frozenset()


def written_criteria(holdouts: Path) -> tuple[set[str], bool]:
    """The criteria the written scenarios name, read from their files and running nothing, and whether the manifest
    has generators, whose scenarios cannot be known without running them. A file that cannot be read names nothing:
    the harness's own loader says what is wrong with it."""
    named: set[str] = set()
    for path in sorted((holdouts / "scenarios").glob("*.yaml")):
        try:
            named |= _names(path.read_bytes())
        except OSError:
            continue
    try:
        manifest = yaml.safe_load((holdouts / "airlock.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        manifest = None
    generated = isinstance(manifest, dict) and bool(manifest.get("generators"))
    return named, generated


def entry_points(holdouts: Path) -> tuple[tuple[str, str], ...]:
    """Each program the hidden tests start: its name, and its path inside the built folder. These cross to a
    worker, so each must be plain: a name as a ticket id is, and a relative path of plain parts with no `..`."""
    manifest = holdouts / "airlock.yaml"
    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        raise TicketError(f"{manifest}: cannot be read") from None
    found = data.get("entry_points") if isinstance(data, dict) else None
    if not isinstance(found, dict):
        raise TicketError(f"{manifest}: needs entry_points")
    for name, path in found.items():
        plain = (isinstance(name, str) and NAME.fullmatch(name) and isinstance(path, str)
                 and ENTRY_PATH.fullmatch(path) and len(path) <= MAX_ENTRY_PATH and path != "."
                 and ".." not in path.split("/"))
        if not plain or len(found) > MAX_ENTRY_POINTS:
            raise TicketError(f"{manifest}: an entry point's name or path is not plain")
    return tuple(sorted(found.items()))
