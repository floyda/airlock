"""Hidden-test scenarios written from a chunk's agreed answers, by the owner's template, on the host and with no model.

The template is a scenario with holes. A hole is a mapping `{from: case | answer, member: NAME}`, with `as: text` if
the value is wanted as its JSON text: it is replaced by that member's value, whole. A filled-in value is never looked
into again, so nothing a case or an answer holds can change the scenario's shape. Each scenario written starts with a
fixed line naming the chunk, the run and the spec it came from; only files with that line are ever removed.
Every message here is in fixed words; a case is named only where the caller keeps it apart (TemplateError.case)."""
from __future__ import annotations

import copy
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from airlock_harness.loader import RepeatedKey, yaml_documents

TEMPLATE_MAX_BYTES = 256 * 1024
PREFIX = "answers--"
FIRST = re.compile(r"# Written by airlock from (?P<chunk>[A-Za-z0-9._-]+)/(?P<run>[A-Za-z0-9._-]+), spec "
                   r"(?P<spec>[A-Za-z0-9:]+)\. Do not edit: change the template and agree the chunk again\.")
PLACEHOLDERS = re.compile(r"\{([^{}]*)\}")
HARNESS_MARKS = ("{twin:", "{work}")   # what the harness replaces in a step's args and env (runner.py)
HOLE_KEYS = ({"from", "member"}, {"from", "member", "as"})


class TemplateError(ValueError):
    """The template cannot be used, or cannot be applied to one case. The message is fixed words; `case` names the
    case it was applied to, if any, and is kept only in the run's folder."""

    def __init__(self, message: str, case: str | None = None) -> None:
        super().__init__(message)
        self.case = case


class StrayFile(ValueError):
    """A file named as the stage names its own, without the stage's first line. Nothing was removed or written."""


@dataclass(frozen=True)
class Rule:
    when: dict
    body: dict                       # the scenario's members other than id and criteria: steps, twin_env, may_pass
    criteria: list | None = None     # a fixed list for this rule's scenarios, in place of the template's


@dataclass(frozen=True)
class Template:
    id: str
    criteria: list | dict | None   # None only when every rule gives its own
    rules: tuple[Rule, ...]


def _is_hole(value: object) -> bool:
    return isinstance(value, dict) and set(value) in HOLE_KEYS and value.get("from") in ("case", "answer")


def _holes(value: object) -> list[dict]:
    """Every hole in a part of the template."""
    if _is_hole(value):
        return [value]  # type: ignore[list-item]
    if isinstance(value, dict):
        return [hole for each in value.values() for hole in _holes(each)]
    if isinstance(value, list):
        return [hole for each in value for hole in _holes(each)]
    return []


def _hole_problems(value: object, where: str) -> list[str]:
    """A mapping that looks like a hole but is not a good one."""
    found: list[str] = []
    if isinstance(value, dict):
        if "from" in value and "member" in value and not _is_hole(value):
            found.append(f"{where}: a hole is {{from: case or answer, member: NAME}}, with as: text if wanted")
        elif _is_hole(value):
            if not (isinstance(value["member"], str) and value["member"]):
                found.append(f"{where}: a hole's member is the name of a top-level member")
            if "as" in value and value["as"] != "text":
                found.append(f"{where}: a hole's as takes only text")
        else:
            for key, each in value.items():
                found += _hole_problems(each, f"{where}.{key}")
    elif isinstance(value, list):
        for number, each in enumerate(value):
            found += _hole_problems(each, f"{where}[{number}]")
    return found


def load_template(path: Path) -> Template:
    """The owner's template, read safely and checked for shape. Raises TemplateError in fixed words."""
    try:
        data = path.read_bytes()
    except OSError:
        raise TemplateError("the scenarios template cannot be read") from None
    if len(data) > TEMPLATE_MAX_BYTES:
        raise TemplateError(f"the scenarios template is larger than {TEMPLATE_MAX_BYTES // 1024} KB")
    try:
        text = data.decode("utf-8")
        if _uses_anchors_or_tags(text):
            raise TemplateError("the scenarios template may not use YAML anchors, aliases or tags")
        documents = yaml_documents(text)
    except RepeatedKey:
        raise TemplateError("the scenarios template repeats a key") from None
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
        raise TemplateError("the scenarios template is not YAML") from None
    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise TemplateError("the scenarios template is one YAML mapping")
    raw = documents[0]
    problems: list[str] = []
    if stray := sorted(set(map(str, raw)) - {"id", "criteria", "rules"}):
        problems.append(f"the scenarios template takes only id, criteria and rules; it has: {', '.join(stray)}")
    ident = raw.get("id")
    if not isinstance(ident, str) or any(name not in ("chunk", "stem") for name in PLACEHOLDERS.findall(ident)):
        problems.append("the template's id is text, with {chunk} and {stem} its only placeholders")
    criteria = raw.get("criteria")
    if isinstance(criteria, dict):
        if set(criteria) != {"from", "member", "map"} or criteria.get("from") != "case" or \
                not isinstance(criteria.get("member"), str) or not isinstance(criteria.get("map"), dict) or \
                not all(isinstance(each, list) and each and all(isinstance(name, str) for name in each)
                        for each in criteria["map"].values()):
            problems.append("the template's criteria are a list, or {from: case, member: NAME, map: {VALUE: [...]}}")
    elif criteria is None and isinstance(raw.get("rules"), list) and raw["rules"] and \
            all(isinstance(rule, dict) and "criteria" in rule for rule in raw["rules"]):
        pass   # every rule gives its own
    elif not (isinstance(criteria, list) and criteria and all(isinstance(each, str) for each in criteria)):
        problems.append("the template's criteria are a list, or {from: case, member: NAME, map: {VALUE: [...]}}")
    rules = raw.get("rules")
    made: list[Rule] = []
    if not (isinstance(rules, list) and rules):
        problems.append("the template's rules are a list of at least one rule")
        rules = []
    for number, rule in enumerate(rules, start=1):
        where = f"rule {number}"
        if not isinstance(rule, dict) or not isinstance(rule.get("when"), dict) or "steps" not in rule:
            problems.append(f"{where}: a rule is a mapping with when (a mapping) and steps")
            continue
        if stray := sorted(set(map(str, rule)) - {"when", "steps", "twin_env", "criteria", "may_pass"}):
            problems.append(f"{where}: a rule takes only when, steps, twin_env, criteria and may_pass; it has: "
                            f"{', '.join(stray)}")
        allowed = rule.get("may_pass")
        if allowed is not None and not (isinstance(allowed, list) and allowed
                                        and all(isinstance(each, str) for each in allowed)):
            problems.append(f"{where}: a rule's may_pass is a fixed list of stub names")
        own = rule.get("criteria")
        if own is not None and not (isinstance(own, list) and own and all(isinstance(each, str) for each in own)):
            problems.append(f"{where}: a rule's criteria are a fixed list")
        if _holes(rule["when"]):
            problems.append(f"{where}: when holds no hole")
        # may_pass is written into each scenario the rule makes, as it is: the stubs its scenarios may pass.
        body = {key: value for key, value in rule.items() if key in ("steps", "twin_env", "may_pass")}
        problems += _hole_problems(body, where)
        made.append(Rule(rule["when"], body, own if isinstance(own, list) else None))
    if problems:
        raise TemplateError("; ".join(problems))
    return Template(ident, criteria, tuple(made))  # type: ignore[arg-type]


def _uses_anchors_or_tags(text: str) -> bool:
    """Whether the YAML text holds an anchor, an alias or a tag, as the parser sees them, not as text."""
    try:
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, (yaml.AnchorToken, yaml.AliasToken, yaml.TagToken)):
                return True
    except yaml.YAMLError:
        return False   # said as "not YAML" by the reader
    return False


def _has(got: object, wanted: object) -> bool:
    """`json_has`'s rule: an object holds every member wanted names, looked into by the same rule; anything else,
    a list included, is equal as JSON."""
    if isinstance(wanted, dict):
        return isinstance(got, dict) and all(key in got and _has(got[key], value) for key, value in wanted.items())
    return _same(got, wanted)


def _same(a: object, b: object) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def _json_value(value: object) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                return False
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, float) and not math.isfinite(item):
            return False
        elif item is not None and not isinstance(item, (str, int, float)):
            return False
    return True


def stem(case_id: str) -> str:
    """The case's id without its extension."""
    return Path(case_id).stem if "." in case_id.lstrip(".") else case_id


def render(template: Template, chunk: str, case_id: str, case: object, answer: object) -> dict:
    """The scenario for one case and its agreed answer, by the first rule whose `when` the answer holds."""
    def fill(value: object) -> object:
        if _is_hole(value):
            given = case if value["from"] == "case" else answer  # type: ignore[index]
            if not isinstance(given, dict):
                raise TemplateError(f"the {value['from']} is not a JSON object", case_id)  # type: ignore[index]
            if value["member"] not in given:  # type: ignore[index]
                raise TemplateError(f"the {value['from']} has no member named by a hole", case_id)  # type: ignore[index]
            found = copy.deepcopy(given[value["member"]])  # type: ignore[index]
            if any(mark in json.dumps(found, ensure_ascii=False) for mark in HARNESS_MARKS):
                raise TemplateError(f"the {value['from']}'s value holds {{twin: or {{work}}, which the harness would "  # type: ignore[index]
                                    "replace with a path", case_id)
            if value.get("as") == "text":  # type: ignore[union-attr]
                return json.dumps(found, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            return found
        if isinstance(value, dict):
            return {key: fill(each) for key, each in value.items()}
        if isinstance(value, list):
            return [fill(each) for each in value]
        return copy.deepcopy(value)

    rule = next((each for each in template.rules if _has(answer, each.when)), None)
    if rule is None:
        raise TemplateError("no rule's when holds for the answer", case_id)
    if rule.criteria is not None:
        criteria = list(rule.criteria)
    elif isinstance(template.criteria, dict):
        member = template.criteria["member"]
        if not isinstance(case, dict) or member not in case:
            raise TemplateError("the case has no member named by criteria", case_id)
        value = case[member]
        if not isinstance(value, str) or value not in template.criteria["map"]:
            raise TemplateError("the case's value for criteria is not in the template's map", case_id)
        criteria = list(template.criteria["map"][value])
    else:
        criteria = list(template.criteria)
    ident = template.id.replace("{chunk}", chunk).replace("{stem}", stem(case_id))
    scenario = {"id": ident, "criteria": criteria, **fill(rule.body)}  # type: ignore[dict-item]
    if not _json_value(scenario):
        raise TemplateError("the scenario holds a value JSON cannot say", case_id)
    return scenario


class _Plain(yaml.SafeDumper):
    def ignore_aliases(self, data: object) -> bool:
        return True


def first_line(chunk: str, run_id: str, spec: str) -> str:
    return (f"# Written by airlock from {chunk}/{run_id}, spec {spec}. Do not edit: change the template and agree "
            "the chunk again.")


RUN_ID = re.compile(r"[A-Za-z0-9._-]+")
SPEC_HASH = re.compile(r"sha256:[0-9a-f]+")
CARRIED = re.compile(r"# Carried from (?P<run>[A-Za-z0-9._-]+) by recheck on spec (?P<spec>sha256:[0-9a-f]+)\.")


def carried_line(from_run: str, spec: str) -> str:
    """The second line of a scenario whose answer recheck carried: the run it was carried from and the spec that
    run agreed it on. Neither reader read it again on the spec as it is now. The harness never reads it."""
    return f"# Carried from {from_run} by recheck on spec {spec}."


def dumps(scenario: dict, chunk: str, run_id: str, spec: str, carried: tuple[str, str] | None = None) -> bytes:
    """A scenario file: the fixed first line, the carried line when recheck carried its answer, then YAML with sorted
    keys and no anchors. The same in, the same bytes."""
    text = yaml.dump(scenario, Dumper=_Plain, sort_keys=True, default_flow_style=False, allow_unicode=True,
                     width=4096)
    second = carried_line(*carried) + "\n" if carried is not None else ""
    return (first_line(chunk, run_id, spec) + "\n" + second + text).encode("utf-8")


def file_name(chunk: str, case_id: str) -> str:
    return f"{PREFIX}{chunk}--{stem(case_id)}.yaml"


def written_by_stage(path: Path) -> dict | None:
    """The chunk, run and spec named on a scenario file's first line, when it is the stage's; else None."""
    try:
        with open(path, "rb") as file:
            line = file.readline(1024).decode("utf-8").rstrip("\n")
    except (OSError, UnicodeDecodeError):
        return None
    found = FIRST.fullmatch(line)
    return found.groupdict() if found else None


def carried_scenarios(holdouts: Path) -> dict[str, str]:
    """On the host: each scenario in the hidden tests that the stage wrote from an answer recheck carried, by its id,
    with its chunk. A file that cannot be read, or whose id cannot be found, is left out."""
    found: dict[str, str] = {}
    try:
        entries = sorted(os.scandir(holdouts / "scenarios"), key=lambda entry: entry.name)
    except OSError:
        return found
    for entry in entries:
        if not (entry.name.startswith(PREFIX) and entry.name.endswith(".yaml")) \
                or not entry.is_file(follow_symlinks=False):
            continue
        try:
            text = Path(entry.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = text.split("\n", 2)
        said = FIRST.fullmatch(lines[0])
        if said is None or len(lines) < 2 or CARRIED.fullmatch(lines[1]) is None:
            continue
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if isinstance(data, dict) and isinstance(data.get("id"), str):
            found[data["id"]] = said["chunk"]
    return found


def _own(folder: Path, chunk: str) -> tuple[list[Path], list[Path]]:
    """The chunk's files written by the stage, and any file named like them that is not."""
    mine: list[Path] = []
    stray: list[Path] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
    except FileNotFoundError:
        return [], []
    for entry in entries:
        if not (entry.name.startswith(f"{PREFIX}{chunk}--") and entry.name.endswith(".yaml")):
            continue
        said = written_by_stage(Path(entry.path)) if entry.is_file(follow_symlinks=False) else None
        (mine if said is not None and said["chunk"] == chunk else stray).append(Path(entry.path))
    return mine, stray


@dataclass
class Written:
    """What write_chunk did, so that it can be undone."""
    folder: Path
    written: list[Path] = field(default_factory=list)
    removed: dict[Path, bytes] = field(default_factory=dict)
    made_folder: bool = False

    def undo(self) -> None:
        """Put the folder back as it was before write_chunk."""
        for path in self.written:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        for path, data in self.removed.items():
            path.write_bytes(data)
        if self.made_folder:
            try:
                self.folder.rmdir()
            except OSError:
                pass   # something else is in it now


@dataclass
class Batch:
    """What one `airlock run` wrote into the hidden tests, over all its pools: they are tried on the stubs once, after
    the last one, and a weak test puts back everything the run wrote."""
    last: bool = True                                  # whether the run now going is the last: it tries the stubs
    owed: list[str] = field(default_factory=list)      # chunks agreed by an earlier run whose scenarios were put back
    done: list[Written] = field(default_factory=list)
    reached: bool = False                              # whether the run now going came to its scenarios stage
    untried: bool = False                              # something was written since the stubs were last tried

    def undo(self, since: int = 0) -> None:
        """Put back what was written, the latest first; with `since`, only what was written after that many."""
        while len(self.done) > since:
            self.done.pop().undo()
        self.untried = self.untried and bool(self.done)


def write_chunk(holdouts: Path, chunk: str, run_id: str, spec: str, scenarios: dict[str, dict],
                carried: dict[str, tuple[str, str]] | None = None) -> Written:
    """Replace the chunk's scenarios with these, one for each case id, in the folder's scenarios/. A case named in
    `carried` (its run and spec) is marked as carried. Files the stage did not write are never touched; one named as
    the stage names its own stops it before anything changes."""
    folder = holdouts / "scenarios"
    mine, stray = _own(folder, chunk)
    if stray:
        raise StrayFile(f"{len(stray)} file(s) in the hidden tests' scenarios/ are named as this chunk's written "
                        "scenarios but were not written by airlock; move or rename them")
    names = [file_name(chunk, case_id) for case_id in scenarios]
    if len(set(names)) != len(names):
        raise TemplateError("two of the chunk's cases give one scenario file name (the same id but its extension)")
    done = Written(folder, made_folder=not folder.exists())
    folder.mkdir(parents=True, exist_ok=True)
    try:
        for path in mine:
            done.removed[path] = path.read_bytes()
            path.unlink()
        for case_id, scenario in scenarios.items():
            path = folder / file_name(chunk, case_id)
            with open(path, "xb") as file:
                done.written.append(path)
                file.write(dumps(scenario, chunk, run_id, spec, (carried or {}).get(case_id)))
    except BaseException:
        done.undo()
        raise
    return done


HAND_WRITTEN = re.compile(r"# hand-written: \S.*")


def unmarked_by_hand(holdouts: Path) -> list[str]:
    """The scenario files in the folder that the stage did not write and whose first line is not
    `# hand-written: <why>`. No reader agreed their expected results, and neither validate nor stubs can see a
    wrong one, so each should be a choice the owner made and wrote down."""
    found: list[str] = []
    try:
        entries = sorted(os.scandir(holdouts / "scenarios"), key=lambda entry: entry.name)
    except OSError:
        return found
    for entry in entries:
        if not entry.name.endswith(".yaml") or not entry.is_file(follow_symlinks=False):
            continue
        if written_by_stage(Path(entry.path)) is not None:
            continue
        try:
            with open(entry.path, "rb") as file:
                line = file.readline(1024).decode("utf-8").rstrip("\n")
        except (OSError, UnicodeDecodeError):
            line = ""
        if not HAND_WRITTEN.fullmatch(line):
            found.append(entry.name)
    return found


def older(holdouts: Path, now: str) -> int:
    """How many chunks are still to be agreed again before a ticket could use these hidden tests: those whose
    scenarios name another spec than `now`, when the folder holds scenarios of more than one. Otherwise 0."""
    named = specs_named(holdouts)
    return len({chunk for spec, chunks in named.items() if spec != now for chunk in chunks}) if len(named) > 1 else 0


REWRITE = "rewrite"   # in a chunk's answers folder: its scenarios are to be written again, though they are in place


def written_from(holdouts: Path, idents: set[str]) -> set[tuple[str, str]]:
    """The chunk and run that the stage wrote each of these scenarios from. One it did not write is left out."""
    found: set[tuple[str, str]] = set()
    for path in sorted((holdouts / "scenarios").glob(f"{PREFIX}*.yaml")):
        if (said := written_by_stage(path)) is None or (said["chunk"], said["run"]) in found:
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict) and data.get("id") in idents:
            found.add((said["chunk"], said["run"]))
    return found


def specs_named(holdouts: Path) -> dict[str, set[str]]:
    """Each spec the stage's scenarios in the folder name, with the chunks that name it."""
    found: dict[str, set[str]] = {}
    try:
        entries = sorted(os.scandir(holdouts / "scenarios"), key=lambda entry: entry.name)
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith(PREFIX) and entry.name.endswith(".yaml") and entry.is_file(follow_symlinks=False):
            said = written_by_stage(Path(entry.path))
            if said is not None:
                found.setdefault(said["spec"], set()).add(said["chunk"])
    return found
