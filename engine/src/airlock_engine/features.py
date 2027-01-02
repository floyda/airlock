"""What `airlock features` prints: every optional setting of each lane in a lane file, whether the lane uses it, the
release it came in and what it does. New settings come switched off, so a lane written before one never gets it: this
is how its owner picks it up, or turns it down on purpose, and `reviewed` in the lane file says which release that was
last done for. It reads the lane file alone, asks no model and starts nothing.

SETTINGS has a line for each optional field of the lane file's own models (lanes.py), named by its model and field; a
test holds the two together, so a new setting with no line here fails the suite."""
from __future__ import annotations

import typing
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from pydantic.fields import FieldInfo

from . import __version__, lanes
from .watch import one_line


@dataclass(frozen=True)
class Setting:
    since: str               # the release it came in; for one not released yet, the release it will be in
    says: str                # what it does, in one line
    unset: str | None = None   # what airlock goes by when it is left out, where the model's own default is None


SETTINGS: dict[str, Setting] = {
    "_File.base_image": Setting("0.3.0", "the image every sandbox starts from", "airlock-base:dev"),
    "_File.notify": Setting("0.4.0", "a program of yours that is told when a run starts, ends or needs you"),
    "_File.graphs": Setting("0.1.0", "the paths of stages that ticket lanes follow"),
    "Notify.events": Setting("0.4.0", "which kinds of event the program is told of; all of them when left out"),
    "Lane.credential": Setting("0.1.0", "how the worker pays for its model; without it the worker reaches none"),
    "Lane.web_search": Setting("0.1.0", "the worker may search the web"),
    "Lane.images": Setting("0.1.0", "the project's own images for the worker, the build and the tests"),
    "Lane.packages": Setting("0.1.0", "hosts the worker and the build may download packages from"),
    "Lane.lock": Setting("0.1.0", "the lock file, so that a pull request can say the dependencies changed"),
    "Lane.review": Setting("0.4.0", "a pull request says when it adds more lines than your reviewers take"),
    "Lane.footprint": Setting("0.4.0", "leaves no sign of airlock in the project's repository"),
    "Lane.protected": Setting("0.4.0", "paths a worker may not change, such as the project's own checks"),
    "Lane.carry": Setting("0.5.0", "each ticket is judged on what earlier tickets delivered, too"),
    "Lane.sabotage": Setting("0.5.0", "saboteurs break a passed attempt, to see whether the hidden tests can fail"),
    "Lane.quality": Setting("0.7.0", "checks of what tests cannot see: guidelines, a file size limit and a reviewer"),
    "Lane.lessons": Setting("0.6.0", "your advice on how to work here, given to every ticket worker"),
    "Lane.cache": Setting("0.5.0", "how long a worker's prompt cache lives: 5m or 1h"),
    "Lane.network": Setting("0.5.0", "how long a run waits for a dropped connection"),
    "Lane.pipeline_log": Setting("0.4.0", "how much of a failed job's log a worker is given", "200 lines"),
    "Repo.allow_workflows": Setting("0.1.0", "a worker may change the project's CI configuration"),
    "Repo.host": Setting("0.2.0", "the GitLab instance the project is on", "gitlab.com"),
    "Repo.pipelines": Setting("0.2.0", "gate: the project's own CI must pass as well", "gate"),
    "Build.max_mb": Setting("0.1.0", "the most a build may write, in megabytes"),
    "Credential.file": Setting("0.1.0", "the secret is read from a file"),
    "Credential.command": Setting("0.3.0", "the secret is what a command prints, such as a password store's"),
    "Budgets.cap": Setting("0.1.0", "who holds the hard cap: airlock's own count, or the meter at the gateway"),
    "Budgets.hard_usd": Setting("0.1.0", "where the meter refuses a ticket's next call", "1.5 x ticket_usd"),
    "Budgets.auto_raise": Setting("0.8.0", "near ticket_usd a ticket may go on to hard_usd, and you are told"),
    "Budgets.pipeline_minutes": Setting("0.4.0", "how long the gate waits for the project's CI", "30"),
    "Budgets.follow_hours": Setting("0.6.0", "the longest `airlock run` waits for one pull request to be merged"),
    "PipelineLog.lines": Setting("0.4.0", "the last lines of each failed job's log"),
    "PipelineLog.job_kb": Setting("0.4.0", "the most of one job's log, in kilobytes"),
    "PipelineLog.total_kb": Setting("0.4.0", "the most of every job's log together, in kilobytes"),
    "Footprint.images": Setting("0.4.0", "host: the image definitions are kept on this machine, not in the repository"),
    "Footprint.base_arg": Setting("0.4.0", "the build argument an image definition begins with", "AIRLOCK_BASE"),
    "Footprint.branch": Setting("0.4.0", "the name of a ticket's branch", "ticket/{run}"),
    "Footprint.body": Setting("0.4.0", "plain: a pull request body with no word of airlock"),
    "Footprint.words": Setting("0.4.0", "words a worker's commit is refused for"),
    "Footprint.criteria": Setting("0.4.0", "a commit that names an acceptance criterion's id is refused"),
    "Sabotage.sample": Setting("0.5.0", "how many criteria the saboteurs try to break"),
    "Sabotage.max_turns": Setting("0.5.0", "the most turns a saboteur takes"),
    "Lessons.usd": Setting("0.6.0", "the most that drafting new lessons may cost after a run"),
    "Quality.guidelines": Setting("0.7.0", "the project's own guidelines for its code, which every worker is told to follow"),
    "Quality.size": Setting("0.7.0", "a worker shortens a file it made too long, before delivery"),
    "Quality.review": Setting("0.7.0", "a model reads each change for what tests cannot see, and sends it back or tells you"),
    "FileSize.skip": Setting("0.7.0", "files the size limit does not count, such as tests"),
    "Reviewer.whole_every": Setting("0.7.0", "after how many delivered tickets the whole project is read; 0 for never"),
    "Reviewer.whole_usd": Setting("0.7.0", "the most that reading the whole project may cost"),
    "Reviewer.send_back": Setting("0.8.0", "the lowest risk of a finding that goes back to the worker; none to only report"),
    "Network.wait_minutes": Setting("0.5.0", "how long to wait for the connection to come back"),
    "Network.reruns": Setting("0.5.0", "how many stages one run may run again after a dropped connection"),
    "Input.images": Setting("0.1.0", "this input's own images"),
    "Input.packages": Setting("0.1.0", "hosts this input's build may download packages from"),
    "Joint.run_on": Setting("0.1.0", "the input whose image the tests run on", "the airlock base image"),
    "Joint.test_minutes": Setting("0.1.0", "the most time the hidden tests may take"),
    "Agree.scenarios": Setting("0.4.0", "agreed answers are written into the hidden tests"),
    "Agree.writer": Setting("0.8.0", "a model in a sandbox writes test cases for the criteria that have too few"),
    "Agree.explain": Setting("0.4.0", "a model explains to you why the readers disagreed"),
    "Agree.recheck": Setting("0.4.0", "after a spec edit, only the cases it could alter are read again"),
    "Agree.relook": Setting("0.5.0", "fresh readers read a few split cases once more before a hand-back"),
    "Agree.image": Setting("0.5.0", "tools of your own in the readers' image"),
    "Agree.judge": Setting("0.5.0", "new scenarios are tried on each ticket lane's base branch at once"),
    "Agree.quote_min": Setting("0.4.0", "the shortest piece of a case that feedback may not quote"),
    "Agree.case_kb": Setting("0.5.0", "the most one case may be, in kilobytes"),
    "Agree.chunk_kb": Setting("0.5.0", "the most a chunk's cases may come to together, in kilobytes"),
    "Writer.each": Setting("0.8.0", "the fewest test cases each criterion is to have"),
    "Recheck.sample": Setting("0.5.0", "the share of the carried cases read again, as a check on the checker"),
    "Recheck.map": Setting("0.8.0", "the marks beside a rule change pick which older tests the checkers look at; off: all"),
    "Mapped.lane": Setting("0.8.0", "the ticket lane whose product is played for the map, when several use these hidden tests"),
    "Mapped.marks": Setting("0.8.0", "where the marks are", "marks.json beside the cases folder"),
    "Mapped.trace": Setting("0.8.0", "your own program that says which functions a test runs, for a language airlock cannot trace"),
    "Relook.max": Setting("0.5.0", "the most split cases that are read once more"),
    "Agreement.cache": Setting("0.5.0", "how long a reader's prompt cache lives: 5m or 1h"),
    "Agreement.network": Setting("0.5.0", "how long a run waits for a dropped connection"),
    "AgreeBudgets.cap": Setting("0.4.0", "who holds the hard cap: airlock's own count, or the meter at the gateway"),
    "AgreeBudgets.hard_usd": Setting("0.4.0", "where the meter refuses a run's next call", "1.5 x ticket_usd"),
    "AgreeBudgets.auto_raise": Setting("0.8.0", "near ticket_usd a run may go on to hard_usd, and you are told"),
}

# Optional, but not a feature to choose: the line that says when the choosing was last done.
NOT_LISTED = frozenset({"_File.reviewed"})


def _gated(lane: dict) -> bool:
    repo = lane.get("repo") or {}
    return repo.get("forge") != "local" and repo.get("pipelines") in (None, "gate")


# A setting only some lanes can use is left out for the others, unless the lane has it. Asked of the mapping the
# setting is in and of the whole lane, both as the file has them.
ONLY: dict[str, Callable[[dict, dict], bool]] = {
    "Repo.host": lambda repo, lane: repo.get("forge") == "gitlab",
    "Repo.pipelines": lambda repo, lane: repo.get("forge") != "local",
    "Repo.allow_workflows": lambda repo, lane: repo.get("forge") != "local",
    "Budgets.hard_usd": lambda budgets, lane: budgets.get("cap") == "meter",
    "AgreeBudgets.hard_usd": lambda budgets, lane: budgets.get("cap") == "meter",
    "Budgets.pipeline_minutes": lambda budgets, lane: _gated(lane),
    "Lane.pipeline_log": lambda _, lane: _gated(lane),
    "Agree.judge": lambda agree, lane: agree.get("scenarios") is not None,
}


@dataclass(frozen=True)
class Use:
    """One optional setting as one lane has it."""
    key: str      # its key in SETTINGS
    name: str     # where it is in the lane, such as budgets.cap
    state: str    # on, off, or default: left out, and airlock does something all the same
    value: str    # what it is set to, or goes by; empty where on or off says it all, or it is a path or a list


def optional(model: type[lanes._Strict]) -> Iterator[tuple[str, FieldInfo]]:
    """The fields of one of the lane file's models that may be left out."""
    for name, field in model.model_fields.items():
        if not field.is_required():
            yield name, field


def models(annotation: object) -> list[type[lanes._Strict]]:
    """The lane file's models inside a field's type, such as Relook in `Relook | None`."""
    if isinstance(annotation, type) and issubclass(annotation, lanes._Strict):
        return [annotation]
    return [each for inner in typing.get_args(annotation) for each in models(inner)]


def _has_path(annotation: object) -> bool:
    return annotation is Path or any(_has_path(inner) for inner in typing.get_args(annotation))


def _said(value: object) -> str:
    """A number or a word as it is; nothing for a yes or no, a list or a mapping."""
    return one_line(value, 40) if isinstance(value, (int, float, str)) and not isinstance(value, bool) else ""


def _use(key: str, name: str, field: FieldInfo, written: object) -> Use:
    if written is not None:
        if written is False or written == 0 or written in ("", [], {}) and not models(field.annotation):
            return Use(key, name, "off", _said(written))
        return Use(key, name, "on", "" if _has_path(field.annotation) else _said(written))
    default = field.get_default(call_default_factory=True)
    if SETTINGS[key].unset is not None:
        return Use(key, name, "default", SETTINGS[key].unset)
    if default is None or default is False or default in ((), {}):
        return Use(key, name, "off", "")
    return Use(key, name, "default", "on" if default is True else _said(default))


def _uses(model: type[lanes._Strict], raw: dict, lane: dict, at: str = "") -> Iterator[Use]:
    """Each optional setting of a mapping in the lane file, then those of each mapping in it that the file has."""
    for name, field in model.model_fields.items():
        key, written = f"{model.__name__}.{name}", raw.get(name)
        if key in NOT_LISTED:
            continue
        if not field.is_required() and (written is not None or key not in ONLY or ONLY[key](raw, lane)):
            yield _use(key, at + name, field, written)
        for inner in models(field.annotation):
            if isinstance(written, dict) and typing.get_origin(field.annotation) is dict:
                for each, value in written.items():
                    yield from _uses(inner, value, lane, f"{at}{name}.{one_line(each, 32)}.")
            elif isinstance(written, dict):
                yield from _uses(inner, written, lane, f"{at}{name}.")


def _sorted(uses: Iterator[Use]) -> list[Use]:
    return sorted(uses, key=lambda use: ("off", "default", "on").index(use.state))


def lane_file(config: lanes.Config) -> list[tuple[str, list[Use]]]:
    """Each part of the lane file, its heading first: what is set for every lane, then each lane in the file's order.
    In each, what is off comes first, then what is left to its default: those are the ones to choose about."""
    top = {name: value for name, value in config.raw.items() if name != "lanes"}
    found = [("the whole file", _sorted(_uses(lanes._File, top, {})))]
    for name, raw in config.raw["lanes"].items():
        kind, model = (("an agreement lane", lanes.Agreement) if name in config.agree else
                       ("a joint lane", lanes.Joint) if name in config.joint else ("a ticket lane", lanes.Lane))
        found.append((f"lane {one_line(name, 64)}: {kind}", _sorted(_uses(model, raw, raw))))
    return found


def release(said: str) -> tuple[int, ...]:
    """A release's three numbers, to compare it by."""
    return tuple(int(each) for each in said.split("."))


def newest() -> str:
    """The latest release this airlock has settings of: its own, or, between releases, the next one."""
    return max([__version__, *(each.since for each in SETTINGS.values())], key=release)


def newer(config: lanes.Config) -> set[str]:
    """The settings `airlock features` would print that came after the release the file was reviewed for."""
    if config.reviewed is None:
        return set()
    last = release(config.reviewed)
    return {use.key for _, uses in lane_file(config) for use in uses if release(SETTINGS[use.key].since) > last}


def _count(number: int) -> str:
    return f"{number} setting{'s' if number != 1 else ''}"


def notes(config: lanes.Config) -> list[str]:
    """For `airlock check`: that the file was reviewed for an older airlock than this. Nothing without `reviewed`.
    Settings not released yet wait for their release: noting them would mean noting every checkout of main, and
    `reviewed` never names a release that can still gain settings."""
    if config.reviewed is None:
        return []
    if release(config.reviewed) > release(__version__):
        return [f"reviewed: {config.reviewed} is later than this airlock, {__version__}; update airlock, or put right "
                "the line"]
    if found := {key for key in newer(config) if release(SETTINGS[key].since) <= release(__version__)}:
        return [f"this airlock has {_count(len(found))} newer than reviewed: {config.reviewed}; run `airlock features "
                f"--lanes {config.path}` to see what they do"]
    return []


def text(config: lanes.Config) -> str:
    """Every optional setting of the file, and what to write once the owner has chosen."""
    parts = lane_file(config)
    fresh = newer(config)
    named = [f"{use.name}: {use.value}" if use.value else use.name for _, uses in parts for use in uses]
    wide = max((len(each) for each in named), default=0)
    lines: list[str] = []
    for heading, uses in parts:
        lines.append(heading)
        for use in uses:
            name = f"{use.name}: {use.value}" if use.value else use.name
            setting = SETTINGS[use.key]
            lines.append(f"  {use.state:<7}  {name:<{wide}}  {setting.since:<6}  "
                         f"{'new: ' if use.key in fresh else ''}{setting.says}")
        lines.append("")
    if release(newest()) > release(__version__):
        lines.append(f"This is airlock {__version__} with changes not released yet. Settings of {newest()} work now, "
                     f"and more may come before it is out: `airlock check` tells you of them all "
                     f"once you have {newest()}.")
    if config.reviewed is not None:
        lines.append(f"Last reviewed for {config.reviewed}: "
                     + (f"{_count(len(fresh))} newer, marked new." if fresh else "nothing here is newer."))
    if config.reviewed is None or release(config.reviewed) < release(__version__):
        lines.append(f"Once you have chosen, write `reviewed: {__version__}` at the top of the lane file: `airlock "
                     "check` then says when airlock has newer settings.")
    return "\n".join(lines) + "\n"
