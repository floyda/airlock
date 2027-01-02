"""`airlock-harness trace`: plays hidden tests on a build and says which of the named functions each one ran. Node and
Python programs are traced from outside, with no change to them: Node writes its own count of the functions it ran when
NODE_V8_COVERAGE names a folder, and Python loads trace_hook.py as its sitecustomize. For another language the owner
gives a program of their own, which is started in the entry point's place.

Each test is a fresh process, as in any run: in one long process Node folds small, busy functions into their callers
and its count then loses them. The program under test is sealed as always. It can write in the folder its trace goes
to, so what is there is data: read with a limit, never followed through a link, and a trace that is missing or cannot be
read says that there is none, never that nothing ran."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import runner, scorecard, sealed
from .loader import Holdouts, HoldoutsError
from .models import Scenario

HOOK = Path(__file__).with_name("trace_hook.py")
FILES = 200                       # the most trace files one step may leave
FILE_BYTES = 32 * 1024 * 1024     # the most one of them may hold
NAMES = 200_000                   # the most names of functions kept
WRITTEN = {   # how a function with a name of its own is written, by the ending of its file
    **dict.fromkeys((".js", ".mjs", ".cjs"), re.compile(
        r"\bfunction\s*\*?\s*([\w$]{1,120})\s*\("
        r"|\b(?:const|let|var)\s+([\w$]{1,120})\s*=\s*(?:async\b\s*)?(?:function\b|\([^()]{0,1000}\)\s*=>|[\w$]{1,120}\s*=>)")),
    ".py": re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(\w{1,120})[ \t]*\(", re.M)}
PLACE = re.compile(r"[\w.$#@+-]{1,120}:[\w$#]{1,120}")   # file:function, the file's name without its extension


def tracer_hash(own: Path | None = None) -> str:
    """Identifies what does the tracing: airlock's own tracer, or the owner's program."""
    digest = hashlib.sha256()
    for path in (Path(__file__), HOOK, *((own,) if own is not None else ())):
        digest.update(path.read_bytes() + b"\0")
    return "sha256:" + digest.hexdigest()


def place(path: str, function: str) -> str | None:
    """How a function is named: the file's own name with no folder and no extension, then the function's. A method goes
    by its own name alone. Two functions of one name are one place. None for one with no name that can be written."""
    name = function.rsplit(".", 1)[-1].split(" ")[-1]
    stem = os.path.splitext(os.path.basename(path))[0]
    made = f"{stem}:{name}"
    return made if PLACE.fullmatch(made) else None


def written(build: Path) -> set[str]:
    """The functions that the product's files hold as they are written. No trace names a function of a file that no test
    loads, or one that Node never had to read, and a mark on it is no mistake: no test ran it. Only forms whose name a
    trace would give as it stands here are looked for, so nothing that did run is taken for one that did not."""
    found: set[str] = set()
    for folder, _, names in os.walk(build):
        for name in names:
            path = Path(folder) / name
            if (form := WRITTEN.get(path.suffix)) is None:
                continue
            try:
                text = _read(path).decode("utf-8", "replace")
            except (OSError, ValueError):
                continue
            for match in form.finditer(text):
                if (made := place(name, match[match.lastindex])) is not None:
                    found.add(made)
                if len(found) > NAMES:
                    return found
    return found


@dataclass
class Played:
    """What one test did: how it ended, whether the program refused it, and what it ran."""
    exits: list[int] = field(default_factory=list)
    ran: set[str] | None = field(default_factory=set)   # None: a step left no trace


class Tracer:
    """Traces the steps of scenarios on one build. `own` is the owner's program, or None for airlock's."""

    def __init__(self, build: Path, hooks: Path, own: Path | None = None) -> None:
        self.build, self.hooks, self.own = Path(build).resolve(), hooks, own
        self.known: set[str] = set()
        hooks.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOOK, hooks / "sitecustomize.py")

    def folder(self, scratch: Path, index: int) -> Path:
        made = scratch / f"trace-{index}"
        made.mkdir()
        return made

    def env(self, env: dict[str, str], folder: Path) -> dict[str, str]:
        given = {"AIRLOCK_TRACE_DIR": str(folder), "AIRLOCK_TRACE_ROOT": str(self.build)}
        if self.own is None:
            path = [str(self.hooks), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
            given.update(NODE_V8_COVERAGE=str(folder), PYTHONPATH=os.pathsep.join(path))
        return {**env, **given}

    def command(self, program: list[str]) -> list[str]:
        return [str(self.own), *program] if self.own is not None else program

    def reads(self) -> list[Path]:
        return [self.hooks, *([self.own] if self.own is not None else [])]

    def take(self, folder: Path) -> set[str] | None:
        """The places a step ran, from what its program left in the folder; None when there is no trace of it, or not
        of all of it. Adds to the names known. The folder is then removed."""
        try:
            return self._take(folder)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
            return None
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _take(self, folder: Path) -> set[str] | None:
        ran: set[str] = set()
        product = False
        entries = []
        for entry in os.scandir(folder):
            entries.append(entry.name)
            if len(entries) > FILES:
                return None
        ended = {name.removesuffix(".json") for name in entries if name.endswith(".json")}
        if any(name.endswith(".begun") and name.removesuffix(".begun") not in ended for name in entries):
            return None   # a process that did not say what it ran
        for name in sorted(entries):
            if not name.endswith(".json"):
                continue
            said = json.loads(_read(folder / name))
            files, own, known = self._node(said) if isinstance(said.get("result"), list) else self._plain(said)
            product = product or files > 0
            ran |= own
            self.known |= known
        if len(self.known) > NAMES:
            raise ValueError("too many names")
        return ran if product else None   # a trace of some other program's files is no trace of the product

    def _node(self, said: dict) -> tuple[int, set[str], set[str]]:
        files, ran, known = 0, set(), set()
        for script in said["result"]:
            url = script["url"]
            if not url.startswith("file://"):
                continue
            path = os.path.realpath(urllib.parse.unquote(url.removeprefix("file://")))
            if not Path(path).is_relative_to(self.build):
                continue
            files += 1
            for each in script["functions"]:
                if each["functionName"] and (made := place(path, each["functionName"])) is not None:
                    known.add(made)
                    if each["ranges"][0]["count"] > 0:
                        ran.add(made)
        return files, ran, known

    def _plain(self, said: dict) -> tuple[int, set[str], set[str]]:
        """The form airlock's own hook and an owner's program write: how many of the product's files were loaded, and
        the functions run and known, each as its file and its name."""
        def named(listed: list) -> set[str]:
            return {made for path, name in listed if (made := place(path, name)) is not None}
        ran = named(said["ran"])
        return int(said["files"]), ran, named(said.get("known", [])) | ran


def _read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a file")
        data = file.read(FILE_BYTES + 1)
    if len(data) > FILE_BYTES:
        raise ValueError("too large")
    return data


def _wanted(holdouts: Holdouts, wanted: object) -> tuple[list[Scenario], list[Scenario], list[str]]:
    """The tests to play, those to try first, and the functions asked about, from the file the engine wrote."""
    if not (isinstance(wanted, dict) and all(isinstance(wanted.get(key), list)
                                             and all(isinstance(each, str) for each in wanted[key])
                                             for key in ("tests", "trial", "places"))):
        raise HoldoutsError("the file of tests to play is not as airlock writes it")
    by = {each.id: each for each in holdouts.scenarios}
    return ([by[each] for each in wanted["tests"] if each in by], [by[each] for each in wanted["trial"] if each in by],
            wanted["places"])


def play(holdouts: Holdouts, build: Path, wanted: object, *, own: Path | None = None, seal: bool | None = None,
         at_once: int | None = None) -> dict:
    """Play the tests and say what each ran, of the functions asked about. First the trial, when it is asked for: its tests
    one by one, then again in the opposite order. A test that ends otherwise, or runs other functions, the second time
    shows that one test changes another, or that the trace cannot be trusted; nothing more is then played."""
    tests, trial, places = _wanted(holdouts, wanted)
    if seal and not sealed.available():
        raise sealed.Unsealable(0, "cannot seal the program under test")
    seal = sealed.available() if seal is None else seal
    at_once = scorecard.side_by_side(holdouts, seal) if at_once is None else at_once
    with tempfile.TemporaryDirectory(prefix="airlock-", ignore_cleanup_errors=True) as tmp:
        tracer = Tracer(build, Path(tmp) / "hooks", own.resolve() if own is not None else None)
        said: dict[str, Played] = {}
        turn = iter(range(1 << 30))

        def one(scenario: Scenario, beside: bool) -> runner.Outcome:
            played = Played()
            scratch = Path(tmp) / f"{next(turn):06d}"
            outcome = runner.run_scenario(scenario, holdouts, build, scratch, seal=seal, beside=beside,
                                          trace=runner.Trace(tracer, played))
            shutil.rmtree(scratch, ignore_errors=True)
            said[scenario.id] = played
            return outcome

        tried = None
        if trial:
            there = {each.id: (one(each, False), said[each.id]) for each in trial}
            changed = 0
            for each in reversed(trial):
                again = (one(each, False), said[each.id])
                changed += again != there[each.id]
            tried = {"tests": len(trial), "changed": changed,
                     "passed": sum(outcome.result == "pass" for outcome, _ in there.values()),
                     "traced": sum(bool(each.exits) and each.ran is not None for _, each in there.values())}
            if changed or not tried["passed"] or not tried["traced"]:
                tests = []
        outcomes = _all(tests, at_once, one)
        names = tracer.known | (written(tracer.build) if own is None and tracer.known else set())
        return {"harness_version": scorecard.source_hash(), "tracer": tracer_hash(own), "trial": tried,
                "names": sorted(names)[:NAMES],
                "tests": {each.id: {"result": outcome.result,
                                    "refused": any(said[each.id].exits),
                                    "ran": None if said[each.id].ran is None or not said[each.id].exits
                                    else [number for number, name in enumerate(places) if name in said[each.id].ran]}
                          for each, outcome in zip(tests, outcomes)}}


def _all(tests: list[Scenario], at_once: int, one: Callable[[Scenario, bool], runner.Outcome]) -> list[runner.Outcome]:
    """Every test's outcome, side by side; one that did not pass beside others is played again alone, as in a run."""
    return scorecard.in_turn(tests, at_once, one, lambda first: False)
