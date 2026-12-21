"""Runs a project's generators: commands that print scenarios."""
from __future__ import annotations

import resource
import subprocess
import tempfile
from pathlib import Path

import yaml

from . import procs
from .loader import Holdouts, HoldoutsError, RepeatedKey, check_scenarios, parse_scenario, yaml_documents
from .models import Scenario

OUTPUT_LIMIT = 16 * 1024 * 1024
TIMEOUT = 60


def _limit_output() -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * OUTPUT_LIMIT, 2 * OUTPUT_LIMIT))


def _output(root: Path, rel: str, seed: int) -> bytes:
    name = f"generator {rel}"
    # Output goes to a file, not a pipe, so a child left holding it cannot keep us waiting.
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(
                [str(Path(root).resolve() / rel), str(seed)], cwd=root,
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                start_new_session=True, preexec_fn=_limit_output,
            )
        except OSError as exc:
            raise HoldoutsError(f"{name}: {type(exc).__name__}") from None
        try:
            code = proc.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            procs.kill_tree(proc)
        out.seek(0)
        data = out.read(OUTPUT_LIMIT + 1)
    if len(data) > OUTPUT_LIMIT:
        raise HoldoutsError(f"{name}: output too large")
    if code is None:
        raise HoldoutsError(f"{name}: timed out")
    if code != 0:
        raise HoldoutsError(f"{name}: exit status {code}")
    return data


def generate(holdouts: Holdouts, seed: int, twice: bool = False) -> list[Scenario]:
    """Runs each generator with the seed and checks what it prints. With twice, each runs a
    second time and must print the same bytes."""
    scenarios: list[Scenario] = []
    seen = {s.id for s in holdouts.scenarios}
    for rel in holdouts.manifest.generators:
        name = f"generator {rel}"
        output = _output(holdouts.root, rel, seed)
        if twice and _output(holdouts.root, rel, seed) != output:
            raise HoldoutsError(f"{name}: the same seed gave different output")
        try:
            documents = [doc for doc in yaml_documents(output.decode("utf-8")) if doc is not None]
        except RepeatedKey as exc:
            raise HoldoutsError(f"{name}: {exc}") from None
        except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
            raise HoldoutsError(f"{name}: output is not YAML") from None
        found = [parse_scenario(document, f"{name}, document {number}")
                 for number, document in enumerate(documents, start=1)]
        errors = check_scenarios(holdouts.manifest, found, holdouts.fixtures)
        errors += [f"scenario {s.id}: id is used twice" for s in found if s.id in seen]
        # A generated scenario is new with each seed: no stub is ever allowed for it, by airlock.yaml or by itself.
        errors += [f"scenario {s.id}: a generated scenario cannot have may_pass" for s in found if s.may_pass]
        if errors:
            raise HoldoutsError("\n".join(f"{name}: {error}" for error in errors))
        seen.update(s.id for s in found)
        scenarios.extend(found)
    return scenarios
