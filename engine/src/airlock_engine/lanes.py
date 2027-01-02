"""lanes.yaml: each project's settings and the graph it runs."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from airlock_sandbox import paths

from .tickets import NAME
from .view import KINDS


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
    """The lane's two image definitions, as paths in the repository, which the host builds from the base branch;
    or, on a lane whose footprint keeps them on the host, paths on the host, relative to the lane file."""
    dev: str = Field(min_length=1)   # for the worker sandbox and the build sandbox
    run: str = Field(min_length=1)   # for the test sandbox

    _checked = field_validator("dev", "run")(lambda value: _file_in_repo(value))


class HostImages(Images):
    """Image definitions kept on the host (footprint images: host): any path, resolved beside the lane file."""
    _checked = field_validator("dev", "run")(lambda value: value)


# One part of a GitLab project's path: letters, digits, . _ -, not starting with - or ., not ending in .git or .atom
# (in any case). Close to GitLab's own rule, and no looser; GitLab's exact rule was not checked.
GITLAB_PART = re.compile(r"(?![-.])[A-Za-z0-9._-]+(?<![.][Gg][Ii][Tt])(?<![.][Aa][Tt][Oo][Mm])")


class Repo(_Strict):
    forge: Literal["github", "gitlab", "local"]
    name: str = Field(min_length=1)   # github: owner/name; gitlab: group/.../project; local: a bare repo's path
    base: str = Field(min_length=1)
    allow_workflows: bool = False     # let a worker's commit change the CI configuration (CI should then be off)
    host: str | None = None           # gitlab only: the instance; none: gitlab.com
    # gate (the default on github and gitlab): the project's own CI is part of the repair loop; on github it judges the
    # runs the repository's own push workflows started. github: else ignore, for a repository with no CI. gitlab: else
    # on_pass, skip or run, which say when a pipeline runs and never fail a run. local: none.
    pipelines: Literal["on_pass", "skip", "run", "gate", "ignore"] | None = None

    @model_validator(mode="before")
    @classmethod
    def _gate_by_default(cls, data: object) -> object:
        """A GitHub or GitLab repo that leaves pipelines out has its project's own CI decide a pass."""
        if isinstance(data, dict) and data.get("forge") in ("github", "gitlab") and data.get("pipelines") is None:
            return {**data, "pipelines": "gate"}
        return data

    @model_validator(mode="after")
    def _name_fits_forge(self) -> Repo:
        if self.pipelines == "gate" and self.allow_workflows:
            # The gate judges what the project's own CI runs: a worker able to change that could make any run green.
            raise ValueError("allow_workflows cannot go with pipelines: gate, the default: a worker could change what "
                             "the gate runs; with CI off, say so with another pipelines value")
        if self.forge == "github" and not GITHUB_NAME.fullmatch(self.name):
            raise ValueError("a github repository is named owner/name")
        if self.forge == "local" and self.name.startswith("-"):
            raise ValueError("a local repository path must not start with -")
        if self.forge == "gitlab":
            parts = self.name.split("/")
            if len(parts) < 2 or not all(GITLAB_PART.fullmatch(part) for part in parts):
                raise ValueError("a gitlab project is named group/project, or group/subgroup/.../project; each part "
                                 "is letters, digits, . _ -, starts with neither - nor . and ends in neither .git "
                                 "nor .atom")
            if self.host is not None and not HOST.fullmatch(self.host):
                raise ValueError(f"{self.host!r} is not a host name: lower case, dots, no scheme, port, path or user")
            if self.pipelines == "ignore":
                raise ValueError("on a gitlab repo, pipelines takes gate, on_pass, skip or run")
        else:
            if self.host is not None:
                raise ValueError("host is only for a gitlab repo")
            if self.forge == "github" and self.pipelines not in ("gate", "ignore"):
                # GitHub has no push option to skip CI: a push's workflows always run, so the gate reads them or not.
                raise ValueError("on a github repo, pipelines takes gate or ignore")
            if self.forge == "local" and self.pipelines is not None:
                raise ValueError("pipelines is only for a gitlab or github repo")
        return self

    @property
    def gitlab_host(self) -> str:
        """The GitLab instance the repo is on."""
        return self.host or "gitlab.com"

    @property
    def pipeline_rule(self) -> str:
        """When GitLab runs a pipeline for the repo: gate, on_pass, skip or run."""
        return self.pipelines or "gate"


class Commit(_Strict):
    name: str = Field(min_length=1)
    email: str = Field(min_length=1)


class Build(_Strict):
    command: str = Field(min_length=1)
    built_dir: str = Field(min_length=1)
    max_mb: int = Field(default=200, ge=1)   # the most a build may write into built_dir, in megabytes

    _checked = field_validator("built_dir")(lambda value: _inside_repo(value))


class Credential(_Strict):
    """Where the secret comes from: a file that holds it, or a command that prints it. Never both."""
    kind: Literal["subscription", "api_key"]
    file: Path | None = None                 # holds the secret; never read into a log, a ledger or a prompt
    command: tuple[str, ...] | None = None   # run with no shell when a worker starts; what it prints is the secret

    @field_validator("command")
    @classmethod
    def _program(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        if not value or not value[0]:
            raise ValueError("must name a program, then its arguments")
        if "/" in value[0] and not value[0].startswith("/"):
            raise ValueError("the program is a name looked up on PATH, or an absolute path")
        return value

    @model_validator(mode="after")
    def _one_source(self) -> Credential:
        if (self.file is None) == (self.command is None):
            raise ValueError("a credential names a file or a command, and not both")
        return self


class Budgets(_Strict):
    iterations: int = Field(ge=1)
    ticket_usd: float = Field(gt=0, allow_inf_nan=False)
    stage_minutes: int = Field(ge=1)
    cap: Literal["engine", "meter"] = "engine"   # who holds the hard cap: the engine's own count, or the meter at the gateway
    hard_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)   # the meter's cap for one ticket; see hard()
    auto_raise: bool = False   # near ticket_usd the run may go on to hard_usd without being asked for, and its owner is told
    pipeline_minutes: int | None = Field(default=None, ge=1, le=240)   # pipelines: gate only; none: 30
    follow_hours: int = Field(default=24, ge=1, le=168)   # the longest `airlock run` waits for one pull request

    @model_validator(mode="after")
    def _hard_is_not_below_the_ticket(self) -> Budgets:
        if self.hard_usd is not None and self.hard_usd < self.ticket_usd:
            raise ValueError("hard_usd is the wall behind ticket_usd and must not be below it")
        return self

    def hard(self) -> float:
        """The meter's cap for one ticket: hard_usd, or one and a half times ticket_usd."""
        return self.hard_usd if self.hard_usd is not None else self.ticket_usd * 1.5

    def most(self) -> float:
        """What a run may come to with nobody asked: hard_usd with auto_raise, else ticket_usd."""
        return self.hard() if self.auto_raise else self.ticket_usd


class PipelineLog(_Strict):
    """How much of a failed job's log may cross to a worker under pipelines: gate: the tail, cut to these."""
    lines: int = Field(default=200, ge=1, le=2000)    # the last lines of each job's log
    job_kb: int = Field(default=16, ge=1, le=64)      # at most this many kilobytes of each job's log
    total_kb: int = Field(default=64, ge=1, le=256)   # at most this many kilobytes for every job together


def _checked_hosts(value: tuple[str, ...]) -> tuple[str, ...]:
    for host in value:
        if not HOST.fullmatch(host):
            raise ValueError(f"{host!r} is not a host name: lower case, dots, no scheme, port, path or wildcard")
    if len(set(value)) != len(value):
        raise ValueError("a host is named more than once")
    return value


BASE_ARG = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
MAX_WORDS = 50


class Footprint(_Strict):
    """What a lane does to leave no sign of the tool in the product: each part alone, and with none set, nothing."""
    images: Literal["host"] | None = None   # host: the image definitions are files on the host, not in the repository
    base_arg: str | None = None             # the build argument a definition begins with; none: AIRLOCK_BASE
    branch: str | None = None               # the ticket's branch name, from {ticket}, {counter} and {run}
    body: Literal["plain"] | None = None    # plain: a pull request body and title with no tool words
    words: tuple[str, ...] = ()             # plain strings a worker may not commit, in any letter case
    criteria: bool | Literal["all"] = False  # also refuse the hidden tests' criterion ids, as whole words; all: in a
                                             # commit every id, not only the gate's, for a spec that names them all

    @field_validator("base_arg")
    @classmethod
    def _base_arg(cls, value: str | None) -> str | None:
        if value is not None and not BASE_ARG.fullmatch(value):
            raise ValueError("must be A-Z first, then A-Z, 0-9 and _, at most 64 characters")
        return value

    @field_validator("branch")
    @classmethod
    def _branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        named = set(PLACEHOLDER.findall(value))
        if named - {"ticket", "counter", "run"} or "{" in PLACEHOLDER.sub("", value) or "}" in PLACEHOLDER.sub("", value):
            raise ValueError("may name only {ticket}, {counter} and {run}")
        if "run" not in named and not {"ticket", "counter"} <= named:
            raise ValueError("must hold {run}, or both {ticket} and {counter}, so two runs never get the same name")
        return value

    @field_validator("words")
    @classmethod
    def _words(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_WORDS:
            raise ValueError(f"at most {MAX_WORDS} words")
        for word in value:
            if not 2 <= len(word) <= 64:
                raise ValueError("each word is 2 to 64 characters")
            if any(not char.isprintable() for char in word):
                raise ValueError("a word holds no control character")
        if len({word.casefold() for word in value}) != len(value):
            raise ValueError("a word is named more than once")
        return value


def branch_name(template: str | None, ticket: str, counter: int, run_id: str) -> str:
    """The ticket's branch: the lane's template filled in, or ticket/<run id> when the lane has none."""
    if template is None:
        return f"ticket/{run_id}"
    values = {"ticket": ticket, "counter": str(counter), "run": run_id}
    return PLACEHOLDER.sub(lambda found: values[found.group(1)], template)


def branch_problems(template: str | None, base: str, ticket_ids: list[str]) -> list[str]:
    """Why the template could make a branch name git refuses, or the base branch, for any of these tickets. Git is
    asked about the text alone, with no repository."""
    found: list[str] = []
    for ticket in ticket_ids:
        for counter in (1, 10):
            name = branch_name(template, ticket, counter, "20260101-000000-0000")
            try:
                good = subprocess.run(["git", "check-ref-format", "--branch", name], capture_output=True,
                                      stdin=subprocess.DEVNULL, timeout=30).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                good = False
            if not good or name.startswith("-"):
                found.append(f"the branch template makes {name!r} for ticket {ticket}, which git refuses")
            elif name == base:
                found.append(f"the branch template makes the base branch {base!r} for ticket {ticket}")
    return sorted(set(found))


class Review(_Strict):
    """The size of change a lane's reviewers take in one pull request. Only noted in the body: never a gate."""
    max_added_lines: int = Field(ge=1, strict=True)


MAX_PROTECTED = 50   # paths or patterns a lane's `protected` may list


def _patterns(value: tuple[str, ...]) -> tuple[str, ...]:
    """Paths or patterns inside the repository, each plain and relative."""
    if len(value) > MAX_PROTECTED:
        raise ValueError(f"at most {MAX_PROTECTED} paths")
    for each in value:
        parts = each.split("/")
        if (not 0 < len(each) <= 200 or not each.isprintable() or "\\" in each or "`" in each
                or each.startswith("/") or any(part in ("", ".", "..") for part in parts)):
            raise ValueError(f"{each!r} is not a plain relative path or pattern in the repository")
    return value


class Sabotage(_Strict):
    """Before a passed attempt is delivered, `sample` of its own gate criteria are each handed to a saboteur, a
    worker asked to break that one criterion; the hidden tests must then catch it. Reported only, never kept."""
    model: str = Field(min_length=1)
    usd: float = Field(gt=0, allow_inf_nan=False)   # each saboteur's own cap; it also counts towards ticket_usd
    sample: int = Field(default=2, ge=1, le=20)
    max_turns: int = Field(default=40, ge=1, le=500)


class FileSize(_Strict):
    """The longest a source file may grow. A file over `file_lines` that the ticket made longer sends a passed attempt
    round until the file is within it, or the attempts or the money run out; it never fails a ticket."""
    files: tuple[str, ...] = Field(min_length=1)   # patterns of the paths that are counted, such as src/**
    skip: tuple[str, ...] = ()                     # and of those among them that are not, such as tests
    file_lines: int = Field(ge=1, strict=True)

    @field_validator("files", "skip")
    @classmethod
    def _plain(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _patterns(value)


class Reviewer(_Strict):
    """One model reads each passed attempt for what tests cannot see. What it finds at or above the risk `send_back`
    names goes back to the worker; the rest is reported. While one that goes back is open, nothing is delivered."""
    model: str = Field(min_length=1)
    usd: float = Field(gt=0, allow_inf_nan=False)   # its cap; it also counts towards ticket_usd
    whole_every: int = Field(default=5, ge=0, le=1000, strict=True)   # it reads the whole project after so many tickets
    whole_usd: float = Field(default=1.50, gt=0, allow_inf_nan=False)   # that reading's cap, which counts there too
    send_back: Literal["high", "medium", "low", "none"] = "medium"   # the lowest risk that goes back; none: report only


class Quality(_Strict):
    """What hidden tests cannot see: whether the next person can read the code and change it. Each part is optional."""
    guidelines: str | None = None    # a file in the repo: what finished code should look like; a worker may not change it
    size: FileSize | None = None
    review: Reviewer | None = None

    @field_validator("guidelines")
    @classmethod
    def _inside(cls, value: str | None) -> str | None:
        if value is not None and ("`" in value or not value.isprintable() or len(value) > 200):
            raise ValueError(f"{value!r} is not a plain path")
        return None if value is None else _file_in_repo(value)


class Lessons(_Strict):
    """The owner's lessons for every ticket worker of the lane, in a file on the host, and the model that drafts more
    from what keeps happening, for the owner to adopt or not (lessons.py)."""
    file: Path
    model: str = Field(min_length=1)
    usd: float = Field(default=0.30, gt=0, allow_inf_nan=False)   # the drafter's cap; it counts towards ticket_usd


class Network(_Strict):
    """What a run does when its connection drops: how long it waits for the model's host to answer again, and how
    many stages it runs again in one run. Both have defaults; a lane file need not say."""
    wait_minutes: int = Field(default=15, ge=1, le=240, strict=True)
    reruns: int = Field(default=2, ge=0, le=10, strict=True)


class Lane(_Strict):
    repo: Repo
    commit: Commit
    spec: Path                        # a folder on the host, handed to the worker; never the repository's own
    holdouts: Path                    # on the host only
    build: Build
    tickets: Path
    credential: Credential | None = None   # none: the worker has no route to a model
    web_search: bool = True   # Claude Code's web search, which runs at the provider; web fetch is off for every worker
    images: Images | None = None      # none: every sandbox starts from the airlock base image
    packages: tuple[str, ...] = ()    # hosts the worker and build sandboxes may download from; the test sandbox never
    lock: str | None = None           # the lock file's path in the repo, so a pull request can say it changed
    review: Review | None = None      # none: the body gives the change's size and notes no review size
    footprint: Footprint | None = None   # none: the tool's name, terms and files are where they always were
    protected: tuple[str, ...] = ()   # paths in the repo a worker's commit may not change: the project's own checks
    carry: bool = True                # a ticket is judged on the criteria earlier tickets delivered, too
    sabotage: Sabotage | None = None  # set: before delivery, saboteurs try to break criteria the hidden tests must catch
    quality: Quality | None = None    # set: guidelines, a file size limit and a reviewer, for what tests cannot see
    lessons: Lessons | None = None    # set: advice on how to work here, given to every ticket worker
    cache: Literal["5m", "1h"] = "5m"   # how long what a worker writes to the prompt cache lives
    network: Network = Network()      # waiting for a dropped connection, and how many stages are run again

    @field_validator("protected")
    @classmethod
    def _protected(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _patterns(value)

    @field_validator("lock")
    @classmethod
    def _lock_inside(cls, value: str | None) -> str | None:
        return None if value is None else _file_in_repo(value)

    @field_validator("packages")
    @classmethod
    def _hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _checked_hosts(value)

    budgets: Budgets
    graph: str
    pipeline_log: PipelineLog | None = None   # pipelines: gate only; none: PipelineLog's own sizes

    @model_validator(mode="after")
    def _gate_settings(self) -> Lane:
        if self.repo.pipelines != "gate":
            for setting, value in (("pipeline_minutes", self.budgets.pipeline_minutes),
                                   ("pipeline_log", self.pipeline_log)):
                if value is not None:
                    raise ValueError(f"{setting} is only for a lane with pipelines: gate")
        return self

    @property
    def pipeline_minutes(self) -> int:
        """How long a gate lane waits for its pipeline."""
        return self.budgets.pipeline_minutes or 30

    @property
    def pipeline_caps(self) -> PipelineLog:
        """How much of a failed job's log may cross to a worker."""
        return self.pipeline_log or PipelineLog()

    @model_validator(mode="before")
    @classmethod
    def _images_on_the_host(cls, data: object) -> object:
        """On a lane whose footprint keeps the images on the host, the paths are host paths, not repository ones."""
        if not isinstance(data, dict):
            return data
        footprint, images = data.get("footprint"), data.get("images")
        if isinstance(footprint, dict) and footprint.get("images") == "host" and isinstance(images, dict):
            try:
                return {**data, "images": HostImages.model_validate(images)}
            except ValidationError as exc:
                raise ValueError("images: " + "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from None
        return data

    @property
    def guarded(self) -> tuple[str, ...]:
        """The patterns of the paths a worker's commit may not change: `protected`, and the guidelines file."""
        guidelines = self.quality.guidelines if self.quality is not None else None
        return self.protected + ((glob.escape(guidelines),) if guidelines is not None else ())

    @property
    def host_images(self) -> bool:
        """Whether the lane's image definitions are files on the host rather than in the repository."""
        return self.footprint is not None and self.footprint.images == "host"


INPUT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")   # an input's name is also its folder in the test sandbox


class Input(_Strict):
    """One repository a joint lane builds, from its base branch."""
    repo: Repo
    build: Build
    images: Images | None = None
    packages: tuple[str, ...] = ()

    @field_validator("packages")
    @classmethod
    def _hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _checked_hosts(value)


class Joint(_Strict):
    """A lane with no worker and no tickets: it builds each input and runs one set of hidden tests on them all."""
    inputs: dict[str, Input] = Field(min_length=1)
    run_on: str | None = None          # the input whose run image the test sandbox starts from; none: the airlock base
    holdouts: Path
    test_minutes: int = Field(default=30, ge=1)

    @model_validator(mode="after")
    def _fits(self) -> Joint:
        if not all(INPUT_NAME.fullmatch(name) for name in self.inputs):
            raise ValueError("an input's name is lower-case letters, digits, - and _, at most 32 characters")
        if len({each.repo.forge for each in self.inputs.values()}) > 1:
            raise ValueError("every input must be on the same kind of forge")
        if len({each.repo.gitlab_host for each in self.inputs.values() if each.repo.forge == "gitlab"}) > 1:
            raise ValueError("every input must be on the same host")
        if self.run_on is not None:
            if self.run_on not in self.inputs:
                raise ValueError(f"run_on names {self.run_on}, which is not an input")
            if self.inputs[self.run_on].images is None:
                raise ValueError(f"run_on names {self.run_on}, which has no images")
        return self


class Reader(_Strict):
    """One reader of an agreement lane: the model it runs, passed to Claude Code as written."""
    model: str = Field(min_length=1)


class Scenarios(_Strict):
    """Where an agreement lane writes the scenarios of each chunk it agrees, and the owner's template for them."""
    template: Path   # the owner's scenario with holes; on the host only, never handed to a reader
    holdouts: Path   # a hidden-tests folder: the scenarios go to its scenarios/, as answers--<chunk>--<case>.yaml


class Writer(_Strict):
    """The writer of an agreement lane's test cases, which runs before the readers whenever a criterion has fewer
    cases than `each`: the model it runs, passed as written, what one session may spend, and the shape of a case."""
    model: str = Field(min_length=1)
    usd: float = Field(gt=0, allow_inf_nan=False)   # one session's own cap; it also counts towards the run's ticket_usd
    format: Path                                    # the shape of one case, as JSON Schema; handed to the writer
    each: int = Field(default=10, ge=1, le=100)     # the fewest cases a criterion is to have


class Explain(_Strict):
    """The explainer of a handed-back agreement run: the model it runs, passed as written, and what it may spend."""
    model: str = Field(min_length=1)
    usd: float = Field(gt=0, allow_inf_nan=False)   # its own cap; it also counts towards the run's ticket_usd


class Mapped(_Strict):
    """Exceptions for the map of marks, which picks the older tests the checkers look at. Most lanes need none."""
    lane: str | None = None     # the ticket lane whose product is played, when several use these hidden tests
    marks: Path | None = None   # the marks; None: marks.json beside the cases folder
    trace: Path | None = None   # the owner's own tracer, for a language airlock cannot trace; None: airlock's


class Recheck(_Strict):
    """After a spec edit, one checker says which of a chunk's cases the change could alter, and only those are agreed
    again: the model it runs, passed as written, and what it may spend."""
    model: str = Field(min_length=1)
    usd: float = Field(gt=0, allow_inf_nan=False)   # its own cap; it also counts towards the run's ticket_usd
    # The share of the cases it carries that are read again as a check on it, at least 2 when above 0; 0: none.
    sample: float = Field(default=0.10, ge=0, le=1, allow_inf_nan=False)
    map: Literal["off"] | Mapped = Mapped()   # off: the checkers always look at every older test

    @field_validator("map", mode="before")
    @classmethod
    def _plain_words(cls, value: object) -> object:
        """YAML reads a bare off as false, and on as true."""
        return "off" if value is False else {} if value is True or value is None or value == "on" else value


class Relook(_Strict):
    """An agreement lane's second look: when a round splits on no more than `max` cases, two fresh readers read only
    those before the chunk is handed back."""
    max: int = Field(default=10, ge=1, le=1000)


class Agree(_Strict):
    """An agreement lane's folders and readers. Paths are host paths; nothing here is a repository's."""
    spec: Path      # handed to each reader, as a build worker is handed a ticket lane's spec
    cases: Path     # a folder of chunks; each chunk a folder of case inputs; on the host only
    answers: Path   # where agreed answers and reports are written, one folder for each chunk; on the host only
    format: Path    # the shape of one answer, as JSON Schema
    readers: tuple[Reader, ...] = Field(min_length=2)
    scenarios: Scenarios | None = None   # set: a last stage writes each agreed chunk's scenarios
    writer: Writer | None = None         # set: a worker writes cases for the criteria that have too few
    explain: Explain | None = None       # set: a handed-back run ends with the explainer's report
    recheck: Recheck | None = None       # set: a chunk agreed on an older spec agrees again only the touched cases
    relook: Relook | None = None         # set: split cases are read again by fresh readers before a hand-back
    # A definition kept on the host, beside the lane file: a layer on airlock's reader layer that the readers,
    # checkers and explainers start from. None: they start from airlock's reader layer.
    image: Path | None = None
    # With scenarios: after they are written, judge the base branch of each ticket lane using the same hidden tests.
    judge: bool = True
    quote_min: int = Field(default=6, ge=4, le=64)   # the shortest piece of a case input feedback may not quote
    case_kb: int = Field(default=64, ge=1, le=1024)      # the most one case may be
    chunk_kb: int = Field(default=384, ge=1, le=4096)    # the most a chunk's cases may come to together

    @model_validator(mode="after")
    def _a_chunk_holds_its_largest_case(self) -> Agree:
        if self.chunk_kb < self.case_kb:
            raise ValueError("chunk_kb is the most a chunk's cases come to together and must not be below case_kb")
        return self

    @model_validator(mode="after")
    def _a_writer_knows_the_criteria(self) -> Agree:
        if self.writer is not None and self.scenarios is None:
            raise ValueError("writer needs scenarios: the criteria it writes cases for are the ones in the manifest of "
                             "scenarios.holdouts")
        return self


class AgreeBudgets(_Strict):
    """An agreement run's limits: what every reader in every round may spend together, and each reader's time.
    Read by the worker stage's watchdog as a ticket lane's Budgets are."""
    ticket_usd: float = Field(gt=0, allow_inf_nan=False)
    stage_minutes: int = Field(ge=1)
    cap: Literal["engine", "meter"] = "engine"
    hard_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    auto_raise: bool = False   # near ticket_usd the run may go on to hard_usd without being asked for, and its owner is told

    @model_validator(mode="after")
    def _hard_is_not_below_the_ticket(self) -> AgreeBudgets:
        if self.hard_usd is not None and self.hard_usd < self.ticket_usd:
            raise ValueError("hard_usd is the wall behind ticket_usd and must not be below it")
        return self

    def hard(self) -> float:
        """The meter's cap for one run: hard_usd, or one and a half times ticket_usd."""
        return self.hard_usd if self.hard_usd is not None else self.ticket_usd * 1.5

    def most(self) -> float:
        """What a run may come to with nobody asked: hard_usd with auto_raise, else ticket_usd."""
        return self.hard() if self.auto_raise else self.ticket_usd


class Agreement(_Strict):
    """A lane with no repository: readers work out the expected result of each case from the spec alone, and the
    host compares their answers."""
    agree: Agree
    credential: Credential
    budgets: AgreeBudgets
    cache: Literal["5m", "1h"] = "5m"   # how long what a reader writes to the prompt cache lives
    network: Network = Network()        # waiting for a dropped connection, and how many stages are run again

    @property
    def web_search(self) -> bool:
        """Always off for a reader: a search could carry case inputs out."""
        return False

    @property
    def packages(self) -> tuple[str, ...]:
        """A reader's sandbox reaches the model's host alone."""
        return ()


class Notify(_Strict):
    """The lane file's one receiver of run notifications: a program run with no shell, given each event as JSON."""
    command: tuple[str, ...]
    events: tuple[Literal["run_started", "attempt", "run_ended", "run_refused", "agreement_handed_back",
                          "limit_near", "burn_rate", "follow_waiting", "follow_ended"], ...] = KINDS

    @field_validator("command")
    @classmethod
    def _program(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or not value[0]:
            raise ValueError("must name a program, then its arguments")
        return value

    @field_validator("events")
    @classmethod
    def _once_each(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("an event is named more than once")
        return value


RELEASE = re.compile(r"(0|[1-9][0-9]{0,3})(\.(0|[1-9][0-9]{0,3})){2}")   # a release of airlock, such as 0.5.0


class _File(_Strict):
    version: Literal[1]
    reviewed: str | None = None     # the release whose settings the owner last went through (features.py)
    base_image: str | None = None   # the image every sandbox starts from; none: airlock-base:dev
    notify: Notify | None = None    # none: nothing is told of a run
    lanes: dict[str, Lane]
    graphs: dict[str, list] = {}

    @field_validator("reviewed", mode="before")
    @classmethod
    def _release(cls, value: object) -> object:
        # Before the type is checked: `reviewed: 0.5` is a number in YAML, and is told what to write instead.
        if value is not None and not (isinstance(value, str) and RELEASE.fullmatch(value)):
            raise ValueError("must be a release of airlock, with its three numbers, such as 0.5.0")
        return value

    @field_validator("base_image")
    @classmethod
    def _image_name(cls, value: str | None) -> str | None:
        if value is not None and (why := paths.image_name_problem(value)):
            raise ValueError(why)
        return value


@dataclass(frozen=True)
class Config:
    path: Path
    lanes: dict[str, Lane]
    graphs: dict[str, list]
    joint: dict[str, Joint]
    raw: dict
    base_image: str | None = None   # as the file says it; nothing is set here
    notify: Notify | None = None    # the receiver of run notifications, if the file names one
    agree: dict[str, Agreement] = field(default_factory=dict)   # the agreement lanes, by name
    reviewed: str | None = None     # the release whose settings the owner last went through; None: not said

    @property
    def dir(self) -> Path:
        return self.path.parent

    @property
    def base(self) -> str:
        """The base image this file's lanes go by, handed to whatever starts, checks or builds on it: the file's
        base_image, else airlock-base:dev. AIRLOCK_IMAGE is never read once there is a lane file."""
        return self.base_image or paths.DEFAULT_IMAGE

    def graph_hash(self, lane: str) -> str:
        """Identifies the lane's settings and the graph it runs, whatever the file's layout."""
        said = {"lane": self.raw["lanes"][lane], "graph": (self.raw.get("graphs") or {}).get(self.lanes[lane].graph)}
        return "sha256:" + hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()

    def joint_hash(self, lane: str) -> str:
        """Identifies a joint lane's settings, whatever the file's layout."""
        return "sha256:" + hashlib.sha256(json.dumps({"joint": self.raw["lanes"][lane]}, sort_keys=True,
                                                     default=str).encode()).hexdigest()


    def agree_hash(self, lane: str) -> str:
        """Identifies an agreement lane's settings, whatever the file's layout."""
        return "sha256:" + hashlib.sha256(json.dumps({"agree": self.raw["lanes"][lane]}, sort_keys=True,
                                                     default=str).encode()).hexdigest()


def load(path: Path) -> Config:
    """Read a lane file. Paths in it are relative to it."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise LaneError([f"{path}: {exc}"]) from None
    # A lane with `agree` is an agreement lane, and one with `inputs` a joint lane. Each is taken out before the
    # rest is parsed, so that a ticket lane's faults are named exactly as they always were.
    listed = raw.get("lanes") if isinstance(raw, dict) else None
    listed = listed if isinstance(listed, dict) else {}
    agree_raw = {name: each for name, each in listed.items() if isinstance(each, dict) and "agree" in each}
    joint_raw = {name: each for name, each in listed.items()
                 if isinstance(each, dict) and "inputs" in each and name not in agree_raw}
    apart = {**agree_raw, **joint_raw}
    plain = {**raw, "lanes": {name: each for name, each in listed.items() if name not in apart}} if apart else raw
    faults: list[str] = []
    parsed = None
    try:
        parsed = _File.model_validate(plain)
    except ValidationError as exc:
        faults += [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
    joined: dict[str, Joint] = _apart(joint_raw, Joint, "a joint lane", "a lane with inputs is a joint lane", faults)
    agreed: dict[str, Agreement] = _apart(agree_raw, Agreement, "an agreement lane",
                                          "a lane with agree is an agreement lane", faults)
    if faults or parsed is None:
        raise LaneError(faults) from None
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
                                   "tickets": beside(lane.tickets, f"lanes.{name}.tickets"),
                                   "spec": beside(lane.spec, f"lanes.{name}.spec")}
        if lane.lessons is not None:
            changes["lessons"] = lane.lessons.model_copy(update={
                "file": beside(lane.lessons.file, f"lanes.{name}.lessons.file")})
        if lane.credential is not None and lane.credential.file is not None:
            changes["credential"] = lane.credential.model_copy(update={"file": beside(lane.credential.file, f"lanes.{name}.credential.file")})
        if lane.repo.forge == "local":
            changes["repo"] = lane.repo.model_copy(update={"name": str(beside(Path(lane.repo.name), f"lanes.{name}.repo.name"))})
        if lane.host_images and lane.images is not None:
            changes["images"] = lane.images.model_copy(update={
                role: str(beside(Path(getattr(lane.images, role)), f"lanes.{name}.images.{role}")) for role in ("dev", "run")})
        found[name] = lane.model_copy(update=changes)
    joint: dict[str, Joint] = {}
    for name, lane in joined.items():
        inputs = {}
        for key, each in lane.inputs.items():
            repo = each.repo
            if repo.forge == "local":
                repo = repo.model_copy(update={"name": str(beside(Path(repo.name), f"lanes.{name}.inputs.{key}.repo.name"))})
            inputs[key] = each.model_copy(update={"repo": repo})
        joint[name] = lane.model_copy(update={"inputs": inputs, "holdouts": beside(lane.holdouts, f"lanes.{name}.holdouts")})
    agree: dict[str, Agreement] = {}
    for name, lane in agreed.items():
        where = f"lanes.{name}.agree"
        paths_: dict[str, object] = {key: beside(getattr(lane.agree, key), f"{where}.{key}")
                                     for key in ("spec", "cases", "answers", "format")}
        if lane.agree.scenarios is not None:
            paths_["scenarios"] = lane.agree.scenarios.model_copy(update={
                key: beside(getattr(lane.agree.scenarios, key), f"{where}.scenarios.{key}")
                for key in ("template", "holdouts")})
        if lane.agree.writer is not None:
            paths_["writer"] = lane.agree.writer.model_copy(update={
                "format": beside(lane.agree.writer.format, f"{where}.writer.format")})
        if lane.agree.recheck is not None and isinstance(mapped := lane.agree.recheck.map, Mapped):
            paths_["recheck"] = lane.agree.recheck.model_copy(update={"map": mapped.model_copy(update={
                key: beside(getattr(mapped, key), f"{where}.recheck.map.{key}")
                for key in ("marks", "trace") if getattr(mapped, key) is not None})})
        if lane.agree.image is not None:
            paths_["image"] = beside(lane.agree.image, f"{where}.image")
        credential = lane.credential
        if credential.file is not None:
            credential = credential.model_copy(update={"file": beside(credential.file, f"lanes.{name}.credential.file")})
        agree[name] = lane.model_copy(update={"agree": lane.agree.model_copy(update=paths_), "credential": credential})
    if unknown:
        raise LaneError(unknown)
    return Config(path=path.resolve(), lanes=found, graphs=parsed.graphs, joint=joint, raw=raw,
                  base_image=parsed.base_image, notify=parsed.notify, agree=agree,
                  reviewed=parsed.reviewed)


def _apart(listed: dict, model: type[_Strict], kind: str, says: str, faults: list[str]) -> dict:
    """Parse the lanes of one kind other than a ticket lane, adding a line to faults for each thing wrong."""
    found: dict = {}
    for name, each in listed.items():
        if not (isinstance(name, str) and NAME.fullmatch(name)):
            # The name becomes the run's id and its folder, as a ticket's does.
            faults.append(f"lanes.{name}: {kind}'s name is 1 to 64 characters from A-Z a-z 0-9 . _ -")
            continue
        if stray := [key for key in each if key not in model.model_fields]:
            # Most likely a ticket lane given the other kind's key, or the other way round: say which kind this is.
            fields = list(model.model_fields)
            faults.append(f"lanes.{name}: {says} and takes only {', '.join(fields[:-1])} and {fields[-1]}; "
                          f"it has: {', '.join(map(str, stray))}")
            continue
        try:
            found[name] = model.model_validate(each)
        except ValidationError as exc:
            faults += [".".join(["lanes", str(name), *map(str, e["loc"])]) + f": {e['msg'].removeprefix('Value error, ')}"
                       for e in exc.errors()]
    return found


def inside(child: Path, parent: Path) -> bool:
    """Whether child is parent or anywhere under it, as the file system sees it: links and `..` followed, and on a
    file system that ignores letter case, `OPS` taken for `ops`. Comparing the text of resolved paths misses that.
    A path that does not exist is nothing; never raises."""
    try:
        resolved = child.resolve()   # its own parents are then its real ones, with no `..` among them
    except (OSError, RuntimeError):
        return False
    for each in (resolved, *resolved.parents):
        try:
            if os.path.samefile(each, parent):
                return True
        except OSError:
            continue
    return False


def hidden_tests(config: Config) -> list[Path]:
    """Every hidden-tests folder the lane file names: a ticket or joint lane's, and where an agreement lane writes
    its scenarios."""
    return [*(each.holdouts for each in (*config.lanes.values(), *config.joint.values())),
            *(each.agree.scenarios.holdouts for each in config.agree.values() if each.agree.scenarios is not None)]


def credential_files(config: Config) -> list[Path]:
    """The credential files the lanes name. A credential that comes from a command has none."""
    return [each.credential.file for each in (*config.lanes.values(), *config.agree.values())
            if each.credential is not None and each.credential.file is not None]


def _credential_problems(name: str, credential: Credential | None) -> list[str]:
    """A credential file that is not there, or a credential command whose program is not found. The command is
    never run here: it may ask for a passphrase or unlock a store, and `check` starts nothing."""
    if credential is None:
        return []
    if credential.file is not None:
        return [] if credential.file.is_file() else [f"lane {name}: credential file not found: {credential.file}"]
    assert credential.command is not None
    program = credential.command[0]
    return [] if shutil.which(program) else [f"lane {name}: credential command's program not found: {program}"]


def _spec_problems(config: Config, name: str, spec: Path) -> list[str]:
    """The whole spec folder goes into a worker's or a reader's sandbox, so it may hold nothing a worker may not see:
    not the lane file's folder (the run records are there), nor any lane's hidden tests, credential or tickets, nor
    an agreement lane's cases or answers. Each question is asked of the file system (`inside`), so no link, `..` or
    letter case can hide one in another."""
    holdouts = hidden_tests(config)
    found: list[str] = []
    if inside(config.dir, spec):
        found.append(f"lane {name}: spec holds the lane file's folder; the run records and the lane file would be "
                     "handed to a worker")
    if any(inside(each, spec) or inside(spec, each) for each in holdouts):
        found.append(f"lane {name}: spec is inside, or holds, hidden tests; a worker would be handed them")
    if any(inside(each, spec) for each in credential_files(config)):
        found.append(f"lane {name}: spec holds a credential file")
    if any(inside(each.tickets, spec) for each in config.lanes.values()):
        found.append(f"lane {name}: spec holds a tickets folder")
    held = [folder for each in config.agree.values() for folder in (each.agree.cases, each.agree.answers)]
    if any(inside(each, spec) or inside(spec, each) for each in held):
        found.append(f"lane {name}: spec is inside, or holds, an agreement lane's cases or answers; a worker or a "
                     "reader would be handed them")
    if any(inside(each.agree.scenarios.template, spec) for each in config.agree.values()
           if each.agree.scenarios is not None):
        found.append(f"lane {name}: spec holds an agreement lane's scenarios template; a worker or a reader would be "
                     "handed it")
    return found


def _lessons_problems(config: Config, name: str, lane: Lane) -> list[str]:
    """A lessons file somewhere its text would reach a reader, change the spec's hash, or be hidden-test material, a
    record or a secret. The lessons are handed to workers and to nobody else."""
    if lane.lessons is None:
        return []
    places = [([each.spec for each in config.lanes.values()] + [each.agree.spec for each in config.agree.values()],
               "inside a spec folder; lessons are not part of the specification"),
              (hidden_tests(config), "inside hidden tests; a worker would be handed it"),
              ([folder for each in config.agree.values() for folder in (each.agree.cases, each.agree.answers)],
               "inside an agreement lane's cases or answers; a worker would be handed it"),
              ([config.dir / ".airlock"], "inside .airlock, where the run records are"),
              (credential_files(config), "a credential file")]
    return [f"lane {name}: lessons.file is {says}" for folders, says in places
            if any(inside(lane.lessons.file, folder) for folder in folders)]


def _host_image_problems(name: str, lane: Lane) -> list[str]:
    """Definitions kept on the host must not sit where a worker is handed files, nor beside the hidden tests or
    the tickets."""
    if not lane.host_images or lane.images is None:
        return []
    found: list[str] = []
    for role in ("dev", "run"):
        path = Path(getattr(lane.images, role))
        for folder, where in (("spec", lane.spec), ("holdouts", lane.holdouts), ("tickets", lane.tickets)):
            if inside(path.parent, where):
                found.append(f"lane {name}: images.{role} is inside the lane's {folder} folder")
    return found


def receiver(config: Config) -> Path | None:
    """The receiver's program, where the file system has it: a path with a / is taken from the lane file's folder
    (or as given, when absolute), a bare name is looked up on PATH. None when there is no such file."""
    if config.notify is None:
        return None
    program = config.notify.command[0]
    if "/" in program:
        given = Path(program).expanduser() if program.startswith("~") else Path(program)
        path = given if given.is_absolute() else config.dir / given
    else:
        found = shutil.which(program)
        if found is None:
            return None
        path = Path(found)
    try:
        return path.resolve() if path.is_file() else None
    except (OSError, RuntimeError):
        return None


def notify_problems(config: Config, *, missing: bool = True) -> list[str]:
    """A receiver whose program is not there (when `missing`), or is somewhere a worker's work, the hidden tests, the
    tickets or a credential could have put it: the host never runs what a worker wrote. Asked of the file system
    (`inside`), so no link or `..` hides one. The program is never run here. A run does not ask about a missing
    program: a receiver that is missing never changes a run, and each send records that it could not start."""
    if config.notify is None:
        return []
    program = config.notify.command[0]
    path = receiver(config)
    if path is None:
        return [f"notify: the receiver's program is not found: {program}"] if missing else []
    places = [([config.dir / ".airlock"], "inside .airlock, where the run records and the worker's branch are"),
              ([each.spec for each in config.lanes.values()], "inside a lane's spec folder"),
              (hidden_tests(config), "inside hidden tests"),
              ([each.tickets for each in config.lanes.values()], "inside a tickets folder"),
              ([each.parent for each in credential_files(config)], "inside a credential file's folder")]
    for folders, says in places:
        if any(inside(path, folder) for folder in folders):
            return [f"notify: the receiver {program} is {says}; a worker could have written it"]
    return []


def problems(config: Config, *, starting: bool = False) -> list[str]:
    """What is wrong with the lanes' settings beyond their shape: paths and graph names. `starting`: asked by a run
    about to start, which goes on without a receiver that is missing."""
    found: list[str] = notify_problems(config, missing=not starting)
    for name, lane in config.lanes.items():
        if lane.graph not in config.graphs:
            found.append(f"lane {name}: there is no graph {lane.graph}")
        if not (lane.holdouts / "airlock.yaml").is_file():
            found.append(f"lane {name}: holdouts has no airlock.yaml at {lane.holdouts}")
        if not lane.tickets.is_dir():
            found.append(f"lane {name}: tickets is not a folder: {lane.tickets}")
        if not lane.spec.is_dir():
            found.append(f"lane {name}: spec is not a folder: {lane.spec}")
        else:
            found += _spec_problems(config, name, lane.spec)
        found += _credential_problems(name, lane.credential)
        found += _host_image_problems(name, lane)
        found += _lessons_problems(config, name, lane)
    for name, lane in config.joint.items():
        if not (lane.holdouts / "airlock.yaml").is_file():
            found.append(f"lane {name}: holdouts has no airlock.yaml at {lane.holdouts}")
    for name, lane in config.agree.items():
        given = lane.agree
        if not given.spec.is_dir():
            found.append(f"lane {name}: spec is not a folder: {given.spec}")
        else:
            found += _spec_problems(config, name, given.spec)
        for key in ("cases", "answers"):
            if not getattr(given, key).is_dir():
                found.append(f"lane {name}: {key} is not a folder: {getattr(given, key)}")
        if not given.format.is_file():
            found.append(f"lane {name}: format is not a file: {given.format}")
        if given.writer is not None and not given.writer.format.is_file():
            found.append(f"lane {name}: writer.format is not a file: {given.writer.format}")
        if given.image is not None:
            if not given.image.is_file():
                found.append(f"lane {name}: agree.image is not a file: {given.image}")
            for key in ("spec", "cases", "answers"):
                if inside(given.image.parent, getattr(given, key)):
                    found.append(f"lane {name}: agree.image is inside the lane's {key} folder")
            if any(inside(given.image.parent, each) for each in hidden_tests(config)):
                found.append(f"lane {name}: agree.image is inside hidden tests")
        if given.recheck is not None and isinstance(mapped := given.recheck.map, Mapped):
            if mapped.lane is not None and mapped.lane not in config.lanes:
                found.append(f"lane {name}: recheck.map.lane names {mapped.lane}, and there is no ticket lane of that name")
            if mapped.trace is not None and not mapped.trace.is_file():
                found.append(f"lane {name}: recheck.map.trace is not a file: {mapped.trace}")
            for key in ("marks", "trace"):
                if (own := getattr(mapped, key)) is not None and inside(own.parent, given.spec):
                    found.append(f"lane {name}: recheck.map.{key} is inside the specification, which every reader and "
                                 "worker is handed")
        if given.scenarios is not None:
            if not given.scenarios.template.is_file():
                found.append(f"lane {name}: scenarios.template is not a file: {given.scenarios.template}")
            if not (given.scenarios.holdouts / "airlock.yaml").is_file():
                found.append(f"lane {name}: scenarios.holdouts has no airlock.yaml at {given.scenarios.holdouts}")
        found += _credential_problems(name, lane.credential)
    return found
