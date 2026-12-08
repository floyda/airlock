#!/usr/bin/env python3
"""Fails if a tracked Markdown page links to a file or a heading that is not there.

Usage: check_docs.py [repo root]
Exit 0 when clean, 1 with one line per broken link.
Web and mail links are not followed. Links in code, fenced or inline, are not links.
"""
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

FENCE = re.compile(r"^\s{0,3}(```|~~~)")
INLINE_CODE = re.compile(r"(`+).*?\1")
INLINE_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]*)>?(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?")
NOT_FOLLOWED = re.compile(r"^(https?:|mailto:)", re.I)
ATX = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
HTML_ANCHOR = re.compile(r"<a\s[^>]*(?:id|name)=\"([^\"]+)\"", re.I)
# An image in HTML, as a page embeds a picture with a light and a dark source: src holds one path, srcset a list of
# paths, each perhaps with a size after it.
IMAGE_SOURCE = re.compile(r"<(?:img|source)\s[^>]*?\b(src|srcset)=\"([^\"]+)\"", re.I)


def lines_outside_code(text: str, inline: bool = False) -> list[tuple[int, str]]:
    """The lines outside fences; with `inline`, inline code is kept (a heading's slug includes it)."""
    kept: list[tuple[int, str]] = []
    fence = ""
    for number, line in enumerate(text.splitlines(), start=1):
        opened = FENCE.match(line)
        if fence:
            if opened and opened.group(1) == fence:
                fence = ""
            continue
        if opened:
            fence = opened.group(1)
            continue
        kept.append((number, line if inline else INLINE_CODE.sub(" ", line)))
    return kept


def slug(heading: str) -> str:
    """GitHub's rule: the heading's text in lower case, punctuation dropped, each space a hyphen."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def anchors(text: str) -> set[str]:
    found: set[str] = set()
    seen: dict[str, int] = {}
    previous = ""
    for _, line in lines_outside_code(text, inline=True):
        found.update(HTML_ANCHOR.findall(line))
        heading = ATX.match(line)
        title = heading.group(1) if heading else (previous if previous.strip() and SETEXT.match(line) else None)
        previous = line
        if title is None:
            continue
        base = slug(title)
        count = seen.get(base, 0)
        seen[base] = count + 1
        found.add(base if count == 0 else f"{base}-{count}")
    return found


def find(root: Path) -> list[str]:
    listed = subprocess.run(["git", "ls-files", "*.md"], cwd=root, capture_output=True, text=True,
                            check=True).stdout.splitlines()
    cache: dict[Path, set[str]] = {}
    hits: list[str] = []
    for rel in listed:
        page = root / rel
        try:
            text = page.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in lines_outside_code(text):
            sources = [path.split()[0] for kind, value in IMAGE_SOURCE.findall(line)
                       for path in (value.split(",") if kind.lower() == "srcset" else [value]) if path.strip()]
            for target in INLINE_LINK.findall(line) + REFERENCE.findall(line) + sources:
                if not target or NOT_FOLLOWED.match(target):
                    continue
                path, _, anchor = unquote(target).partition("#")
                if not path:
                    dest = page
                elif path.startswith("/"):
                    dest = root / path.lstrip("/")
                else:
                    dest = page.parent / path
                try:
                    shown = Path(os.path.normpath(dest)).relative_to(root).as_posix()
                except ValueError:
                    hits.append(f"{rel}:{number}: {target} leaves the repository")
                    continue
                if not dest.exists():
                    hits.append(f"{rel}:{number}: no file {shown}")
                elif anchor and dest.suffix == ".md" and dest.is_file():
                    key = dest.resolve()
                    if key not in cache:
                        cache[key] = anchors(dest.read_text(encoding="utf-8"))
                    if anchor not in cache[key]:
                        hits.append(f"{rel}:{number}: no heading #{anchor} in {shown}")
    return hits


def main() -> int:
    root = (Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
    hits = find(root)
    for hit in hits:
        print(hit)
    if not hits:
        print("check_docs: clean")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
