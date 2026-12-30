"""Where the browser tests find a Chromium, and what they say when there is none."""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

# Where a Playwright download keeps the program, inside its folder: today's builds, then older ones.
PROGRAMS = ("chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chrome-mac*/Chromium.app/Contents/MacOS/Chromium", "chrome-linux*/chrome", "chrome-win*/chrome.exe",
            "chrome-headless-shell-*/chrome-headless-shell", "chrome-linux*/headless_shell")


def folders(home: Path, environ: Mapping[str, str], platform: str = sys.platform) -> list[Path]:
    """The folders Playwright downloads browsers to: the one PLAYWRIGHT_BROWSERS_PATH names, and the system's own."""
    own = home / ("Library/Caches" if platform == "darwin" else ".cache") / "ms-playwright"
    named = environ.get("PLAYWRIGHT_BROWSERS_PATH")
    return [Path(named), own] if named and named != "0" else [own]


def _build(folder: Path) -> int:
    number = folder.name.rsplit("-", 1)[-1]
    return int(number) if number.isdigit() else -1


def look(home: Path, environ: Mapping[str, str], own: str, platform: str = sys.platform) -> tuple[str | None, list[str]]:
    """The Chromium to use, and the places looked in, in order: the one AIRLOCK_CHROMIUM names, and then no other; the
    one this Playwright would start (`own`); and any that a Playwright of another version downloaded, the newest first,
    a whole Chromium before a headless one."""
    if given := environ.get("AIRLOCK_CHROMIUM"):
        return (given if Path(given).is_file() else None), [f"{given} (AIRLOCK_CHROMIUM)"]
    looked = [own]
    if Path(own).is_file():
        return own, looked
    for folder in folders(home, environ, platform):
        looked.append(f"{folder}/chromium*")
        for kind in ("chromium-*", "chromium_headless_shell-*"):
            for made in sorted(folder.glob(kind), key=_build, reverse=True):
                for program in PROGRAMS:
                    if found := next((each for each in sorted(made.glob(program)) if each.is_file()), None):
                        return str(found), looked
    return None, looked


def by_name(expression: str) -> bool:
    """Whether `-m` asks for the browser tests: `browser`, and not only `not browser`."""
    words = expression.replace("(", " ").replace(")", " ").split()
    return any(word == "browser" and (place == 0 or words[place - 1] != "not") for place, word in enumerate(words))


def missing(expression: str, why: str) -> None:
    """With no browser, the tests fail when they were asked for by name: a pass must mean that they ran. Otherwise they
    are skipped."""
    if by_name(expression):
        pytest.fail(why, pytrace=False)
    pytest.skip(why)
