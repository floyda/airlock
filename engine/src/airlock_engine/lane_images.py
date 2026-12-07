"""Which images a lane's sandboxes start from. The definitions are read from the base branch, never from a
ticket's branch: a worker cannot change the place its own work is built or judged in."""
from __future__ import annotations

from collections.abc import Callable

from airlock_sandbox import layers

from . import lanes

ROLES = ("dev", "run")   # dev: the worker and build sandboxes; run: the test sandbox


def resolve(where: str, images: lanes.Images | None,
            read: Callable[[str], str | None]) -> tuple[dict[str, str | None], list[str]]:
    """The image for each role (None: the airlock base) and what is wrong, each line starting with `where`.
    `read` gives a file's text on the base branch, or None when it is not there."""
    tags: dict[str, str | None] = dict.fromkeys(ROLES)
    found: list[str] = []
    if images is None:
        return tags, found
    for role in ROLES:
        path = getattr(images, role)
        said = f"{where}: images.{role}: "
        try:
            text = read(path)
        except Exception as exc:
            # The type only: the message could quote anything.
            found.append(f"{said}{path} could not be read from the base branch ({type(exc).__name__})")
            continue
        if text is None:
            found.append(f"{said}{path} is not on the base branch")
            continue
        if wrong := layers.problems(text):
            found += [f"{said}{path}: {each}" for each in wrong]
            continue
        try:
            name = layers.tag(text)
        except layers.LayerError as exc:
            found.append(f"{said}{exc}")   # airlock's own words, safe to show
            continue
        if why := layers.missing(name):
            found.append(f"{said}{why} for the base branch's {path}; run `airlock images`")
            continue
        tags[role] = name
    return tags, found
