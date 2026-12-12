"""An agreement lane's files on the host: its chunks of cases and its answer format. Read here, checked here, and
never written. Every message is in fixed words, with a name of the owner's at most: never a case's text."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .tickets import NAME

CASE_MAX_BYTES = 64 * 1024        # one case, bundled by the project into one file
MAX_CASES = 1000                  # cases in one chunk
FORMAT_MAX_BYTES = 1024 * 1024    # the answer format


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


def case_files(cases: Path, chunk: str) -> list[tuple[str, Path]]:
    """Each case in the chunk, by id, in id order. A case is a regular file directly in the chunk, named by NAME, of
    at most CASE_MAX_BYTES; a chunk holds at most MAX_CASES and at least one. Anything else is refused, not passed
    over: a reader handed part of a chunk would agree on part of it."""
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
        if entry.stat(follow_symlinks=False).st_size > CASE_MAX_BYTES:
            raise CasesError(f"chunk {chunk}: {entry.name} is over {CASE_MAX_BYTES // 1024} KB",
                             f"chunk {chunk}: a case is over {CASE_MAX_BYTES // 1024} KB")
        found.append((entry.name, Path(entry.path)))
    if not found:
        raise CasesError(f"chunk {chunk}: it holds no case")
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
    try:
        schema = json.loads(data)
    except (ValueError, RecursionError):
        raise FormatError("the format is not JSON") from None
    if not isinstance(schema, (dict, bool)):
        raise FormatError("the format is not a JSON Schema: it must be an object or true or false")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise FormatError("the format is not a valid JSON Schema (2020-12)") from None
    except RecursionError:
        raise FormatError("the format is nested too deeply") from None
    if any(not ref.startswith("#") for ref in _refs(schema)):
        raise FormatError("the format has a $ref outside itself; a format must be self-contained")
    return schema
