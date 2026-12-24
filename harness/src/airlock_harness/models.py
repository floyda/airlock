"""The file formats: manifest, scenario, scorecard. See docs/interfaces.md."""
from __future__ import annotations

import math
import re
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def safe_rel(value: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ValueError(f"must be a relative path that stays inside its folder: {value!r}")
    return value


def is_json(value: Any) -> bool:
    """True when value holds only what JSON can say: text keys, finite numbers, no dates, sets or bytes."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                return False
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                return False
        elif item is not None and not isinstance(item, (str, int)):
            return False
    return True


IDENT = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
Ident = Annotated[str, Field(pattern=IDENT)]
RelPath = Annotated[str, AfterValidator(safe_rel)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BrokenBuild(Strict):
    name: Ident
    path: RelPath
    must_fail: list[Ident] = Field(min_length=1)


# The built-in stubs of `airlock-harness stubs`, in the order they run and are reported. Their scripts are in stubs.py.
BUILT_IN_STUBS = ("exit-0", "exit-1", "exit-2-stderr", "echo", "empty-json")


class Stub(Strict):
    name: Ident
    path: RelPath


class MayPass(Strict):
    scenario: Ident
    stub: Ident


class Manifest(Strict):
    project: Ident
    criteria: list[Ident] = Field(min_length=1)
    retired: list[Ident] = []      # still known, so old tickets read; never judged and never given hidden tests
    by_person: list[Ident] = []    # judged by a person, not by the hidden tests; never given hidden tests
    entry_points: dict[Ident, RelPath] = Field(min_length=1)
    twins: dict[Ident, RelPath] = {}
    checkers: dict[Ident, RelPath] = {}
    generators: list[RelPath] = []
    broken_builds: list[BrokenBuild] = []
    stubs: list[Stub] = []
    may_pass: list[MayPass] = []
    at_once: int | None = Field(default=None, ge=1)   # the most scenarios run side by side; 1: one by one

    def judged(self) -> list[str]:
        """The criteria the hidden tests judge: every one but the retired and those a person judges."""
        set_aside = {*self.retired, *self.by_person}
        return [each for each in self.criteria if each not in set_aside]


KINDS = ("exact", "json", "json_has", "file", "not_empty", "check")


class Match(Strict):
    kind: Literal["exact", "json", "json_has", "file", "not_empty", "check"]
    value: Any

    @model_validator(mode="before")
    @classmethod
    def _one_form(cls, data: Any) -> Any:
        if isinstance(data, dict) and set(data) != {"kind", "value"}:
            if len(data) != 1 or next(iter(data)) not in KINDS:
                raise ValueError(f"a match has exactly one of: {', '.join(KINDS)}")
            kind, value = next(iter(data.items()))
            return {"kind": kind, "value": value}
        return data

    @model_validator(mode="after")
    def _check_value(self) -> Match:
        if self.kind in ("exact", "file") and not isinstance(self.value, str):
            raise ValueError(f"{self.kind} takes text")
        if self.kind == "file":
            safe_rel(self.value)
        if self.kind == "check" and not (isinstance(self.value, str) and re.fullmatch(IDENT, self.value)):
            raise ValueError("check takes the name of a checker listed in airlock.yaml")
        if self.kind == "not_empty" and self.value is not True:
            raise ValueError("not_empty takes only true")
        if self.kind == "json" and not is_json(self.value):
            raise ValueError("json takes only JSON values: no dates, sets, bytes, NaN, infinities "
                             "or keys that are not text")
        if self.kind == "json_has" and not (isinstance(self.value, dict) and self.value and is_json(self.value)):
            raise ValueError("json_has takes a JSON object naming at least one member")
        return self


class TwinCall(Strict):
    args: list[str] | None = None
    stdin: str | None = None


class Expect(Strict):
    exit: int | None = None
    stdout: Match | None = None
    stderr: Match | None = None
    files: dict[RelPath, Match] = {}
    twin_calls: dict[Ident, list[TwinCall]] = {}


class Step(Strict):
    run: Ident
    args: list[str] = []
    stdin: str = ""
    env: dict[str, str] = {}
    files: dict[RelPath, RelPath] = {}
    timeout: float = Field(default=10, gt=0, le=600, strict=False)
    save_stdout: RelPath | None = None
    expect: Expect = Expect()


class Scenario(Strict):
    id: Ident
    criteria: list[Ident] = Field(min_length=1)
    twin_env: dict[Ident, dict[str, str]] = {}
    # The stubs this scenario may pass, said by the scenario itself: what an agreement lane's template rule gives the
    # scenarios it writes, whose ids the owner cannot list in airlock.yaml beforehand.
    may_pass: list[Ident] = []
    steps: list[Step] = Field(min_length=1)


class ScenarioResult(Strict):
    id: str
    criteria: list[str]
    result: Literal["pass", "fail", "error"]
    step: int | None = None
    reason: str | None = None
    refused_calls: int = 0
    # Why it did not pass beside others, when it was then run again alone: `result` is the run alone's.
    beside: str | None = None
    duration_s: float = Field(strict=False)


class Scorecard(Strict):
    schema_version: Literal[1] = 1
    harness_version: str
    project: str
    holdouts_hash: str
    build_label: str
    seed: int
    sealed: bool    # whether the program under test ran sealed: an unsealed local run is told apart by this
    at_once: int = 1    # how many scenarios ran side by side
    started_at: str
    duration_s: float = Field(strict=False)
    scenarios: list[ScenarioResult]
    criteria: dict[str, Literal["met", "not_met", "not_tested", "error"]]
