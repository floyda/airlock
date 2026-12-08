"""The only place text for a worker is built. Everything a worker may be told is listed here:

- the ticket's body (and the spec folder, which the sandbox holds);
- the verdict list: each gate criterion's id and "met" or "not met"; for each that is not met, how many of the hidden
  checks under it fail and how many there are; how many distinct checks fail in all under the gate's criteria, and
  the same total after the tested attempt before. Whole numbers only: no check's id, input or output;
- "no new commit was found";
- "the build failed", with the end of the build log. The build sandbox never holds the hidden tests;
- "the commit was not taken because it changes CI workflows or actions", in fixed words;
- the project contract's brief (contract.brief): the lane's build command, built folder, size cap, package hosts, lock file path and image definition paths, which are the owner's, and the names and paths of the hidden tests' entry points, checked plain by tickets.entry_points.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

PROMPTS = Path(__file__).parent / "prompts"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
WORDS = ("met", "not met")
MAX_COUNT = 1_000_000
MAX_TAIL_BYTES = 16_000
MARKER = re.compile(r"@(TICKET|BUILD|RESULT|CONTRACT)@")


def whole(value: object) -> bool:
    """A whole number that may cross: from 0 to MAX_COUNT, and never a bool or a float."""
    return type(value) is int and 0 <= value <= MAX_COUNT


@dataclass(frozen=True)
class Verdicts:
    items: tuple[tuple[str, str], ...]
    # Only from a filter that counted: (failing, checks) for each item, in its order; the checks failing in all under
    # the gate's criteria; and that total after the tested attempt before, when there was one that was counted.
    counts: tuple[tuple[int, int], ...] | None = None
    failing_all: int | None = None
    before: int | None = None

    def __post_init__(self) -> None:
        for ident, word in self.items:
            if not isinstance(ident, str) or not NAME.fullmatch(ident) or word not in WORDS:
                raise ValueError("a verdict is a criterion id and met or not met")
        if self.counts is None:
            if self.failing_all is not None or self.before is not None:
                raise ValueError("a total comes only with the counts it is the total of")
            return
        if not isinstance(self.counts, tuple) or len(self.counts) != len(self.items):
            raise ValueError("there is one pair of counts for each verdict")
        for pair in self.counts:
            if not (isinstance(pair, tuple) and len(pair) == 2 and whole(pair[0]) and whole(pair[1])
                    and pair[0] <= pair[1]):
                raise ValueError("counts are two whole numbers, failing and checks, with failing no more than checks")
        if not whole(self.failing_all) or (self.before is not None and not whole(self.before)):
            raise ValueError("a total is a whole number")


@dataclass(frozen=True)
class NoCommit:
    pass


@dataclass(frozen=True)
class BuildFailed:
    log_tail: str


@dataclass(frozen=True)
class Refused:
    """The commit changed CI workflows and was not taken."""


Crossed = Verdicts | NoCommit | BuildFailed | Refused


def verdicts(gate: Sequence[str], criteria: Mapping[str, object]) -> Verdicts:
    """Each gate criterion, met or not met. Takes a scorecard's criteria map and nothing else from it."""
    return Verdicts(tuple((each, "met" if criteria.get(each) == "met" else "not met") for each in gate))


def _end(data: bytes) -> bytes:
    """The last MAX_TAIL_BYTES of data, without a character cut in half at the front."""
    if len(data) <= MAX_TAIL_BYTES:
        return data
    data = data[-MAX_TAIL_BYTES:]
    start = 0
    while start < len(data) and 0x80 <= data[start] < 0xC0:
        start += 1
    return data[start:]


def tail(path: Path, lines: int = 100) -> str:
    """The last lines of a log, and never more than MAX_TAIL_BYTES; only the end of the file is read."""
    try:
        with open(path, "rb") as file:
            file.seek(0, 2)
            file.seek(max(0, file.tell() - MAX_TAIL_BYTES))
            data = file.read()
    except OSError:
        return "(the build log is missing)\n"
    text = _plain(_end(data).decode(errors="ignore"))
    text = "".join(text.splitlines(keepends=True)[-lines:]) if lines > 0 else ""
    return _end(text.encode()).decode(errors="ignore")


def _plain(text: str) -> str:
    """Text with every control character gone but newline and tab: a NUL can never reach a command line, and a
    terminal's escapes never reach a worker. A carriage return ending a line goes with the rest."""
    return "".join(char for char in text if char in "\n\t" or unicodedata.category(char) != "Cc")


def results(crossed: Verdicts) -> tuple[tuple[str, str], ...]:
    """Each criterion's id and what is said of it: met, not met, or not met with its counts."""
    said = []
    for n, (ident, word) in enumerate(crossed.items):
        if crossed.counts is not None and word == "not met":
            failing, checks = crossed.counts[n]
            word += f" ({failing} of {checks} check{'' if checks == 1 else 's'} fail{'s' if failing == 1 else ''})"
        said.append((ident, word))
    return tuple(said)


def _said(crossed: Crossed) -> str:
    if isinstance(crossed, Verdicts):
        text = "".join(f"- {ident}: {word}\n" for ident, word in results(crossed))
        if crossed.failing_all is None:
            return text
        total = crossed.failing_all
        text += (f"\nIn all, {total} check{' fails' if total == 1 else 's fail'} under these criteria. "
                 "One check can count under more than one criterion.\n")
        if crossed.before is not None:
            text += f"After the attempt before this one, {crossed.before} failed.\n"
        return text
    if isinstance(crossed, NoCommit):
        return "No new commit was found on the branch. Only committed work is tested.\n"
    if isinstance(crossed, Refused):
        return ("Your last commit was not taken, because it changes files under `.github/workflows/` or "
                "`.github/actions/`. A worker may not change CI workflows or actions. Undo those changes and "
                "commit again.\n")
    return f"The build failed. The last lines of the build log:\n\n```\n{crossed.log_tail.rstrip()}\n```\n"


def _fill(template: str, ticket_body: str, build_command: str, result: str = "", contract: str = "") -> str:
    values = {"TICKET": ticket_body.rstrip("\n"), "BUILD": build_command, "RESULT": result.rstrip("\n"),
              "CONTRACT": contract.rstrip("\n")}
    # One pass over the template, so text that was put in is never taken for a marker.
    return MARKER.sub(lambda found: values[found.group(1)], (PROMPTS / template).read_text())


def first_prompt(ticket_body: str, build_command: str, contract: str = "") -> str:
    return _fill("implement.md", ticket_body, build_command, contract=contract)


def repair_prompt(ticket_body: str, build_command: str, crossed: Crossed, contract: str = "") -> str:
    return _fill("repair.md", ticket_body, build_command, _said(crossed), contract)


def from_filter(output: Mapping[str, object], before: int | None = None) -> Verdicts:
    """A filter stage's output as verdicts, with its counts when it has them (an older filter's has none). Only the
    id, the verdict and the two numbers are taken from each entry; the constructor refuses anything else."""
    listed = output.get("verdicts")
    if not isinstance(listed, list):
        raise ValueError("the filter output has no verdicts")
    items = tuple((each["id"], each["verdict"]) for each in listed)
    if "failing_all" not in output:
        return Verdicts(items)
    counts = tuple((each.get("failing"), each.get("checks")) for each in listed)
    return Verdicts(items, counts, output["failing_all"], before)  # type: ignore[arg-type]


def failing_totals(signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict],
                   upto: int) -> list[tuple[int, object]]:
    """Each tested attempt up to and including that iteration, in order: its iteration and the checks that failed in
    all after it, or None when its filter did not count them."""
    tested = sorted(iteration for stage, iteration in signals if stage == "filter" and 0 < iteration <= upto)
    return [(iteration, outputs.get(("filter", iteration), {}).get("failing_all")) for iteration in tested]


def from_run(signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict],
             iteration: int) -> Crossed | None:
    """What crosses to the worker from that iteration, or None when there is nothing."""
    if ("filter", iteration) in signals:
        output = outputs.get(("filter", iteration), {})
        if output.get("verdicts") is None:
            # The filter stage writes its verdicts on every signal; a repair must not be mistaken for a first run.
            raise ValueError(f"the filter output of iteration {iteration} has no verdicts")
        earlier = failing_totals(signals, outputs, iteration - 1)
        before = earlier[-1][1] if earlier and "failing_all" in output else None
        return from_filter(output, before)  # type: ignore[arg-type]
    if signals.get(("validate", iteration)) == "build_failed":
        log = outputs.get(("validate", iteration), {}).get("build_log")
        return BuildFailed(tail(Path(log)) if log else "(the build log is missing)\n")
    if signals.get(("collect", iteration)) == "no_commit":
        # Only the fixed word is read from the output; nothing else in it reaches a worker.
        return Refused() if outputs.get(("collect", iteration), {}).get("refused") == "workflows" else NoCommit()
    return None
