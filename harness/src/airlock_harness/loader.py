"""Reads a hidden-tests folder and refuses anything malformed."""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from .models import BUILT_IN_STUBS, Expect, Manifest, Scenario

TWIN_REF = re.compile(r"\{twin:([^}]*)\}")


class HoldoutsError(Exception):
    """The hidden-tests folder is malformed. The message lists every problem."""


class RepeatedKey(yaml.YAMLError):
    """A YAML mapping gives the same key twice."""


class _UniqueKeys(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            try:
                if key in seen:
                    raise RepeatedKey(f"key {key!r} is repeated (line {key_node.start_mark.line + 1})")
                seen.add(key)
            except TypeError:
                pass  # an unhashable key: the base class refuses it
        return super().construct_mapping(node, deep)


def yaml_documents(text: str) -> list:
    """Every document in a YAML stream, read safely; a repeated key raises RepeatedKey."""
    return list(yaml.load_all(text, Loader=_UniqueKeys))


@dataclass(frozen=True)
class Holdouts:
    root: Path
    manifest: Manifest
    scenarios: list[Scenario]
    fixtures: dict[str, bytes]  # read once at load: a run compares with these, never with the disk


def _brief(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or 'file'}: {error['msg']}"
        for error in exc.errors()
    )


def _read_yaml(path: Path) -> object:
    try:
        documents = yaml_documents(path.read_text(encoding="utf-8"))
    except RepeatedKey as exc:
        raise HoldoutsError(f"{path.name}: {exc}") from None
    except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError) as exc:
        raise HoldoutsError(f"{path.name}: cannot be read as YAML ({type(exc).__name__})") from None
    if len(documents) > 1:
        raise HoldoutsError(f"{path.name}: holds more than one YAML document")
    return documents[0] if documents else None


def parse_scenario(data: object, source: str) -> Scenario:
    try:
        return Scenario.model_validate(data)
    except ValidationError as exc:
        raise HoldoutsError(f"{source}: {_brief(exc)}") from None


def require(errors: list[str]) -> None:
    if errors:
        raise HoldoutsError("\n".join(errors))


def check_manifest(manifest: Manifest, root: Path) -> list[str]:
    errors: list[str] = []
    if len(set(manifest.criteria)) != len(manifest.criteria):
        errors.append("airlock.yaml: criteria ids repeat")
    for key, listed in (("retired", manifest.retired), ("by_person", manifest.by_person)):
        if len(set(listed)) != len(listed):
            errors.append(f"airlock.yaml: {key} ids repeat")
        for criterion in listed:
            if criterion not in manifest.criteria:
                errors.append(f"airlock.yaml: {key}: {criterion} is not under criteria")
    for criterion in sorted(set(manifest.retired) & set(manifest.by_person)):
        errors.append(f"airlock.yaml: {criterion} is both retired and by_person")
    for kind, paths in (("twin", manifest.twins.values()), ("checker", manifest.checkers.values()),
                        ("generator", manifest.generators)):
        for rel in paths:
            path = root / rel
            if not path.is_file() or not os.access(path, os.X_OK):
                errors.append(f"airlock.yaml: {kind} {rel} is missing or not executable")
    names = [broken.name for broken in manifest.broken_builds]
    if len(set(names)) != len(names):
        errors.append("airlock.yaml: broken build names repeat")
    for broken in manifest.broken_builds:
        if not (root / broken.path).is_dir():
            errors.append(f"airlock.yaml: broken build {broken.name}: folder {broken.path} is missing")
        for criterion in broken.must_fail:
            if criterion not in manifest.criteria:
                errors.append(f"airlock.yaml: broken build {broken.name}: unknown criterion {criterion}")
    stubs = [stub.name for stub in manifest.stubs]
    if len(set(stubs)) != len(stubs):
        errors.append("airlock.yaml: stub names repeat")
    for stub in manifest.stubs:
        if stub.name in BUILT_IN_STUBS:
            errors.append(f"airlock.yaml: stub {stub.name}: the name of a built-in stub")
        if not (root / stub.path).is_dir():
            errors.append(f"airlock.yaml: stub {stub.name}: folder {stub.path} is missing")
    return errors


def untested(manifest: Manifest, scenarios: list[Scenario]) -> list[str]:
    """Each criterion the hidden tests should judge that no scenario names, in the manifest's order."""
    named = {criterion for scenario in scenarios for criterion in scenario.criteria}
    return [each for each in manifest.judged() if each not in named]


def check_may_pass(manifest: Manifest, scenarios: list[Scenario]) -> list[str]:
    """Only a written scenario can be allowed to pass a stub: a generated one's id can change with the seed."""
    errors: list[str] = []
    written = {scenario.id for scenario in scenarios}
    stubs = {*BUILT_IN_STUBS, *(stub.name for stub in manifest.stubs)}
    for entry in manifest.may_pass:
        if entry.scenario not in written:
            errors.append(f"airlock.yaml: may_pass: {entry.scenario} names no written scenario "
                          "(generated scenarios cannot have may_pass)")
        if entry.stub not in stubs:
            errors.append(f"airlock.yaml: may_pass: {entry.scenario} names unknown stub {entry.stub}")
    for scenario in scenarios:
        for stub in scenario.may_pass:
            if stub not in stubs:
                errors.append(f"scenario {scenario.id}: may_pass names unknown stub {stub}")
    return errors


def _expects(expect: Expect) -> bool:
    return bool(expect.exit is not None or expect.stdout or expect.stderr or expect.files or expect.twin_calls)


def check_scenarios(manifest: Manifest, scenarios: list[Scenario], fixtures: dict[str, bytes]) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    for scenario in scenarios:
        where = f"scenario {scenario.id}"
        if scenario.id in seen:
            errors.append(f"{where}: id is used twice")
        seen.add(scenario.id)
        for criterion in scenario.criteria:
            if criterion not in manifest.criteria:
                errors.append(f"{where}: unknown criterion {criterion}")
            elif criterion in manifest.retired:
                errors.append(f"{where}: names {criterion}, which is retired")
            elif criterion in manifest.by_person:
                errors.append(f"{where}: names {criterion}, which a person judges (by_person)")
        twins = set(scenario.twin_env)
        needed: list[str] = []
        checkers: set[str] = set()
        for step in scenario.steps:
            if step.run not in manifest.entry_points:
                errors.append(f"{where}: unknown entry point {step.run}")
            for text in (*step.args, *step.env.values()):
                twins.update(TWIN_REF.findall(text))
            twins.update(step.expect.twin_calls)
            needed.extend(step.files.values())
            matches = (step.expect.stdout, step.expect.stderr, *step.expect.files.values())
            needed.extend(m.value for m in matches if m is not None and m.kind == "file")
            checkers.update(m.value for m in matches if m is not None and m.kind == "check")
        if not any(_expects(step.expect) for step in scenario.steps):
            errors.append(f"{where}: no step expects anything")
        for twin in sorted(twins - set(manifest.twins)):
            errors.append(f"{where}: unknown twin {twin}")
        for checker in sorted(checkers - set(manifest.checkers)):
            errors.append(f"{where}: unknown checker {checker}")
        for fixture in needed:
            if fixture not in fixtures:
                errors.append(f"{where}: fixture {fixture} is missing")
    return errors


def _read_fixtures(root: Path) -> dict[str, bytes]:
    folder = root / "fixtures"
    found: dict[str, bytes] = {}
    for path in sorted(folder.rglob("*")):
        if stat.S_ISREG(path.lstat().st_mode):
            found[path.relative_to(folder).as_posix()] = path.read_bytes()
    return found


def _links(root: Path) -> list[str]:
    found = []
    for folder, dirs, files in os.walk(root):
        for name in (*dirs, *files):
            path = Path(folder) / name
            if path.is_symlink():
                found.append(f"{path.relative_to(root).as_posix()}: is a link; links are refused")
    return sorted(found)


def load(root: Path) -> Holdouts:
    root = Path(root)
    if not (root / "airlock.yaml").is_file():
        raise HoldoutsError(f"{root}: no airlock.yaml")
    try:
        manifest = Manifest.model_validate(_read_yaml(root / "airlock.yaml"))
    except ValidationError as exc:
        raise HoldoutsError(f"airlock.yaml: {_brief(exc)}") from None
    errors = _links(root) + check_manifest(manifest, root)
    errors += [f"scenarios/{path.name}: name scenario files .yaml, not .yml"
               for path in sorted((root / "scenarios").glob("*.yml"))]
    errors += [f"scenarios/{path.name}: scenario files go directly in scenarios/, not in a folder"
               for path in sorted((root / "scenarios").glob("*")) if path.is_dir()]
    scenarios: list[Scenario] = []
    for path in sorted((root / "scenarios").glob("*.yaml")):
        try:
            scenarios.append(parse_scenario(_read_yaml(path), f"scenarios/{path.name}"))
        except HoldoutsError as exc:
            errors.append(str(exc))
    fixtures = _read_fixtures(root)
    errors += check_scenarios(manifest, scenarios, fixtures)
    errors += check_may_pass(manifest, scenarios)
    require(errors)
    return Holdouts(root, manifest, scenarios, fixtures)
