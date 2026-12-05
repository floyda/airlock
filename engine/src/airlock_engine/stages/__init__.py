"""The stages, by name. A stage is given the run so far and returns one signal and an output."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..context import Context
from ..graph import StageNode
from . import collect, deliver, filter, implement, intake, prepare, validate


@dataclass(frozen=True)
class Stage:
    run: Callable[[Context, StageNode], tuple[str, dict]]
    # Called just before the stage starts; what it returns is recorded in the stage_started event.
    given: Callable[[Context, StageNode], dict] | None = None


STAGES: dict[str, Stage] = {
    "intake": Stage(intake.run),
    "prepare": Stage(prepare.run),
    "implement": Stage(implement.run, implement.given),
    "collect": Stage(collect.run),
    "validate": Stage(validate.run),
    "filter": Stage(filter.run),
    "deliver": Stage(deliver.run),
}
