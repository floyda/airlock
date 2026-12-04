"""Runs a project's generators: commands that print scenarios."""
from __future__ import annotations

import subprocess
from collections.abc import Collection
from pathlib import Path

import yaml

from .loader import HoldoutsError, RepeatedKey, parse_scenario, yaml_documents
from .models import Manifest, Scenario


def generate(manifest: Manifest, root: Path, seed: int, taken: Collection[str] = ()) -> list[Scenario]:
    """Runs each generator with the seed. `taken` holds the ids already in use by hand-written scenarios."""
    scenarios: list[Scenario] = []
    seen = set(taken)
    for rel in manifest.generators:
        name = f"generator {rel}"
        try:
            proc = subprocess.run([str(Path(root).resolve() / rel), str(seed)], cwd=root, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HoldoutsError(f"{name}: {type(exc).__name__}") from None
        if proc.returncode != 0:
            raise HoldoutsError(f"{name}: exit status {proc.returncode}")
        try:
            documents = [doc for doc in yaml_documents(proc.stdout.decode("utf-8")) if doc is not None]
        except RepeatedKey as exc:
            raise HoldoutsError(f"{name}: {exc}") from None
        except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
            raise HoldoutsError(f"{name}: output is not YAML") from None
        for number, document in enumerate(documents, start=1):
            source = f"{name}, document {number}"
            scenario = parse_scenario(document, source)
            if scenario.id in seen:
                raise HoldoutsError(f"{source}: scenario {scenario.id}: id is used twice")
            seen.add(scenario.id)
            scenarios.append(scenario)
    return scenarios
