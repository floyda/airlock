"""Which images a lane's sandboxes start from. The definitions are read from the base branch, never from a
ticket's branch: a worker cannot change the place its own work is built or judged in."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from airlock_sandbox import layers, paths

from . import gitio, lanes
from .faults import Fault

ROLES = ("dev", "run")   # dev: the worker and build sandboxes; run: the test sandbox


def resolve(where: str, images: lanes.Images | None, read: Callable[[str], str | None],
            base: str = paths.DEFAULT_IMAGE) -> tuple[dict[str, str | None], list[str]]:
    """The image for each role (None: the airlock base) and what is wrong, each line starting with `where`.
    `read` gives a file's text on the base branch, or None when it is not there. `base` is the base image
    the lane file goes by (`Config.base`): a layer's name follows the base it is built on."""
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
            name = layers.tag(text, base)
        except layers.LayerError as exc:
            found.append(f"{said}{exc}")   # airlock's own words, safe to show
            continue
        if why := layers.missing(name):
            found.append(f"{said}{why} for the base branch's {path}; run `airlock images`")
            continue
        tags[role] = name
    return tags, found


def for_run(images: lanes.Images | None, clone: Path, base_commit: str,
            base: str = paths.DEFAULT_IMAGE) -> dict[str, str | None]:
    """The image for each role, worked out again from the base commit in the run's own clone. A stage must not go
    by a name recorded earlier: a run resumed after the base image or the harness was rebuilt, or after the lane
    gained images, uses the image that is right now, read from the commit the ticket's branch started at, and
    never falls back to the airlock base when the lane names images."""
    tags, wrong = resolve("the lane", images, lambda path: gitio.show(clone, base_commit, path), base)
    if wrong:
        raise Fault("misconfigured", wrong[0])
    return tags
