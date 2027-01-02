"""The map of marks: which of the older tests the checkers look at after a change to the rules. The product on the
ticket lane's base branch is built and plays the older tests in sandboxes, as a judge run does, and each test that runs
a marked function is picked. No model is asked, and what comes back from the sandbox is data.

The map turns itself on, and any part of it that is missing or fails leaves the run as it is without one: every older
test goes to the checkers. This module has what the `map` stage (stages/play_map.py), `airlock stubs` and `airlock
check` share (airlock-lab design note 2027-01-01-airlock-map-of-marks-design.md)."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml
from airlock_harness.trace import tracer_hash
from airlock_sandbox.launcher import BUILD_BRANCH, BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError

from . import agreement_files, format_change, gitio, lane_images, lanes, marks, scenarios
from .faults import Fault
from .forge import for_repo
from .ledger import Ledger
from .stages import implement, recheck

MANY = 120      # with no more older tests than this, one checker reads them all: there is nothing to save
PACK = 120      # the most tests one checker is handed when the map has picked them
TRIAL = 40      # the older tests played in both orders, to see whether the map can be used at all
TRIED = "map_trial"     # the ledger's event for a trial, passed or not
SAID = "map_said"       # what `airlock stubs` has to say of its trial, in one line
WRONG = "map_wrong"     # and for marks that the sample showed to miss a test
NAMES = 100_000         # the most names of functions taken from a trace
REASONS = {
    "off": "the lane has map: off",
    "few": f"{MANY} older tests or fewer are to be checked, so there is nothing to save",
    "no_scenarios": "the lane writes no hidden tests (scenarios), so there is nothing to play",
    "no_lane": "no ticket lane uses these hidden tests, so there is no product to play",
    "several_lanes": "several ticket lanes use these hidden tests; name one under recheck.map.lane",
    "no_marks": "the change to the rules has no marks",
    "bad_marks": "the marks cannot be used",
    "edit_missing": "an edit of the rules has no entry in the marks",
    "unknown_place": "the product has no function of a marked name",
    "wrong_before": "the sample has shown that these marks miss a test",
    "no_image": "the ticket lane's images are not built",
    "no_base": "the ticket lane's base branch could not be read",
    "build_failed": "the base branch does not build, so there is no product to play",
    "no_product": "none of the tests tried passed on the base branch, so there is no product to play",
    "old_image": "the sandbox image is older than the map; build the base image again",
    "sandbox_failed": "the sandbox failed",
    "no_trace": "airlock could not see which functions the product ran",
    "order": "some tests changed when played in another order",
    "error": "the map stopped on an error in airlock",
}


class Unused(Exception):
    """Why the map is not used: one key of REASONS, and what is said after it, for the owner, in counts and names."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def said(reason: object, detail: object = "") -> str:
    """Why, in words."""
    return REASONS.get(reason, REASONS["error"]) + (f": {detail}" if detail else "")   # type: ignore[call-overload]


def setting(given: lanes.Agree) -> lanes.Mapped | None:
    """The lane's settings for the map; None when it has no recheck, or has map: off."""
    found = given.recheck.map if given.recheck is not None else None
    return found if isinstance(found, lanes.Mapped) else None


def marks_file(given: lanes.Agree) -> Path:
    return setting(given).marks or given.cases.parent / marks.FILE


def product(config: lanes.Config, given: lanes.Agree) -> str:
    """The ticket lane whose product is played. Raises Unused when there is none, or no telling which."""
    if given.scenarios is None:
        raise Unused("no_scenarios")
    if (named := setting(given).lane) is not None:
        return named
    from .stages.judge_bases import _same   # here: it leads back to this module
    found = [name for name, lane in config.lanes.items() if _same(lane.holdouts, given.scenarios.holdouts)]
    if len(found) != 1:
        raise Unused("several_lanes" if found else "no_lane")
    return found[0]


# The change to the rules, as its edits

def edits(given: lanes.Agree, records: dict[str, dict]) -> dict[tuple, list[marks.Edit]]:
    """For each older version of the rules that the chunks were agreed on, with its answer format, every edit from it to
    the rules as they are now. `records` is each chunk's latest agreement. Raises recheck.Whole when one cannot be
    read back."""
    found: dict[tuple, list[marks.Edit]] = {}
    schema = agreement_files.load_format(given.format)
    with tempfile.TemporaryDirectory() as made:
        now = Path(made) / "now"
        try:
            implement._copy_spec(given.spec, now)
        except implement._Unfit:
            raise recheck.Whole("unreadable") from None
        for place, (key, record) in enumerate({version(each): each for each in records.values()}.items()):
            old = Path(made) / str(place)
            recheck.old_spec(given.spec, record.get("spec_commit"), old, record.get("spec_hash"))
            own = marks.edits(recheck._files(old), recheck._files(now))
            if recheck.format_hash(schema) != record.get("format_hash"):
                before = recheck.old_format(given.format, record.get("format_hash"))
                own += marks.format_edit(format_change.listed(before, schema).encode("utf-8"))
            found[key] = own
    return found


def version(record: dict) -> tuple:
    """What a chunk was agreed on: chunks that share it are shown one change."""
    return (str(record.get("spec_hash")), str(record.get("spec_commit")), str(record.get("format_hash")))


def every(found: dict[tuple, list[marks.Edit]]) -> list[marks.Edit]:
    """Every edit, once."""
    return list({each.name: each for own in found.values() for each in own}.values())


# The older tests, as the hidden tests have them

IDENT = re.compile(r"^id: .*$", re.M)


def scenario_ids(holdouts: Path, chunk: str, run: object, ids: list[str]) -> dict[str, str]:
    """The hidden test of each case of the chunk that the scenarios stage wrote from that run, by the case's id. Only
    the one line is read as YAML: there may be thousands of files."""
    found: dict[str, str] = {}
    for ident in ids:
        path = holdouts / "scenarios" / scenarios.file_name(chunk, ident)
        made = scenarios.written_by_stage(path)
        if made is None or made["chunk"] != chunk or made["run"] != run:
            continue
        try:
            line = IDENT.search(path.read_text(encoding="utf-8"))
            name = yaml.safe_load(line.group()).get("id") if line else None
        except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError):
            continue
        if isinstance(name, str):
            found[ident] = name
    return found


def spread(tests: list[str], count: int = TRIAL) -> list[str]:
    """`count` of the tests, as far apart in the list as they can be; all of them when there are fewer."""
    if len(tests) <= count:
        return list(tests)
    return [tests[place * len(tests) // count] for place in range(count)]


# Playing them

@dataclass(frozen=True)
class Played:
    """What came back from the sandbox, held to what was asked."""
    names: list[str]
    tests: dict[str, dict]   # by hidden test: result, refused, and ran, the marked functions it ran or None
    commit: str


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _read(path: Path, asked: list[str], places: list[str]) -> tuple[list[str], dict[str, dict], dict | None]:
    """The trace, as data: nothing that was not asked about is kept."""
    try:
        made = json.loads(path.read_bytes())
        names = [each for each in made["names"][:NAMES] if isinstance(each, str) and marks.PLACE.fullmatch(each)]
        tests: dict[str, dict] = {}
        for ident in asked:
            if not isinstance(each := made["tests"].get(ident), dict):
                continue
            ran = each.get("ran")
            held = [places[number] for number in ran] if isinstance(ran, list) and all(
                type(number) is int and 0 <= number < len(places) for number in ran) else None
            tests[ident] = {"result": each.get("result"), "refused": each.get("refused") is True, "ran": held}
        trial = made.get("trial")
        return names, tests, trial if isinstance(trial, dict) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Unused("sandbox_failed", "what it wrote cannot be read") from None


def image_key(tag: str | None, base: dict) -> str:
    """Identifies the image the tests run in."""
    return f"{tag or base.get('name')}@{base.get('id')}"


def trial(ledger: Ledger, lane: str, tracer: str, image: str | None = None) -> dict | None:
    """The latest trial of the ticket lane with this tracer, and with this image when one is given; None when there was
    none."""
    found = None
    for run in ledger.runs():
        for event in ledger.events(run.run_id):
            if event.kind == TRIED and (event.body.get("lane"), event.body.get("tracer")) == (lane, tracer) \
                    and image in (None, event.body.get("image")):
                found = event.body
    return found


def was_wrong(ledger: Ledger, marks_hash: str) -> bool:
    """Whether the sample has shown these very marks to miss a test, in any run."""
    return any(event.kind == WRONG and event.body.get("marks") == marks_hash
               for run in ledger.runs() for event in ledger.events(run.run_id))


def tracer(given: lanes.Agree) -> str:
    return tracer_hash(setting(given).trace)


def play(config: lanes.Config, name: str, given: lanes.Agree, *, tests: list[str], places: list[str], folder: Path,
         sandboxes, forge, ledger: Ledger, event: Callable[[str, dict], object], only_trial: bool = False) -> Played:
    """Build the ticket lane's base branch in a build sandbox, and play the hidden tests on it in a test sandbox with no
    network. When no trial has passed with this tracer and image, one comes first. Each is recorded through `event`.
    Raises Unused with why the map cannot be used."""
    try:
        return _play(config, name, given, tests, places, folder, sandboxes, forge, ledger, event, only_trial)
    finally:
        shutil.rmtree(folder / "clone.git", ignore_errors=True)   # the run keeps the trace, not the product


def _play(config: lanes.Config, name: str, given: lanes.Agree, tests: list[str], places: list[str], folder: Path,
          sandboxes, forge, ledger: Ledger, event: Callable[[str, dict], object], only_trial: bool) -> Played:
    lane = config.lanes[name]
    clone, out = folder / "clone.git", folder / "played"
    try:
        commit = (forge or for_repo(lane.repo)).clone(lane.repo.name, lane.repo.base, clone)
        gitio.bundle(clone, commit, BUILD_BRANCH, folder / "source.bundle")
    except Exception as exc:   # whatever a forge says when it cannot be reached
        raise Unused("no_base", type(exc).__name__) from None
    try:
        images = lane_images.for_run(lane, clone, commit, config.base)
    except Fault:
        raise Unused("no_image") from None
    own = tracer(given)
    image = image_key(images["run"], sandboxes.image())
    before = trial(ledger, name, own, image)
    first = [] if before is not None and before.get("ok") and not only_trial else spread(tests)
    asked = [] if only_trial else tests
    (folder / "wanted.json").write_text(json.dumps({"tests": asked, "trial": first, "places": places}))
    limit = lane.budgets.stage_minutes * 60
    try:
        sandboxes.trace(bundle=folder / "source.bundle", build_cmd=lane.build.command, built_dir=lane.build.built_dir,
                        holdouts=lane.holdouts, out=out, wanted=folder / "wanted.json", tracer=setting(given).trace,
                        test_limit=limit, max_mb=lane.build.max_mb, build_image=images["dev"], test_image=images["run"],
                        packages=lane.packages, build_limit=limit,
                        on_start=lambda role, made: event("sandbox_started", {"name": made, "role": role}))
    except BuildFailed:
        raise Unused("build_failed") from None
    except NoResults as exc:
        raise Unused("old_image" if exc.kind == "trace_unknown" else "sandbox_failed", "" if exc.kind == "trace_unknown"
                     else "the tests could not be played; harness.log in the stage's folder says why") from None
    except SandboxError as exc:
        raise Unused("sandbox_failed", type(exc).__name__) from None
    names, played, tried = _read(out / "trace.json", asked, places)
    if first:
        _tried(tried or {}, len(first), {"lane": name, "tracer": own, "image": image, "commit": commit}, event)
    keep_names(config, name, names, commit)
    return Played(names, played, commit)


def _tried(found: dict, asked: int, what: dict, event: Callable[[str, dict], object]) -> None:
    """Record the trial, and raise Unused when it did not pass."""
    counts = {key: _count(found.get(key)) for key in ("tests", "changed", "passed", "traced")}
    reason, detail = None, ""
    if counts["tests"] != asked:
        reason, detail = "sandbox_failed", "not every test of the trial was played"
    elif not counts["passed"]:
        reason = "no_product"
    elif not counts["traced"]:
        reason = "no_trace"
    elif counts["changed"]:
        reason, detail = "order", f"{counts['changed']} of {counts['tests']} tests"
    event(TRIED, {**what, **counts, "ok": reason is None, **({"reason": reason} if reason else {})})
    if reason is not None:
        raise Unused(reason, detail)


# The names of the product's functions, kept from the last play so that `check` can hold marks to them

def _names_file(config: lanes.Config, lane: str) -> Path:
    return config.dir / ".airlock" / "map" / f"{lane}.json"


def keep_names(config: lanes.Config, lane: str, names: list[str], commit: str) -> None:
    if not names:
        return
    path = _names_file(config, lane)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"commit": commit, "names": names}, indent=0) + "\n", encoding="utf-8")
    except OSError:
        pass   # a help for the one who writes marks, and no more


def kept_names(config: lanes.Config, lane: str) -> set[str]:
    try:
        return set(json.loads(_names_file(config, lane).read_text(encoding="utf-8"))["names"])
    except (OSError, ValueError, KeyError, TypeError):
        return set()


# The trial by itself, for `airlock stubs`

def _older(given: lanes.Agree) -> list[str]:
    """Every older test that has a hidden test, in the chunks' order."""
    found: list[str] = []
    for chunk in agreement_files.chunks(given.cases):
        try:
            record = recheck.agreed(given.answers, chunk)
        except recheck.Whole:
            continue
        found += scenario_ids(given.scenarios.holdouts, chunk, record.get("run"), sorted(record["answers"])).values()
    return found


def try_it(config: lanes.Config, name: str, folder: Path, *, sandboxes, forge, ledger: Ledger,
           event: Callable[[str, dict], object]) -> str | None:
    """Run the trial for a ticket lane whose product an agreement lane's map would play, and say what came of it in one
    line. None when no lane would, or no older test is there. It never raises: whatever it finds, the caller's own
    result stands."""
    for lane in config.agree.values():
        given = lane.agree
        try:
            if setting(given) is None or product(config, given) != name or not (tests := _older(given)):
                continue
            folder.mkdir(parents=True, exist_ok=True)
            play(config, name, given, tests=tests, places=[], folder=folder, sandboxes=sandboxes, forge=forge,
                 ledger=ledger, event=event, only_trial=True)
            return "map: ready"
        except Unused as why:
            return f"map: cannot be used, every older test will be checked: {said(why.reason, why.detail)}"
        except Exception as exc:
            return f"map: not tried ({type(exc).__name__})"
    return None


def asked(given: lanes.Agree, chunks: list[str]) -> dict | None:
    """What an agreement run records of its map before it starts: how many older tests its checkers would look at, and
    the marks; `unused` when it is plain already that it has no use for one. None when nothing is checked, or the lane
    has map: off."""
    if not chunks or given.recheck is None:
        return None
    if setting(given) is None:
        return {"unused": "off"}
    older = 0
    for chunk in chunks:
        try:
            older += len(agreement_files.case_files(given.cases, chunk, agreement_files.limits(given)))
        except agreement_files.CasesError:
            continue   # its checker says why
    if older <= MANY:
        return {"older": older, "unused": "few"}
    try:
        found = marks.load(marks_file(given))
    except marks.MarksError:
        found = None
    return {"older": older, "marks": found.hash if found is not None else None}
