#!/usr/bin/env python3
"""Fails if the repo mentions the demo product. airlock must stay generic.

Usage: check_generic.py [repo root]
Exit 0 when clean, 1 with one line per mention.
"""
import re
import subprocess
import sys
from pathlib import Path

BANNED = re.compile(r"licen[cs]e|issuer|verifier|entitlement", re.I)
# airlock's own MIT licence may be named: the file itself, the words "MIT License" and the file's name, upper case.
OWN_LICENCE = re.compile(r"MIT License|\bLICENSE\b")
# The notebook, the one repository airlock links to, names the demo in its file names: in a page, an address into it is
# not searched, and the words of the link are. The address holds path characters only and never `..`, so nothing
# glued after it, and no way out of the notebook, is excused. File names are never excused.
NOTEBOOK = re.compile(r"https://github\.com/floyda/airlock-lab/(?![\w\-./#%~]*\.\.)[\w\-./#%~]*")
# The two vendored protocol files carry their owner's SPDX line, which must stay as it is.
SKIP = {"tools/check_generic.py", "tools/test_check_generic.py", "uv.lock", "LICENSE",
        "engine/proto/supervisor_middleware.proto", "engine/proto/extension.proto"}
# The project contract is for any project: these files must not name a language, a package manager or a toolchain.
LANGUAGE = re.compile(r"\b(python|pip|pypi|uv|rust|cargo|crates?|npm|node|nodejs|java|maven|gradle|golang|ruby|gems?|"
                      r"dotnet|nuget|php|composer)\b", re.I)
GENERIC_ONLY = ("engine/src/airlock_engine/contract.py", "engine/src/airlock_engine/templates/",
                "engine/src/airlock_engine/prompts/", "docs/project-contract.md")


def find(root: Path) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    hits: list[str] = []
    for rel in listed:
        if rel in SKIP:
            continue
        if BANNED.search(rel):
            hits.append(f"{rel}: file name")
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            searched = OWN_LICENCE.sub("", line)
            if rel.endswith(".md"):
                searched = NOTEBOOK.sub("", searched)
            match = BANNED.search(searched)
            if match:
                hits.append(f"{rel}:{number}: mentions '{match.group(0)}'")
            if rel.startswith(GENERIC_ONLY) and (named := LANGUAGE.search(line)):
                hits.append(f"{rel}:{number}: names '{named.group(0)}': the project contract must not name a language")
    return hits


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    hits = find(root)
    for hit in hits:
        print(hit)
    if not hits:
        print("check_generic: clean")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
