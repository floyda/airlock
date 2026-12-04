"""Compares what a program produced with what a scenario expects."""
from __future__ import annotations

import json
from collections.abc import Mapping

from .models import Match


def _same(a: object, b: object) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key is repeated")
    return found


def matches(match: Match, actual: bytes, fixtures: Mapping[str, bytes]) -> str | None:
    """None when actual matches; otherwise a short reason. Never raises on any actual."""
    if match.kind == "exact":
        return None if actual == match.value.encode() else "differs from the expected text"
    if match.kind == "not_empty":
        return None if actual else "is empty"
    if match.kind == "file":
        return None if actual == fixtures[match.value] else "differs from the expected file"
    try:
        got = json.loads(actual.decode("utf-8"), parse_constant=_refuse_constant, object_pairs_hook=_unique_keys)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return "is not JSON"
    return None if _same(got, match.value) else "differs from the expected JSON"
