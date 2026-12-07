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
# The two vendored protocol files carry their owner's SPDX line, which must stay as it is.
SKIP = {"tools/check_generic.py", "tools/test_check_generic.py", "uv.lock",
        "engine/proto/supervisor_middleware.proto", "engine/proto/extension.proto"}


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
            match = BANNED.search(line)
            if match:
                hits.append(f"{rel}:{number}: mentions '{match.group(0)}'")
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
