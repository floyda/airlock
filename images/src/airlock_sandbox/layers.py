"""A lane's own images: a definition read from the base branch, built on top of the airlock base image."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

from . import image, paths

REPO = "airlock-layer"
BASE_ARG = "AIRLOCK_BASE"
DIRECTIVE = re.compile(r"^#\s*[A-Za-z_]+\s*=")
# airlock's own reader layer: the base and a JSON Schema library, for the sandboxes of readers, checkers and
# explainers. Built whenever the base is; named, as a lane's layer is, after its definition, the base and the harness.
READER_REPO = "airlock-reader"
READER = paths.HERE / "reader.Dockerfile"


class LayerError(Exception):
    """The image cannot be built, or was built and may not be used."""


def _instructions(text: str) -> list[tuple[str, str]]:
    """Each instruction as its word, upper case, and the rest of it. Comments and blank lines are gone and
    continued lines are joined. A here-document is not understood, so `problems` refuses any definition with one."""
    found: list[tuple[str, str]] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        pending += line
        # Only exactly one backslash continues the line: BuildKit continues only when the last backslash follows
        # a character that is not one, so two, three or more end the instruction here.
        if len(pending) - len(pending.rstrip("\\")) == 1:
            pending = pending[:-1] + " "
            continue
        found.append(_split(pending))
        pending = ""
    if pending.strip():
        found.append(_split(pending))
    return found


def _split(line: str) -> tuple[str, str]:
    """An instruction's word, upper case, and the rest of it. Docker takes any whitespace between them."""
    parts = line.split(None, 1)
    return parts[0].upper(), parts[1].strip() if len(parts) > 1 else ""


def _directives(text: str) -> bool:
    """Whether a comment before the first instruction is a parser directive: `# escape=` changes how lines are
    continued and `# syntax=` hands the build to another frontend, so either defeats the reading below."""
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            return False
        if DIRECTIVE.match(line):
            return True
    return False


def problems(text: str, arg: str = BASE_ARG) -> list[str]:
    """What is wrong with a definition's shape. It must start from the airlock base and from nothing else, and it
    is built with no context, so there are no files for it to copy in. arg is the build argument the base image is
    passed in: AIRLOCK_BASE, or a lane's own neutral name."""
    if text.startswith("\ufeff"):
        return ["the file starts with a byte order mark; save it without one"]
    if _directives(text):
        return ["parser directives are not allowed: a comment such as `# escape=` or `# syntax=` before the "
                "first instruction changes how the definition is read"]
    listed = _instructions(text)
    if any("<<" in rest for _, rest in listed):
        # A here-document's body would be read here as instructions, so nothing else said about it could be trusted.
        return ["here-documents are not understood by this check: write the lines out"]
    found: list[str] = []
    if not listed or listed[0] != ("ARG", arg):
        return [f"must begin with `ARG {arg}`, with no default"]
    if len(listed) < 2 or listed[1][0] != "FROM" or listed[1][1] not in (f"${{{arg}}}", f"${arg}"):
        found.append(f"the second instruction must be `FROM ${{{arg}}}`, with nothing after it")
    if sum(1 for word, _ in listed if word == "FROM") > 1:
        found.append("only one FROM is allowed: the image is the airlock base with layers on top")
    for word, rest in listed:
        if word in ("COPY", "ADD") and not rest.startswith("--from="):
            found.append(f"{word} has no files to copy: a definition is built with no context")
    return found


def tag(text: str, base: str | None = None, repo: str = REPO) -> str:
    """The image's name: it changes with the definition, with the base image, and with the harness. `base` is a
    lane file's base_image, if it names one, or the layer this one is built on."""
    base = image.inspect(paths.base(base))["id"]
    if base is None:
        raise LayerError("the base image cannot be asked about, so the layer has no name; "
                         "is Docker running and the base built?")
    digest = hashlib.sha256()
    for part in (text, base, image.harness_hash()):
        digest.update(part.encode() + b"\0")
    return f"{repo}:{digest.hexdigest()[:20]}"


def missing(name: str) -> str | None:
    """Why the image cannot be used, or None when it is there and holds this checkout's harness."""
    found, asked = image._ask(name)
    if not asked:
        return f"cannot ask Docker about the image {name}; is Docker running?"
    if found["id"] is None:
        return f"the image {name} is not built"
    if found["harness_hash"] is None:
        return f"the image {name} has no harness label"
    if found["harness_hash"] != image.harness_hash():
        return f"the image {name} holds an older harness than this checkout"
    return None


def _discard(image_id: str) -> None:
    """Remove a built image that must not be kept, but only when it has no name. The id may be the base image's
    own, or a good layer's, when the definition adds nothing or the build came from cache; removing it by id
    would delete those names too. A digest counts as a name: a base pulled by digest has no tag."""
    try:
        asked = subprocess.run(["docker", "image", "inspect", "--format", "[{{json .RepoTags}},{{json .RepoDigests}}]",
                                image_id], capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        tags, digests = json.loads(asked.stdout.decode()) if asked.returncode == 0 else (["unknown"], [])
        names = (tags or []) + (digests or [])
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
        return
    if not names:
        subprocess.run(["docker", "image", "rm", image_id], capture_output=True, stdin=subprocess.DEVNULL)


def build(text: str, base: str | None = None, arg: str = BASE_ARG, repo: str = REPO) -> str:
    """Build the image for this definition and return its name. The definition goes in on standard input, so
    there is no build context. The harness inside the result must be the one this checkout ships. The image has
    no name until that is checked, so the name never holds an image that changed it. `base` is a lane file's
    base_image, if it names one; `arg` the build argument the definition begins with."""
    base = paths.base(base)
    if found := problems(text, arg):
        raise LayerError("; ".join(found))
    if why := image.stale(base):
        raise LayerError(why)
    name = tag(text, base, repo)
    with tempfile.TemporaryDirectory() as tmp:
        iidfile = Path(tmp) / "id"
        built = subprocess.run(["docker", "build", "--iidfile", str(iidfile), "--build-arg",
                                f"{arg}={base}", "-"], input=text.encode())
        if built.returncode != 0:
            raise LayerError(f"docker build ended with exit status {built.returncode}")
        built_id = iidfile.read_text().strip()
    try:
        inside = image.inside_hash(built_id)
        if inside != image.harness_hash():
            raise LayerError("the harness package inside the built image is not the one this checkout ships: "
                             "the definition must leave /opt/airlock alone. The image was not kept")
        if subprocess.run(["docker", "tag", built_id, name]).returncode != 0:
            raise LayerError(f"docker tag could not name the image {name}. The image was not kept")
    except BaseException:
        _discard(built_id)
        raise
    return name


def reader_text() -> str:
    """airlock's reader layer's definition, as this checkout ships it."""
    return READER.read_text(encoding="utf-8")


def reader_tag(base: str | None = None) -> str:
    """The name of airlock's reader layer on `base` (the configured base image when none is given)."""
    return tag(reader_text(), base, READER_REPO)


def build_reader(base: str | None = None) -> str:
    """Build airlock's reader layer on `base` and return its name."""
    return build(reader_text(), base, repo=READER_REPO)
