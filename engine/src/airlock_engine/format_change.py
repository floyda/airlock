"""What changed between two answer formats, as a short list for the checker of a chunk agreed on the older one. A
unified diff of two JSON Schemas is mostly braces and repeats. This names each place that changed once and says how;
the whole of anything new is in the format as it is now, at the place named. Host side, no model."""
from __future__ import annotations

import json

# Lists whose order says nothing: their items are matched, not counted off.
UNORDERED = {"oneOf", "anyOf", "allOf", "enum", "required", "type"}
SHORT = 160   # a value longer than this is described by its fields, or cut, and is read in the format itself


def _said(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _fixed(item: object) -> dict | None:
    """What tells one item of a choice from the others: the fields it fixes to one value."""
    if not (isinstance(item, dict) and isinstance(item.get("properties"), dict)):
        return None
    return {name: each["const"] for name, each in item["properties"].items()
            if isinstance(each, dict) and "const" in each} or None


def _brief(value: object) -> str:
    """A value in a few words: itself when it is short; an object's fields by name, those it need not have marked `?`."""
    if len(said := _said(value)) <= SHORT:
        return said
    if isinstance(value, dict) and isinstance(value.get("properties"), dict):
        needed = value.get("required") if isinstance(value.get("required"), list) else []
        fields = ", ".join(f"{name}{'' if name in needed else '?'}" for name in value["properties"])
        fixed = _fixed(value)
        return "an object" + (f" with {_said(fixed)}" if fixed else "") + f", its fields: {fields}"
    return said[:SHORT] + " ... (cut short here)"


def _walk(before: object, after: object, place: str, name: str, found: list[tuple[str, str]]) -> None:
    if _said(before) == _said(after):
        return
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted({*before, *after}):
            inner = f"{place}/{key}"
            if key not in after:
                found.append((inner, f"taken away: {_brief(before[key])}"))
            elif key not in before:
                found.append((inner, f"new: {_brief(after[key])}"))
            else:
                _walk(before[key], after[key], inner, key, found)
        return
    if isinstance(before, list) and isinstance(after, list) and name in UNORDERED:
        gone = [each for each in before if _said(each) not in {_said(other) for other in after}]
        new = [each for each in after if _said(each) not in {_said(other) for other in before}]
        known = len(found)
        for each in list(gone):
            fixed = _fixed(each)
            same = [other for other in new if fixed and _fixed(other) == fixed]
            if len(same) == 1 and sum(_fixed(other) == fixed for other in gone) == 1:
                gone.remove(each)
                new.remove(same[0])
                _walk(each, same[0], f"{place}[{_said(fixed)}]", "", found)
        if len(gone) == len(new) == 1 and isinstance(gone[0], dict) and isinstance(new[0], dict):
            _walk(gone[0], new[0], f"{place}[{after.index(new[0])}]", "", found)
            return
        if gone:
            found.append((place, "no longer among them: " + "; ".join(map(_brief, gone))))
        if new:
            found.append((place, "new among them: " + "; ".join(map(_brief, new))))
        if len(found) == known:
            found.append((place, "the same items, in another order or number"))
        return
    found.append((place, f"was {_brief(before)}, is now {_brief(after)}"))


def listed(before: object, after: object) -> str:
    """Every place where the two formats differ, one line for each change; the same change made in several places is
    one entry that names them all."""
    found: list[tuple[str, str]] = []
    _walk(before, after, "", "", found)
    places: dict[str, list[str]] = {}
    for place, change in found:
        places.setdefault(change, []).append(place or "/")
    return "".join("".join(f"{place}\n" for place in at) + f"    {change}\n" for change, at in places.items())
