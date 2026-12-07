"""lanes.yaml: each project's settings and the graph it runs."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class LaneError(ValueError):
    """The lane file cannot be used. problems holds one line for each thing wrong."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _inside_repo(value: str) -> str:
    """A path within the repository: relative, and with no .. part."""
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or value.startswith("~"):
        raise ValueError("must be a relative path inside the repository, with no .. part")
    return value


def _file_in_repo(value: str) -> str:
    """A plain path to a file in the repository: _inside_repo, and no empty part, no . part, no trailing slash, so
    that the path reads the same as the name git gives the file."""
    _inside_repo(value)
    if any(part in ("", ".") for part in value.split("/")):
        raise ValueError("must be a plain relative path to a file inside the repository")
    return value


GITHUB_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+")

# A package host: a DNS name of two or more labels, lower case, no port, no path, no wildcard, not an address in any numeric form: the last label does not start with a digit.
HOST = re.compile(r"(?=.{1,253}$)(?!.*\.[0-9][^.]*$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")


class Images(_Strict):
    """The lane's two image definitions, as paths in the repository. The host builds them from the base branch."""
    dev: str = Field(min_length=1)   # for the worker sandbox and the build sandbox
    run: str = Field(min_length=1)   # for the test sandbox

    _checked = field_validator("dev", "run")(lambda value: _file_in_repo(value))


class Repo(_Strict):
    forge: Literal["github", "local"]
    name: str = Field(min_length=1)   # github: owner/name; local: the path of a bare repository
    base: str = Field(min_length=1)
    allow_workflows: bool = False     # let a worker's commit change .github/workflows/ (Actions should then be off)

    @model_validator(mode="after")
    def _name_fits_forge(self) -> Repo:
        if self.forge == "github" and not GITHUB_NAME.fullmatch(self.name):
            raise ValueError("a github repository is named owner/name")
        if self.forge == "local" and self.name.startswith("-"):
            raise ValueError("a local repository path must not start with -")
        return self


class Commit(_Strict):
    name: str = Field(min_length=1)
    email: str = Field(min_length=1)


class Build(_Strict):
    command: str = Field(min_length=1)
    built_dir: str = Field(min_length=1)
    max_mb: int = Field(default=200, ge=1)   # the most a build may write into built_dir, in megabytes

    _checked = field_validator("built_dir")(lambda value: _inside_repo(value))


class Credential(_Strict):
    kind: Literal["subscription", "api_key"]
    file: Path   # holds the secret; never read into a log, a ledger or a prompt


class Budgets(_Strict):
    iterations: int = Field(ge=1)
    ticket_usd: float = Field(gt=0, allow_inf_nan=False)
    stage_minutes: int = Field(ge=1)
    cap: Literal["engine", "meter"] = "engine"   # who holds the hard cap: the engine's own count, or the meter at the gateway
    hard_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)   # the meter's cap for one ticket; see hard()

    @model_validator(mode="after")
    def _hard_is_not_below_the_ticket(self) -> Budgets:
        if self.hard_usd is not None and self.hard_usd < self.ticket_usd:
            raise ValueError("hard_usd is the wall behind ticket_usd and must not be below it")
        return self

    def hard(self) -> float:
        """The meter's cap for one ticket: hard_usd, or one and a half times ticket_usd."""
        return self.hard_usd if self.hard_usd is not None else self.ticket_usd * 1.5


class Lane(_Strict):
    repo: Repo
    commit: Commit
    spec: str = Field(min_length=1)   # a folder in the repo, handed to the worker

    _spec_inside = field_validator("spec")(lambda value: _inside_repo(value))

    holdouts: Path                    # on the host only
    build: Build
    tickets: Path
    credential: Credential | None = None   # none: the worker has no route to a model
    web_search: bool = True   # Claude Code's web search, which runs at the provider; web fetch is off for every worker
    images: Images | None = None      # none: every sandbox starts from the airlock base image
    packages: tuple[str, ...] = ()    # hosts the worker and build sandboxes may download from; the test sandbox never
    lock: str | None = None           # the lock file's path in the repo, so a pull request can say it changed

    @field_validator("lock")
    @classmethod
    def _lock_inside(cls, value: str | None) -> str | None:
        return None if value is None else _file_in_repo(value)

    @field_validator("packages")
    @classmethod
    def _hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for host in value:
            if not HOST.fullmatch(host):
                raise ValueError(f"{host!r} is not a host name: lower case, dots, no scheme, port, path or wildcard")
        if len(set(value)) != len(value):
            raise ValueError("a host is named more than once")
        return value

    budgets: Budgets
    graph: str


class _File(_Strict):
    version: Literal[1]
    lanes: dict[str, Lane]
    graphs: dict[str, list]


@dataclass(frozen=True)
class Config:
    path: Path
    lanes: dict[str, Lane]
    graphs: dict[str, list]
    raw: dict

    @property
    def dir(self) -> Path:
        return self.path.parent

    def graph_hash(self, lane: str) -> str:
        """Identifies the lane's settings and the graph it runs, whatever the file's layout."""
        said = {"lane": self.raw["lanes"][lane], "graph": self.raw["graphs"].get(self.lanes[lane].graph)}
        return "sha256:" + hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()


def load(path: Path) -> Config:
    """Read a lane file. Paths in it are relative to it."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise LaneError([f"{path}: {exc}"]) from None
    try:
        parsed = _File.model_validate(raw)
    except ValidationError as exc:
        raise LaneError([f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]) from None
    base = path.resolve().parent

    unknown: list[str] = []

    def beside(given: Path, setting: str) -> Path:
        try:
            given = given.expanduser()
        except RuntimeError:
            unknown.append(f"{setting}: cannot find the home folder in {given}")
            return given
        return given if given.is_absolute() else base / given

    found: dict[str, Lane] = {}
    for name, lane in parsed.lanes.items():
        changes: dict[str, object] = {"holdouts": beside(lane.holdouts, f"lanes.{name}.holdouts"),
                                   "tickets": beside(lane.tickets, f"lanes.{name}.tickets")}
        if lane.credential is not None:
            changes["credential"] = lane.credential.model_copy(update={"file": beside(lane.credential.file, f"lanes.{name}.credential.file")})
        if lane.repo.forge == "local":
            changes["repo"] = lane.repo.model_copy(update={"name": str(beside(Path(lane.repo.name), f"lanes.{name}.repo.name"))})
        found[name] = lane.model_copy(update=changes)
    if unknown:
        raise LaneError(unknown)
    return Config(path=path.resolve(), lanes=found, graphs=parsed.graphs, raw=raw)


def problems(config: Config) -> list[str]:
    """What is wrong with the lanes' settings beyond their shape: paths and graph names."""
    found: list[str] = []
    for name, lane in config.lanes.items():
        if lane.graph not in config.graphs:
            found.append(f"lane {name}: there is no graph {lane.graph}")
        if not (lane.holdouts / "airlock.yaml").is_file():
            found.append(f"lane {name}: holdouts has no airlock.yaml at {lane.holdouts}")
        if not lane.tickets.is_dir():
            found.append(f"lane {name}: tickets is not a folder: {lane.tickets}")
        if lane.credential is not None and not lane.credential.file.is_file():
            found.append(f"lane {name}: credential file not found: {lane.credential.file}")
    return found
