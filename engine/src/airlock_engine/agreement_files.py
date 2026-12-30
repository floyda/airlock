"""An agreement lane's files on the host: its chunks of cases and its answer format. Read here, checked here, and
never written. Every message is in fixed words, with a name of the owner's at most: never a case's text."""
from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .tickets import NAME

CASE_KB = 64                      # one case, bundled by the project into one file, when the lane sets no case_kb
CHUNK_KB = 384                    # a chunk's cases together, when the lane sets no chunk_kb: about half a reader's context
CASE_KB_MAX = 1024                # the most a lane may set case_kb to
CHUNK_KB_MAX = 4096               # the most a lane may set chunk_kb to
CASE_MAX_BYTES = CASE_KB * 1024
MAX_CASES = 1000                  # cases in one chunk
FORMAT_MAX_BYTES = 1024 * 1024    # the answer format
TURN_BYTES = 32 * 1024            # a worker handed cases is given one more turn for each of these: it reads in parts


@dataclass(frozen=True)
class Limits:
    """The most one case, and a chunk's cases together, may be: the lane's case_kb and chunk_kb."""
    case_kb: int = CASE_KB
    chunk_kb: int = CHUNK_KB

    @property
    def case_bytes(self) -> int:
        return self.case_kb * 1024

    @property
    def chunk_bytes(self) -> int:
        return self.chunk_kb * 1024


DEFAULT = Limits()


def limits(agree: object) -> Limits:
    """An agreement lane's limits, from its agree settings."""
    return Limits(getattr(agree, "case_kb", CASE_KB), getattr(agree, "chunk_kb", CHUNK_KB))


def extra_turns(size: int) -> int:
    """The turns added for a worker handed this many bytes of cases: one for each TURN_BYTES."""
    return size // TURN_BYTES


class CasesError(ValueError):
    """A chunk cannot be handed to a reader. The message is fixed words and names, for `check`; `reason` is the same
    in fixed words with no case's name, for whatever the ledger keeps."""

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason or message


class FormatError(ValueError):
    """The answer format cannot be used. The message is fixed words."""


def chunks(cases: Path) -> list[str]:
    """The chunks in the cases folder, in name order: each folder directly in it. A file there (the format, a note)
    is not a chunk, and neither is a link or a hidden folder (a checkout's .git)."""
    try:
        found = [entry.name for entry in os.scandir(cases)
                 if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")]
    except OSError:
        return []
    return sorted(found)


def case_files(cases: Path, chunk: str, limit: Limits = DEFAULT) -> list[tuple[str, Path]]:
    """Each case in the chunk, by id, in id order. A case is a regular file directly in the chunk, named by NAME, of
    at most the lane's case_kb; a chunk holds at most MAX_CASES and at least one, and its cases come to at most the
    lane's chunk_kb. Anything else is refused, not passed over: a reader handed part of a chunk would agree on part
    of it."""
    if not NAME.fullmatch(chunk):
        raise CasesError(f"chunk {chunk!r}: a chunk's name is 1 to 64 characters from A-Z a-z 0-9 . _ -")
    folder = cases / chunk
    try:
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            raise CasesError(f"chunk {chunk}: not a folder")
        entries = list(os.scandir(folder))
    except OSError:
        raise CasesError(f"chunk {chunk}: it cannot be read") from None
    found: list[tuple[str, Path]] = []
    total = 0
    for entry in entries:
        if len(found) >= MAX_CASES:
            raise CasesError(f"chunk {chunk}: more than {MAX_CASES} cases")
        if entry.is_symlink():
            raise CasesError(f"chunk {chunk}: {entry.name} is a link", f"chunk {chunk}: a case is a link")
        if not entry.is_file(follow_symlinks=False):
            raise CasesError(f"chunk {chunk}: {entry.name} is not a file; a case is one file, directly in its chunk",
                             f"chunk {chunk}: something in it is not a file; a case is one file, directly in its chunk")
        if not NAME.fullmatch(entry.name):
            raise CasesError(f"chunk {chunk}: a case's name is 1 to 64 characters from A-Z a-z 0-9 . _ -")
        size = entry.stat(follow_symlinks=False).st_size
        if size > limit.case_bytes:
            raise CasesError(f"chunk {chunk}: {entry.name} is over {limit.case_kb} KB; the lane's case_kb is the most "
                             "one case may be",
                             f"chunk {chunk}: a case is over {limit.case_kb} KB")
        total += size
        found.append((entry.name, Path(entry.path)))
    if not found:
        raise CasesError(f"chunk {chunk}: it holds no case")
    if total > limit.chunk_bytes:
        raise CasesError(f"chunk {chunk}: its cases come to over {limit.chunk_kb} KB together; the lane's chunk_kb is "
                         "the most a reader is handed at once. Split the chunk",
                         f"chunk {chunk}: its cases come to over {limit.chunk_kb} KB together")
    return sorted(found)


def _refs(value: object) -> list[str]:
    """Every $ref and $dynamicRef in the format, wherever it is."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, each in value.items():
            if key in ("$ref", "$dynamicRef"):
                found.append(each if isinstance(each, str) else "")
            found += _refs(each)
    elif isinstance(value, list):
        for each in value:
            found += _refs(each)
    return found


@lru_cache(maxsize=16)
def _wrong(data: bytes) -> str | None:
    """Why these bytes are no answer format, or None. Asked once for the same bytes: the check of a large schema takes
    a good part of a second, and every chunk's look at its answers asks."""
    try:
        schema = json.loads(data)
    except (ValueError, RecursionError):
        return "the format is not JSON"
    if not isinstance(schema, (dict, bool)):
        return "the format is not a JSON Schema: it must be an object or true or false"
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return "the format is not a valid JSON Schema (2020-12)"
    except RecursionError:
        return "the format is nested too deeply"
    if any(not ref.startswith("#") for ref in _refs(schema)):
        return "the format has a $ref outside itself; a format must be self-contained"
    return None


def load_format(path: Path) -> dict | bool:
    """The answer format: a regular file of at most FORMAT_MAX_BYTES, JSON, a valid JSON Schema (2020-12), whose every
    reference is within itself. The validator is never given a way to fetch one either (compare.py)."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise FormatError("the format is not a regular file")
        with open(path, "rb") as file:
            data = file.read(FORMAT_MAX_BYTES + 1)
    except OSError:
        raise FormatError("the format cannot be read") from None
    if len(data) > FORMAT_MAX_BYTES:
        raise FormatError(f"the format is over {FORMAT_MAX_BYTES // (1024 * 1024)} MB")
    if (why := _wrong(data)) is not None:
        raise FormatError(why)
    return json.loads(data)
