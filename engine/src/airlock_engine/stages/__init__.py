"""The stages, by name. A stage is given the run so far and returns one signal and an output."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..context import Context
from ..graph import StageNode
from . import (assemble, collect, deliver, draft_lessons, filter, gather, hand_back, implement, intake, judgement, pipeline, prepare,
               restore, review, sabotage, size, take, try_build, validate, verdict)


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
    "pipeline": Stage(pipeline.run),
    "size": Stage(size.run),
    "restore": Stage(restore.run),
    "deliver": Stage(deliver.run),
    "hand_back": Stage(hand_back.run),
    "gather": Stage(gather.run),
    "assemble": Stage(assemble.run),
    "verdict": Stage(verdict.run),
    "take": Stage(take.run),
    "try_build": Stage(try_build.run),
    "judgement": Stage(judgement.run),
    "sabotage": Stage(sabotage.run),
    "review": Stage(review.run),
    "review_whole": Stage(review.run_whole),
    "draft_lessons": Stage(draft_lessons.run),
}
