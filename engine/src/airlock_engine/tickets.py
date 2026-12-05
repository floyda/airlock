"""Intake from a folder: one Markdown file per ticket, with a short header."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FIELDS = {"id", "title", "gate"}


class TicketError(ValueError):
    """The ticket file cannot be used."""


@dataclass(frozen=True)
class Ticket:
    id: str
    title: str
    gate: tuple[str, ...]   # the criteria the ticket must meet; their wording lives in the spec
    body: str               # given to the worker as written
    path: Path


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
    return Ticket(ident, title.strip(), tuple(gate), parts[2].lstrip("\n"), path)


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
