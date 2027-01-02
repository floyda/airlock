"""Everything `airlock check` looks at. Nothing is started."""
from __future__ import annotations

import json
import re
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path

from airlock_sandbox import gitcheck, image, paths

from . import (agreement_files, carry, clarify, features, filesize, forge, gitio, graph, lane_images, lanes, lessons, prices,
               scenarios, tickets, words)
from .stages import implement
from .ledger import Ledger, broken
from .meter import client as meter_client
from .specs import JOINT_STAGES, JUDGE_STAGES, PLACED_STAGES, SPECS, placed, setting_problems

BUDGETS = {"iterations"}   # the budgets a loop's max may name

# What a GitLab lane's pipeline rule lets run, said by `check`. Measured on gitlab.com: a push with ci.skip leaves
# only a skipped record, but opening a merge request starts the project's merge-request pipelines whatever airlock
# sends; on a pass, airlock makes sure one has run (forge.GitLab.pipeline_for).
PIPELINE_NOTES = {
    "on_pass": ("pipelines: on_pass; pushes start no pipeline; opening a merge request starts the project's own "
                "merge-request pipeline if it has one, a handed-back draft's too, and that pipeline runs the "
                "worker's scripts; on a pass airlock makes sure one pipeline has run for the final commit, or says in "
                "the pull request why not"),
    "skip": ("pipelines: skip; pushes carry ci.skip, so a push starts no pipeline and airlock starts none; "
             "opening the merge request starts whatever the project's configuration starts for a merge request, "
             "a handed-back draft's too, running the worker's build and test scripts on the instance's runners; "
             "airlock does not stop that"),
    "run": ("pipelines: run; a pipeline runs the worker's build and test scripts on the instance's runners at every "
            "push, with whatever variables the project gives unprotected branches; airlock does not stop that"),
    "gate": ("pipelines: gate; pushes carry ci.skip, and at every attempt that meets every criterion airlock starts "
             "the project's own pipeline on the ticket's branch, which runs the worker's build and test scripts on "
             "the project's runners with whatever the project gives unprotected branches; a red pipeline sends the "
             "worker round again with the failed jobs' names, stages and log tails; opening the merge request "
             "starts whatever the project's configuration starts for a merge request"),
}
# What a GitHub lane with pipelines: gate lets run and what it judges, said by `check`. airlock starts nothing on GitHub.
GITHUB_GATE_NOTE = ("pipelines: gate; the repository's own push workflows run the worker's build and test scripts at "
                    "every push, with whatever the repository gives a push to an unprotected branch; at every attempt "
                    "that meets every criterion airlock waits for the workflow runs that push started and judges "
                    "them, starting none; a red run sends the worker round again with the failed jobs' names, "
                    "workflows, failed steps and log tails; jobs that run only on pull requests do not run before "
                    "delivery; a commit whose message skips CI stops the run for a person")
# Said by `check` for a GitHub or GitLab lane that has chosen not to have its project's own CI decide a pass.
NO_GATE_NOTE = ("the project's own CI does not decide whether a run passes: a run whose CI is red is delivered as a "
                "ready pull request")
PIPELINE_LIMITS = ("a pipeline a person starts runs the worker's build and test scripts too; airlock guards the CI "
                   "configuration files, not the scripts they call, and does not check a configuration brought in "
                   "from another project or an address")
LOGIN_LIMIT = 20   # seconds `glab auth status` may take: `check`, and every run, asks before it starts


def stage_nodes(parsed: tuple[graph.Node, ...]) -> list[graph.StageNode]:
    found: list[graph.StageNode] = []
    for node in parsed:
        if isinstance(node, graph.StageNode):
            found.append(node)
        elif isinstance(node, graph.Loop):
            found.extend(node.body)
        elif isinstance(node, graph.Choice):
            found.extend(each for _, branch in node.branches() for each in branch if isinstance(each, graph.StageNode))
    return found


def _placement_problems(parsed: tuple[graph.Node, ...]) -> list[str]:
    """deliver belongs to a choice's converged branch and hand_back to its exhausted or stuck branch, alone."""
    placed: list[tuple[str, str]] = []   # (stage, where it is)
    for node in parsed:
        if isinstance(node, graph.StageNode):
            placed.append((node.stage, "outside a choice"))
        elif isinstance(node, graph.Loop):
            placed += [(each.stage, "in a loop") for each in node.body]
        elif isinstance(node, graph.Choice):
            placed += [(each.stage, name) for name, branch in node.branches() for each in branch
                       if isinstance(each, graph.StageNode)]
    found: list[str] = []
    for stage, where in placed:
        if stage == "hand_back" and where not in ("exhausted", "stuck"):
            found.append("stage hand_back is only for a choice's exhausted or stuck branch")
        elif stage == "deliver" and where in ("exhausted", "stuck"):
            found.append("stage deliver is only for a choice's converged branch")
        elif stage == "pipeline" and where != "in a loop":
            found.append("stage pipeline is only for a build loop")
    return list(dict.fromkeys(found))


def _gate_problems(config: lanes.Config, name: str, lane: lanes.Lane) -> list[str]:
    """A gate lane's build loop ends on its pipeline passing; no other lane has a pipeline stage."""
    try:
        parsed = graph.parse(config.graphs[lane.graph])
    except (KeyError, graph.GraphError):
        return []   # reported elsewhere
    if lane.repo.pipelines == "gate":
        if not any(isinstance(node, graph.Loop) and node.until == ("pipeline", "passed") for node in parsed):
            return [f"lane {name}: pipelines: gate needs its graph's build loop to end on the pipeline stage: "
                    "until: {pipeline: passed}"]
        # The pipeline runs only for an attempt the hidden tests passed: filter, then pipeline, as the loop's end.
        for node in parsed:
            if isinstance(node, graph.Loop) and node.until == ("pipeline", "passed"):
                body = node.body
                if not (len(body) >= 2 and body[-2].stage == "filter" and "not_passed" in body[-2].repeat_on
                        and body[-1].stage == "pipeline"):
                    return [f"lane {name}: pipelines: gate needs its build loop to end with filter, its not_passed "
                            "in repeat_on, then pipeline"]
    elif any(node.stage == "pipeline" for node in stage_nodes(parsed)):
        return [f"lane {name}: its graph has a pipeline stage, which is only for a lane with pipelines: gate"]
    return []


def _model_hosts() -> set[str]:
    """The hosts the credentials' providers open to a worker, as their profiles name them."""
    return {endpoint["host"] for _, profile, _ in paths.CREDENTIALS.values()
            for endpoint in json.loads(profile.read_text())["endpoints"]}


def _model_host_problems(config: lanes.Config) -> list[str]:
    """A package host that is the model's own: the gateway refuses a second rule for a host a provider opens."""
    named = [(f"lane {name}", lane.packages) for name, lane in config.lanes.items()]
    named += [(f"lane {name}: input {key}", each.packages)
              for name, lane in config.joint.items() for key, each in lane.inputs.items()]
    hosts = _model_hosts()
    return [f"{who}: packages names the model's own host, {host}; the credential's provider already opens it, "
            "and a second rule for it is refused by the gateway"
            for who, packages in named for host in packages if host in hosts]


def problems(path: Path, *, meter: object | None = None, ask_meter: bool = True,
             files: Callable[[lanes.Repo, str], str | None] | None = None,
             forges: Callable[[lanes.Repo], forge.Forge] | None = None, starting: bool = False) -> list[str]:
    """Every reason the lane file cannot be run. Empty when it can. `meter` is the meter's client; None means
    meter.client, asked only about a lane whose hard cap is at the gateway, and only when `ask_meter`: a run asks
    the meter about its own lane alone, so that a lane beside it is never stopped by a meter it does not use.
    `files` reads a file from a repo's base branch; None means the lane's own forge. `forges` gives a repo's
    forge, asked whether its login is good; None means forge.for_repo."""
    try:
        config = lanes.load(path)
    except lanes.LaneError as exc:
        return exc.problems
    old_git = gitcheck.problem()   # first: every other finding that asks git is then left out, since it cannot be known
    found = [old_git] if old_git is not None else []
    found += lanes.problems(config, starting=starting) + _model_host_problems(config)
    if (changed := broken(config.dir / ".airlock" / "ledger.db")) is not None:   # control.home imports this module
        found.append(changed)
    for name, raw in config.graphs.items():
        try:
            parsed = graph.parse(raw)
        except graph.GraphError as exc:
            found += [f"graph {name}{problem}" for problem in exc.problems]
            continue
        found += [f"graph {name}{problem}" for problem in graph.check(parsed, SPECS, BUDGETS)]
        found += [f"graph {name}: {problem}" for problem in _placement_problems(parsed)]
        for node in stage_nodes(parsed):
            found += [f"graph {name}: stage {node.stage}: {problem}" for problem in setting_problems(node)]
            if node.stage in JOINT_STAGES:
                found.append(f"graph {name}: stage {node.stage} belongs to a joint lane and cannot be used in a lane's graph")
            if node.stage in JUDGE_STAGES:
                found.append(f"graph {name}: stage {node.stage} belongs to `airlock judge` and cannot be used in a "
                             "lane's graph")
            if node.stage in PLACED_STAGES:
                found.append(f"graph {name}: stage {node.stage} is placed by the engine on a lane that sets "
                             f"`{PLACED_STAGES[node.stage]}`; leave it out of the graph")
    for name, lane in config.lanes.items():
        found += _gate_problems(config, name, lane)
        if ask_meter and lane.budgets.cap == "meter":
            try:
                (meter or meter_client).status()
            except meter_client.MeterDown:
                found.append(f"lane {name}: cap is meter and the meter is not answering; "
                             "start it with `airlock meter serve`, or see docs/meter.md")
        # A lane with no credential has no route to a model, so there is nothing to price.
        if lane.credential is None or lane.graph not in config.graphs:
            continue
        try:
            nodes = stage_nodes(graph.parse(config.graphs[lane.graph]))
        except graph.GraphError:
            continue   # reported above
        if lane.sabotage is not None:
            if prices.find(lane.sabotage.model) is None:
                found.append(f"lane {name}: model {lane.sabotage.model} has no price; add it to airlock_engine/prices.json")
            if "sabotage" not in {each.stage for each in stage_nodes(placed(graph.parse(config.graphs[lane.graph]), lane))}:
                found.append(f"lane {name}: sabotage is set but graph {lane.graph} delivers nowhere after its loop, "
                             "so no attempt would be tried")
        found += _quality_problems(name, lane, {each.stage for each in stage_nodes(
            placed(graph.parse(config.graphs[lane.graph]), lane))})
        if lane.lessons is not None and prices.find(lane.lessons.model) is None:
            found.append(f"lane {name}: lessons.model {lane.lessons.model} has no price; add it to "
                         "airlock_engine/prices.json")
        for node in nodes:
            model = node.settings.get("model")
            if node.stage in SPECS and SPECS[node.stage].worker and isinstance(model, str) and prices.find(model) is None:
                found.append(f"lane {name}: model {model} has no price; add it to airlock_engine/prices.json")
    for name, lane in config.lanes.items():
        found += _footprint_problems(name, lane)
        found += _lessons_problems(name, lane, starting=starting)
        if (lane.holdouts / "airlock.yaml").is_file():
            try:
                tickets.entry_points(lane.holdouts)
            except tickets.TicketError:
                # Fixed words: neither the manifest's text nor the exception's is kept.
                found.append(f"lane {name}: an entry point in the hidden tests' manifest is not a plain name and "
                             "path; a worker cannot be told it")
        if not lane.tickets.is_dir() or not (lane.holdouts / "airlock.yaml").is_file():
            continue
        try:
            known = tickets.criteria(lane.holdouts)
            stand = tickets.standing(lane.holdouts)
        except tickets.TicketError as exc:
            found.append(str(exc))
            continue
        seen: dict[str, str] = {}
        template = lane.footprint.branch if lane.footprint is not None else None
        ids: list[str] = []
        for file in tickets.load_all(lane.tickets):
            try:
                ticket = tickets.load(file)
            except tickets.TicketError as exc:
                found.append(f"{file.name}: {exc}")
                continue
            if ticket.id in seen:
                found.append(f"{file.name}: id {ticket.id} is also used by {seen[ticket.id]}")
            seen.setdefault(ticket.id, file.name)
            ids.append(ticket.id)
            found += [f"{file.name}: gate names {each}, which has no hidden tests"
                      for each in ticket.gate if each not in known]
            # A retired criterion in an old ticket's gate is allowed: the ticket ran before it was retired. One a
            # person judges never belonged in a gate.
            found += [f"{file.name}: gate names {each}, which a person judges (by_person); the hidden tests cannot "
                      "judge it" for each in ticket.gate if each in stand.by_person]
        if template is not None:
            found += [f"lane {name}: {each}" for each in lanes.branch_problems(template, lane.repo.base, ids)]
    if not starting:
        found += coverage_problems(config)   # a ticket run asks about its own lane only (control.py)
        found += stubs_problems(config)      # likewise
    found += _login_problems(config, forges or (lambda repo: forge.for_repo(repo, timeout=LOGIN_LIMIT)))
    found += _agreement_problems(config, meter if ask_meter else None, ask_meter)
    if not starting:
        found += spec_problems(config)   # a run asks about its own lane only (control.py)
    for name, lane in config.joint.items():
        if not (lane.holdouts / "airlock.yaml").is_file():
            continue   # reported by lanes.problems
        try:
            entries = tickets.entry_points(lane.holdouts)
        except tickets.TicketError:
            # Fixed words, as for a ticket lane: neither the manifest's text nor the exception's is kept.
            found.append(f"lane {name}: the hidden tests' manifest cannot be read, or an entry point in it is not a "
                         "plain name and path")
            continue
        # Each input's built folder is at /sandbox/built/<input>, so an entry point's first part names its input.
        if any(path.split("/")[0] not in lane.inputs for _, path in entries):
            found.append(f"lane {name}: the hidden tests' entry points must each begin with an input's name "
                         f"({', '.join(lane.inputs)})")
    # An image missing, unlabelled or holding another harness would judge the work with a harness this checkout
    # does not have, or fail every validation as faulty hidden tests: nothing starts until it is built again.
    # Asked only when the base image is right: a layer's name follows the base, so a stale base makes every
    # layer look unbuilt, and one line saying so is enough.
    def read_from(repo: lanes.Repo) -> Callable[[str], str | None]:
        if files is not None:
            return lambda path: files(repo, path)
        return lambda path: forge.for_repo(repo).read_file(repo.name, repo.base, path)

    if not starting:   # a run asks about its own lane only, in its prepare stage
        for name, lane in config.lanes.items():
            if not _unasked(lane.repo, old_git):
                found += _guidelines_problems(name, lane, read_from(lane.repo))
    stale = image.stale(config.base)
    if stale is None:
        for name, lane in config.lanes.items():
            if _unasked(lane.repo, old_git) and not lane.host_images:
                continue
            found += lane_images.resolve(f"lane {name}", lane.images, lane_images.reader(lane, read_from(lane.repo)),
                                         config.base, base_arg=lane_images.base_arg(lane), host=lane.host_images)[1]
        for name, lane in config.joint.items():
            for key, each in lane.inputs.items():
                if _unasked(each.repo, old_git):
                    continue
                found += lane_images.resolve(f"lane {name}: input {key}", each.images, read_from(each.repo),
                                              config.base)[1]
        # The drafter of lessons starts from airlock's reader layer; one line says it is missing, for every lane.
        if any(lane.lessons is not None for lane in config.lanes.values()):
            found += lane_images.readers("lessons", None, config.base)[1]
        # An agreement lane's readers start from airlock's reader layer, or the lane's own layer on it.
        for name, lane in config.agree.items():
            found += lane_images.readers(f"lane {name}", lane.agree.image, config.base)[1]
    if stale:
        found.append(stale)
    return found


# Said by `check` beside the refusal of a git too old for airlock: what it left out, and why.
SKIPPED = ("git is too old for airlock, so what needs a newer one was not looked at: which chunks will be read again and "
           "why, whether a folder is inside a checkout of a lane's repository, and what is on a local repository's "
           "base branch; run `airlock check` again with a newer git")


def _unasked(repo: lanes.Repo, old_git: str | None) -> bool:
    """Whether the repo's base branch cannot be read: git alone reads a local one, and this git is too old."""
    return old_git is not None and repo.forge == "local"


def _ceiling(budgets: lanes.Budgets | lanes.AgreeBudgets) -> str:
    return "hard_usd" if budgets.auto_raise else "ticket_usd"


def _auto_raise_note(name: str, lane: lanes.Lane | lanes.Agreement) -> list[str]:
    """A lane whose model calls are billed one by one, and whose runs may go past what they were expected to cost."""
    if not lane.budgets.auto_raise or lane.credential is None or lane.credential.kind != "api_key":
        return []
    return [f"lane {name}: auto_raise is on and the credential is an API key, which is billed for each call; a run goes past "
            f"ticket_usd (${lane.budgets.ticket_usd:.2f}) by itself, up to hard_usd (${lane.budgets.hard():.2f})"]


def _quality_problems(name: str, lane: lanes.Lane, stages: set[str]) -> list[str]:
    """A part of `quality` that could never do its work: a reviewer with no price or more money than a ticket has, or
    a graph with no place for the size limit or the reviewer."""
    quality, found = lane.quality, []
    if quality is None:
        return found
    for key, stage in (("size", "size"), ("review", "review")):
        if getattr(quality, key) is not None and stage not in stages:
            found.append(f"lane {name}: quality.{key} is set but graph {lane.graph} delivers nowhere after its loop, "
                         "so it would never be used")
    if quality.review is not None:
        if prices.find(quality.review.model) is None:
            found.append(f"lane {name}: quality.review.model {quality.review.model} has no price; add it to "
                         "airlock_engine/prices.json")
        for key in ("usd", "whole_usd") if quality.review.whole_every else ("usd",):
            # The whole project is read only when what is left would pay for the review of the change too.
            beside = quality.review.usd if key == "whole_usd" else 0.0
            if (cap := getattr(quality.review, key)) + beside > lane.budgets.most():
                found.append(f"lane {name}: quality.review.{key} (${cap:.2f}{', with usd beside it' if beside else ''}) "
                             f"is above {_ceiling(lane.budgets)} "
                             f"(${lane.budgets.most():.2f}); the reviewer could never start")
    return found


def _guidelines_problems(name: str, lane: lanes.Lane, read: Callable[[str], str | None]) -> list[str]:
    """A guidelines file that is not on the base branch: every run would stop before it handed anything over."""
    guidelines = lane.quality.guidelines if lane.quality is not None else None
    if guidelines is None:
        return []
    try:
        there = read(guidelines) is not None
    except Exception as exc:   # the forge's own words are not kept
        return [f"lane {name}: whether the guidelines file {guidelines} is on {lane.repo.base} could not be asked "
                f"({type(exc).__name__})"]
    return [] if there else [f"lane {name}: the guidelines file {guidelines} is not on {lane.repo.base}; add it to "
                             "the repository, or leave quality.guidelines out"]


def _lessons_problems(name: str, lane: lanes.Lane, *, starting: bool) -> list[str]:
    """A drafter that could never start, and a lessons file that may not cross. A run that is starting leaves the
    file to its own prepare stage, which stops that run and no other lane's."""
    if lane.lessons is None:
        return []
    found = []
    if lane.lessons.usd > lane.budgets.most():
        found.append(f"lane {name}: lessons.usd (${lane.lessons.usd:.2f}) is above {_ceiling(lane.budgets)} "
                     f"(${lane.budgets.most():.2f}); the drafter could never start")
    if not starting and lane.holdouts.is_dir() and (why := lessons.problem(lane)) is not None:
        found.append(f"lane {name}: {why}")
    return found


def _repos(config: lanes.Config) -> list[lanes.Repo]:
    """Every repository a lane names: each ticket lane's, and each joint lane's inputs'."""
    return [lane.repo for lane in config.lanes.values()] + [
        each.repo for lane in config.joint.values() for each in lane.inputs.values()]


def _agreement_problems(config: lanes.Config, meter: object | None, ask_meter: bool) -> list[str]:
    """What stops an agreement lane beyond its shape: where its cases and answers are, its chunks, its format, its
    readers' prices and its meter. A folder that is not there is said by lanes.problems, and not again here."""
    found: list[str] = []
    holdouts = lanes.hidden_tests(config)
    tickets_ = [each.tickets for each in config.lanes.values()]
    home = config.dir / ".airlock"
    for name, lane in config.agree.items():
        given = lane.agree
        kept = {"cases": given.cases, "answers": given.answers, "format": given.format}
        if given.scenarios is not None:
            kept["scenarios.template"] = given.scenarios.template
        if given.writer is not None:
            kept["writer.format"] = given.writer.format
        for key, folder in kept.items():
            if not (folder.is_dir() if key in ("cases", "answers") else folder.is_file()):
                continue
            for places, says in ((holdouts, "hidden tests"), (tickets_, "a tickets folder"),
                                 ([home], "airlock's own run records")):
                if any(lanes.inside(folder, each) or lanes.inside(each, folder) for each in places):
                    found.append(f"lane {name}: {key} is inside, or holds, {says}; nothing of it may reach a forge "
                                 "or a build worker")
            checkout = _remotes(folder)
            if checkout is not None and any(_names(url, checkout[0], repo) for url in checkout[1]
                                            for repo in _repos(config)):
                found.append(f"lane {name}: {key} is inside a checkout of a repository a lane runs; keep cases and "
                             "answers outside every lane's repository")
        found += _scenarios_problems(name, lane)
        if given.format.is_file():
            try:
                agreement_files.load_format(given.format)
            except agreement_files.FormatError as exc:
                found.append(f"lane {name}: {exc}")
        if given.cases.is_dir():
            listed = agreement_files.chunks(given.cases)
            if not listed and given.writer is None:
                found.append(f"lane {name}: cases holds no chunk: a chunk is a folder of case files")
            for chunk in listed:
                try:
                    agreement_files.case_files(given.cases, chunk, agreement_files.limits(given))
                except agreement_files.CasesError as exc:
                    found.append(f"lane {name}: {exc}")
        for reader in given.readers:
            if prices.find(reader.model) is None:
                found.append(f"lane {name}: model {reader.model} has no price; add it to airlock_engine/prices.json")
        if (writer := given.writer) is not None:
            if writer.format.is_file():
                try:
                    agreement_files.load_format(writer.format)
                except agreement_files.FormatError as exc:
                    found.append(f"lane {name}: writer.format: {exc}")
            if prices.find(writer.model) is None:
                found.append(f"lane {name}: writer model {writer.model} has no price; add it to airlock_engine/prices.json")
            if writer.usd > lane.budgets.most():
                found.append(f"lane {name}: writer.usd (${writer.usd:.2f}) is above {_ceiling(lane.budgets)} "
                             f"(${lane.budgets.most():.2f})")
        if (explain := given.explain) is not None:
            if prices.find(explain.model) is None:
                found.append(f"lane {name}: explainer model {explain.model} has no price; add it to "
                             "airlock_engine/prices.json")
            if explain.usd > lane.budgets.most():
                found.append(f"lane {name}: explain.usd (${explain.usd:.2f}) is above {_ceiling(lane.budgets)} "
                             f"(${lane.budgets.most():.2f}); the explainer could never start")
        if ask_meter and lane.budgets.cap == "meter":
            try:
                if (meter or meter_client).status().get("by_sandbox") is not True:
                    found.append(f"lane {name}: {meter_client.OLDER}")
            except meter_client.MeterDown:
                found.append(f"lane {name}: cap is meter and the meter is not answering; "
                             "start it with `airlock meter serve`, or see docs/meter.md")
    return list(dict.fromkeys(found))


def _scenarios_problems(name: str, lane: lanes.Agreement) -> list[str]:
    """Where an agreement lane writes its scenarios, and its template: a hidden-tests folder apart from the spec, the
    cases and the answers, a template that can be used, and chunk names a scenario's file name can hold."""
    given = lane.agree
    if given.scenarios is None:
        return []
    found: list[str] = []
    folder = given.scenarios.holdouts
    if folder.is_dir():
        for key in ("spec", "cases", "answers"):
            other = getattr(given, key)
            if lanes.inside(folder, other) or lanes.inside(other, folder):
                found.append(f"lane {name}: scenarios.holdouts is inside, or holds, the lane's {key}; keep the hidden "
                             "tests apart from them")
    if given.scenarios.template.is_file():
        try:
            scenarios.load_template(given.scenarios.template)
        except scenarios.TemplateError as exc:
            found.append(f"lane {name}: scenarios.template: {exc}")
    if given.cases.is_dir():
        found += [f"lane {name}: chunk {chunk}: a chunk's name may not hold -- when its scenarios are written"
                  for chunk in agreement_files.chunks(given.cases) if "--" in chunk]
    return found


RECHECKED = ("the lane has recheck, so each is checked first and only the cases the change could alter are read again; "
             "run with --whole to read every case")


def _spec_now(spec: Path, named: str) -> bool:
    """Whether the spec folder, as it is now, is the spec a written scenario names: by the hash of its files, so a
    copy or another checkout of the same spec is the same spec."""
    try:
        return implement.spec_hash(spec) == named
    except Exception:
        return False   # a folder that cannot be read is no spec


def stubs_problems(config: lanes.Config, only: str | None = None) -> list[str]:
    """Ticket lanes whose hidden tests, as they are now, have no passed stubs record in the ledger: a ticket would
    be judged on tests no stub was tried against. For the lane named by `only`, or for every ticket lane."""
    from . import proof
    found = []
    for name, lane in config.lanes.items():
        if (only is None or name == only) and (lane.holdouts / "airlock.yaml").is_file():
            if (said := proof.problem(config.dir / ".airlock" / "ledger.db", lane.holdouts, name)) is not None:
                found.append(said)
    return found


def coverage_problems(config: lanes.Config, only: str | None = None) -> list[str]:
    """Criteria of a ticket or joint lane's hidden tests that nothing tests: neither retired nor judged by a person,
    and named by no written scenario. When the manifest has generators, what they print cannot be known without
    running them, so `notes` says it instead and `airlock-harness validate` decides. An agreement lane is never
    asked: agreeing chunks is how the scenarios come to be. For the lane named by `only`, or for every lane."""
    found: list[str] = []
    uses = [(name, lane.holdouts) for name, lane in config.lanes.items()]
    uses += [(name, joint.holdouts) for name, joint in config.joint.items()]
    for name, holdouts in uses:
        if (only is not None and name != only) or not (holdouts / "airlock.yaml").is_file():
            continue
        try:
            stand = tickets.standing(holdouts)
        except tickets.TicketError:
            continue   # reported elsewhere
        found += _set_aside_problems(name, stand)
        named, generated = tickets.written_criteria(holdouts)
        if generated:
            continue
        found += [f"lane {name}: {each} has no hidden tests; write some, or list it under by_person or retired in "
                  "the hidden tests' manifest" for each in stand.judged() if each not in named]
        found += [f"lane {name}: {each} is {'retired' if each in stand.retired else 'judged by a person'} but has "
                  "hidden tests; take them out, or take it off the list"
                  for each in stand.criteria if each in named and (each in stand.retired or each in stand.by_person)]
    return found


def _set_aside_problems(name: str, stand: tickets.Standing) -> list[str]:
    known = set(stand.criteria)
    found = [f"lane {name}: {each} is under {key} but not under criteria in the hidden tests' manifest"
             for key, listed in (("retired", stand.retired), ("by_person", stand.by_person))
             for each in sorted(listed) if each not in known]
    found += [f"lane {name}: {each} is both retired and judged by a person (by_person)"
              for each in sorted(stand.retired & stand.by_person)]
    return found


def spec_problems(config: lanes.Config, only: str | None = None) -> list[str]:
    """Hidden tests whose scenarios, written from agreed answers, would judge a build on two readings of the spec:
    they name more than one spec, or a spec other than the folder of the lane that uses them, as it is now. For the
    lane named by `only`, or for every lane. An agreement lane is never refused its own runs by this: agreeing a
    chunk again is how it is put right."""
    found: list[str] = []
    uses: list[tuple[str, Path, Path | None]] = []
    for name, lane in config.lanes.items():
        uses.append((name, lane.holdouts, lane.spec))
    for name, joint in config.joint.items():
        uses.append((name, joint.holdouts, None))
    rechecked = set()
    for name, agree in config.agree.items():
        if agree.agree.scenarios is not None:
            uses.append((name, agree.agree.scenarios.holdouts, agree.agree.spec))
            if agree.agree.recheck is not None:
                rechecked.add(name)
    for name, holdouts, spec in uses:
        if only is not None and name != only:
            continue
        named = scenarios.specs_named(holdouts)
        if len(named) > 1:
            listed = "; ".join(f"{each}: {', '.join(sorted(chunks))}" for each, chunks in sorted(named.items()))
            found.append(f"lane {name}: the hidden tests hold scenarios written from {len(named)} specs ({listed}); "
                         "agree those chunks again on one spec (for a chunk no longer among the cases, delete its "
                         "answers--<chunk>--*.yaml files)")
        elif named and spec is not None:
            (each, chunks), = named.items()
            if spec.is_dir() and not _spec_now(spec, each):
                found.append(f"lane {name}: the hidden tests hold scenarios written from spec {each}, which is not the "
                             f"spec folder as it is now; agree again: {', '.join(sorted(chunks))} (for a chunk no "
                             "longer among the cases, delete its answers--<chunk>--*.yaml files)"
                             + (f"; {RECHECKED}" if name in rechecked else ""))
    return found


def _login_problems(config: lanes.Config, forges: Callable[[lanes.Repo], forge.Forge]) -> list[str]:
    """A GitLab repo whose host `glab` is not there for, or not logged in to: the command to run is named."""
    repos = [(f"lane {name}", lane.repo) for name, lane in config.lanes.items()]
    repos += [(f"lane {name}: input {key}", each.repo)
              for name, lane in config.joint.items() for key, each in lane.inputs.items()]
    found: list[str] = []
    asked: set[str] = set()
    for who, repo in repos:
        if repo.forge != "gitlab" or repo.gitlab_host in asked:
            continue   # one login a host
        asked.add(repo.gitlab_host)
        state = forges(repo).login_state()   # no answer in time is not a problem: the run asks again
        login = f"`glab auth login --hostname {repo.gitlab_host}`"
        if state == "missing":
            found.append(f"{who}: glab is not installed; install it, then run {login}")
        elif state == "rejected":
            found.append(f"{who}: glab is not logged in to {repo.gitlab_host}; run {login}")
    return found


def _gitlab_notes(name: str, repo: lanes.Repo, lab: forge.Forge) -> list[str]:
    """What a GitLab project's pipelines would run: whether they are on, where their configuration is, and what
    the lane's pipeline rule lets run."""
    settings = lab.ci_settings(repo.name)
    where = f"{repo.name} on {repo.gitlab_host}"
    if settings["enabled"] is False:
        return [f"lane {name}: pipelines are off for {where}"]
    config = settings["config_path"]
    if settings["enabled"] is None:
        found = [f"lane {name}: whether pipelines are on for {where} could not be asked"]
    else:
        found = [f"lane {name}: pipelines are on for {where}; their configuration is {config}" if config is not None
                 else f"lane {name}: pipelines are on for {where}; where their configuration lives could not be asked"]
    if config is not None and ("@" in config or "://" in config):
        found.append(f"lane {name}: the pipeline configuration for {repo.name} is {config}, outside the "
                     "repository; airlock does not guard it")
    found.append(f"lane {name}: {PIPELINE_NOTES[repo.pipeline_rule]}")
    found.append(f"lane {name}: {PIPELINE_LIMITS}")
    if repo.allow_workflows:
        found.append(f"lane {name}: workflows are allowed for {repo.name}; a CI configuration a worker commits "
                     "would run outside any sandbox")
    return found


def _overshoot(config: lanes.Config, lane: lanes.Lane) -> str:
    """How far past ticket_usd a ticket can go on the engine's own count, for the dearest model the lane's worker
    stages name (docs/interfaces.md, "The watchdog", says how it is worked out)."""
    try:
        nodes = stage_nodes(graph.parse(config.graphs[lane.graph]))
    except (KeyError, graph.GraphError):
        nodes = []
    models = [node.settings.get("model") for node in nodes if node.stage in SPECS and SPECS[node.stage].worker]
    named = [model for model in models if isinstance(model, str)]
    model = max(named, key=prices.overshoot) if named else None
    said = (f"for {model}" + ("" if prices.find(model) else " (it has no price: the dearest row's)")
            if model else "for the dearest model in the price table")
    return (f"past ticket_usd a ticket can go over by the calls in flight when the watchdog trips, up to about "
            f"${prices.overshoot(model):.2f} each {said}")


# A GitHub remote over https or ssh, with the repository's OWNER/NAME as its whole path.
GITHUB_REMOTE = re.compile(r"(?:https://(?:[^@/]+@)?|ssh://(?:[^@/]+@)?|[^@/:]+@)github\.com[:/](.+?)(?:\.git)?/?",
                           re.IGNORECASE)


def _remotes(folder: Path) -> tuple[Path, list[str]] | None:
    """The top of the git checkout the folder is in, and its remotes' URLs; None when it is not in one. Only the
    checkout's own config is read: nothing is asked of the network."""
    try:
        top = Path(gitio.git("rev-parse", "--show-toplevel", cwd=folder))
    except (gitio.GitError, OSError):
        return None
    try:
        listed = gitio.git("config", "--local", "--get-regexp", r"^remote\..*\.url$", cwd=top)
    except gitio.GitError:
        listed = ""   # no remote at all
    return top, [line.split(None, 1)[1] for line in listed.splitlines() if len(line.split(None, 1)) == 2]


def _gitlab_remote(host: str) -> re.Pattern[str]:
    """A GitLab remote on the host over http, https or ssh, with the project's full path as its whole path."""
    named = re.escape(host)
    return re.compile(rf"(?:(?:https?|ssh)://(?:[^@/]+@)?{named}(?::[0-9]+)?/|(?:[^@/:]+@)?{named}:)"
                      r"(.+?)(?:\.git)?/?", re.IGNORECASE)


def _names(url: str, top: Path, repo: lanes.Repo) -> bool:
    """Whether a remote's URL is the lane's repository."""
    if repo.forge == "github":
        found = GITHUB_REMOTE.fullmatch(url)
        return found is not None and found.group(1).lower() == repo.name.lower()
    if repo.forge == "gitlab":
        found = _gitlab_remote(repo.gitlab_host).fullmatch(url)
        return found is not None and found.group(1).lower() == repo.name.lower()
    where = Path(url.removeprefix("file://")).expanduser()
    return (where if where.is_absolute() else top / where).resolve() == Path(repo.name).resolve()


def _kept_inside(config: lanes.Config) -> list[str]:
    """A lane file inside a checkout of the repository a lane runs: a worker's commit could change it."""
    checkout = _remotes(config.dir)
    if checkout is None:
        return []
    top, urls = checkout
    repos = [(f"lane {name}", lane.repo) for name, lane in config.lanes.items()]
    repos += [(f"lane {name}: input {key}", each.repo)
              for name, lane in config.joint.items() for key, each in lane.inputs.items()]
    return [f"{who}: this lane file is inside a checkout of the repository the lane runs; a worker's commit could "
            "change it: keep the lane file, the tickets and the spec outside that repository"
            for who, repo in repos if any(_names(url, top, repo) for url in urls)]


def _open_credential(name: str, credential: lanes.Credential | None) -> list[str]:
    """A credential file that people other than its owner may read. Its permissions are asked, never its contents."""
    if credential is None or credential.file is None:
        return []
    try:
        mode = credential.file.stat().st_mode
    except OSError:
        return []   # not there: a problem, said by lanes.problems
    if not mode & 0o077:
        return []
    return [f"lane {name}: the credential file can be read or changed by others than its owner "
            f"(mode {stat.S_IMODE(mode):03o}); chmod 600 {credential.file}"]


def _plain_body_tickets(lane: lanes.Lane, matcher: words.Matcher) -> list[tuple[str, str]]:
    """Each ticket, by file name, whose title or body holds a word the matcher finds, with the first word."""
    found = []
    for file in tickets.load_all(lane.tickets):
        try:
            ticket = tickets.load(file)
        except tickets.TicketError:
            continue   # reported by problems
        if (word := matcher.first(ticket.title + "\n" + ticket.body)) is not None:
            found.append((file.name, word))
    return found


def _quote_notes(name: str, given: lanes.Agree) -> list[str]:
    """A spec folder that already holds a case's input, said but not refused: a specification written before the lane
    may hold one innocently, and the owner decides. Only a piece one case alone holds counts here, since a value many
    cases share is the specification's own vocabulary. A case that a writer made from the specification holds its words
    by right, and is left out. Fixed words and the owner's file and line; never the case."""
    from .stages import write_cases   # here: the stage is heavy
    if not (given.spec.is_dir() and given.cases.is_dir()):
        return []
    try:
        found = clarify.spec_quotes(given.spec, clarify.case_pieces(given.cases, given.quote_min, only_one_case=True,
                                                                        but=write_cases.written(given), limit=agreement_files.limits(given)))
    except (agreement_files.CasesError, clarify.Unreadable, OSError):
        return []   # said by problems, where it stops a run
    if found is None:
        return []
    place, count = found
    more = f" (and {count - 1} more {'line' if count == 2 else 'lines'})" if count > 1 else ""
    return [f"lane {name}: {place}{more} {clarify.QUOTE_WORDS}, or leave it if you meant it; every worker reads the "
            "specification, so a worker could fit its code to that one case"]


def _plain_body_said(name: str, file: str, word: str) -> str:
    return (f"lane {name}: ticket {file} holds \"{word}\", and a plain pull request body starts with the ticket's "
            "title and body as written; reword the ticket, for example by naming what to build rather than the "
            "criteria")


def _known(lane: lanes.Lane) -> list[str]:
    try:
        return sorted(tickets.criteria(lane.holdouts))
    except (tickets.TicketError, OSError):
        return []   # reported by problems


def _footprint_problems(name: str, lane: lanes.Lane) -> list[str]:
    """A lane whose plain body would carry what it refuses, and a lane with `criteria: all` whose spec does not
    name every criterion id: a refusal could then tell a worker an id it never read."""
    footprint = lane.footprint
    if footprint is None:
        return []
    found = []
    if footprint.criteria == "all" and (ids := _known(lane)):
        try:
            missing = words.unnamed(lane.spec, ids)
        except words.SpecUnreadable:
            missing = None
        if missing is None:
            found.append(f"lane {name}: criteria: all needs the spec folder read through, to see that it names "
                         "every criterion id, and it cannot be")
        elif missing:
            found.append(f"lane {name}: criteria: all refuses every criterion id in a commit, so the spec must name "
                         f"each one, and it does not name {', '.join(missing)}; a refusal would tell a worker an "
                         "id it never read; use criteria: true, or name them in the spec")
    if lane.tickets.is_dir() and (matcher := words.for_ticket(lane, _known(lane))):
        found += [_plain_body_said(name, file, word) for file, word in _plain_body_tickets(lane, matcher)]
    return found


def _plain_body_notes(name: str, lane: lanes.Lane) -> list[str]:
    """On a lane with `body: plain` that refuses no words or ids, each ticket whose title or body holds a criterion
    id: the pull request body starts with the ticket's title and body as written, and airlock never changes the
    owner's words. A lane that refuses words or ids refuses such a ticket instead (_footprint_problems)."""
    footprint = lane.footprint
    if footprint is None or footprint.body != "plain" or footprint.words or footprint.criteria \
            or not lane.tickets.is_dir():
        return []
    if not (matcher := words.Matcher((), _known(lane))):
        return []
    return [_plain_body_said(name, file, word) for file, word in _plain_body_tickets(lane, matcher)]


def _carry_notes(config: lanes.Config, name: str, lane: lanes.Lane) -> list[str]:
    """What the lane's next ticket would carry from earlier tickets, read from the ledger when there is one; that
    carrying is off; and criteria whose hidden tests only generators may give."""
    found: list[str] = []
    if not lane.carry:
        found.append(f"lane {name}: carry is false, so each ticket is judged on its own gate only; work that breaks "
                     "what an earlier ticket delivered can pass")
    holdouts, stand = lane.holdouts, None
    if (holdouts / "airlock.yaml").is_file():
        try:
            stand = tickets.standing(holdouts)
            named, generated = tickets.written_criteria(holdouts)
        except tickets.TicketError:
            stand, generated = None, False
        if stand is not None and generated and (bare := [each for each in stand.judged() if each not in named]):
            found.append(f"lane {name}: {', '.join(bare)} {'has' if len(bare) == 1 else 'have'} no written hidden "
                         "test; a generator may give some: `airlock-harness validate` says")
    db = config.dir / ".airlock" / "ledger.db"   # control.home, which imports this module
    if not lane.carry or not db.is_file() or not lane.tickets.is_dir():
        return found
    ledger = Ledger(db, readonly=True)
    try:
        loaded = [tickets.load(file) for file in tickets.load_all(lane.tickets)]
        place = carry.next_ticket([ticket.id for ticket in loaded], ledger, name)
        found += _place_notes(name, place)
        waiting = next((ticket for ticket in loaded if ticket.id == place.ticket), None)
        if waiting is None or stand is None:
            return found
        delivered = {each: by for each, by in carry.delivered(ledger, carry.same_product(config, name),
                                                                waiting.id).items()
                     if each not in waiting.gate and each not in stand.retired and each not in stand.by_person}
    except (tickets.TicketError, sqlite3.Error):
        return found   # reported elsewhere, or no ledger to read
    finally:
        ledger.close()
    sources = {ticket for each in delivered.values() for ticket in each}
    if delivered:
        found.append(f"lane {name}: the next ticket ({waiting.id}) carries {len(delivered)} "
                     f"criteri{'on' if len(delivered) == 1 else 'a'} from {len(sources)} delivered "
                     f"ticket{'' if len(sources) == 1 else 's'}")
    return found


def _place_notes(name: str, place: carry.Next) -> list[str]:
    """The tickets the lane's next run passes over: those taken as done, and those tried and not delivered."""
    found = []
    if count := len(place.untried):
        ends = place.untried[0] if count == 1 else f"{place.untried[0]} to {place.untried[-1]}"
        found.append(f"lane {name}: {count} ticket{'' if count == 1 else 's'} with no run in this ledger ({ends}) "
                     f"come{'s' if count == 1 else ''} before the last one delivered, and "
                     f"{'is' if count == 1 else 'are'} taken as done; name one to run it")
    if place.undelivered:
        found.append(f"lane {name}: {', '.join(place.undelivered)} ran and {'has' if len(place.undelivered) == 1 else 'have'} "
                     "not been delivered; `airlock run` starts such a ticket again only when it is named")
    return found


WORD = re.compile(r"[A-Za-z0-9_@+./-]+")   # what may be a path in a script or a settings file
MOST_NAMED = 40                             # the most files a protected file names that are asked about


def _size_notes(name: str, lane: lanes.Lane, forges: Callable[[lanes.Repo], forge.Forge]) -> list[str]:
    """Each file over `quality.size`'s limit whose path a protected file holds: a worker sent back to shorten it may not
    be able to, since it cannot change the file that names it. Both are read from the base branch as text. A protected
    pattern is not looked into: only a path is asked for."""
    limit = lane.quality.size if lane.quality is not None else None
    if limit is None or not lane.protected:
        return []
    by: dict[str, str] = {}
    try:
        lab = forges(lane.repo)
        for path in lane.protected:
            if any(mark in path for mark in "*?[") or (text := lab.read_file(lane.repo.name, lane.repo.base, path)) is None:
                continue
            for word in WORD.findall(text):
                each = word.removeprefix("./").rstrip(".")
                if any(part in ("", ".", "..") for part in each.split("/")):
                    continue   # a folder, an address or half of a pattern: no path to a file
                if filesize.matches(each, limit.files) and not filesize.matches(each, limit.skip):
                    by.setdefault(each, path)
        long = {each: text.count("\n") + (not text.endswith("\n")) for each in list(by)[:MOST_NAMED]
                if (text := lab.read_file(lane.repo.name, lane.repo.base, each))}
    except Exception as exc:   # the forge's own words are not kept
        return [f"lane {name}: whether a protected file names a file over quality.size's limit could not be asked "
                f"({type(exc).__name__})"]
    return [f"lane {name}: {each} is {lines} lines long, over quality.size's limit of {limit.file_lines}, and {by[each]}, "
            "which is protected, names it; a worker sent back to shorten it may not be able to split it: list it under "
            "quality.size's skip" for each, lines in long.items() if lines > limit.file_lines]


def _in_checkout(folder: Path) -> bool:
    """Whether the folder is inside a git checkout with a commit. Never raises."""
    try:
        gitio.git("rev-parse", "--verify", "--quiet", "HEAD", cwd=folder)
        return True
    except (gitio.GitError, OSError):
        return False


def _same_model_note(name: str, lane: lanes.Lane, raw: object) -> list[str]:
    """The reviewer is best a different model from the one that wrote the code: two of a kind miss the same things."""
    try:
        nodes = stage_nodes(graph.parse(raw))
    except graph.GraphError:
        return []
    if any(node.stage == "implement" and node.settings.get("model") == lane.quality.review.model for node in nodes):
        return [f"lane {name}: the reviewer is the worker's own model ({lane.quality.review.model}); a different one "
                "is less likely to miss what the worker missed"]
    return []


def _writer_notes(name: str, given: lanes.Agree) -> list[str]:
    """Which criteria a lane's case writer will be paid to write for in the next run."""
    from .stages import write_cases   # here: the stage is heavy
    if given.writer is None or not (wanted := write_cases.due(given)):
        return []
    shown = ", ".join(wanted[:10]) + (f" and {len(wanted) - 10} more" if len(wanted) > 10 else "")
    return [f"lane {name}: before the readers start, {given.writer.model} is given the spec and every case input, and writes "
            f"cases for the criteria with fewer than {given.writer.each} ({shown}), for at most ${given.writer.usd:.2f} a session"]


def _map_notes(config: lanes.Config, name: str, given: lanes.Agree, records: dict[str, dict]) -> list[str]:
    """Whether the lane's map of marks can be used, said from the first day, since it hangs on the sandboxes and the
    product; and when enough older tests are to be checked, what its marks still lack. `records` is the latest agreement
    of each chunk whose checker will be asked. Never a case."""
    from . import maps, marks   # here: they lead back to this module
    from .stages import recheck
    if maps.setting(given) is None:
        return [f"lane {name}: map: off; the checkers look at every older test"]
    head = f"lane {name}: map: "
    try:
        product = maps.product(config, given)
    except maps.Unused as why:
        return [f"{head}cannot be used, so the checkers look at every older test: {maps.said(why.reason, why.detail)}"]
    path, tried, delivered, wrong = config.dir / ".airlock" / "ledger.db", None, {}, False
    marked: marks.Marks | None = None
    unread = None
    try:
        marked = marks.load(maps.marks_file(given))
    except marks.MarksError as exc:
        unread = str(exc)
    if path.is_file():
        try:
            ledger = Ledger(path, readonly=True)
        except sqlite3.Error:
            return []   # said elsewhere
        try:
            tried = maps.trial(ledger, product, maps.tracer(given))
            delivered = carry.delivered(ledger, carry.same_product(config, product), "")
            wrong = marked is not None and maps.was_wrong(ledger, marked.hash)
        finally:
            ledger.close()
    if tried is not None and tried.get("ok"):
        found = [f"{head}ready; the trial on lane {product} passed"]
    elif tried is not None:
        found = [f"{head}cannot be used as things are, so the checkers look at every older test: "
                 f"{maps.said(tried.get('reason'))}; the next run that has a use for it tries again"]
    elif not delivered:
        found = [f"{head}not tried yet: lane {product} has delivered nothing it could play"]
    else:
        found = [f"{head}not tried yet; `airlock stubs --lane {product}` tries it, or the next run that has a use for it"]
    limit = agreement_files.limits(given)
    older = sum(len(agreement_files.case_files(given.cases, chunk, limit)) for chunk in records)
    if older <= maps.MANY:
        return found
    how = "the airlock-write-marks skill says how to write them"
    where = maps.marks_file(given)
    if unread is not None:
        return [*found, f"lane {name}: the marks cannot be used: {unread}; {how}"]
    try:
        every = maps.every(maps.edits(given, records))
    except (recheck.Whole, agreement_files.FormatError, gitio.GitError, OSError):
        return found   # the run says why
    missing = marked.missing(every) if marked is not None else every
    if missing:
        found.append(f"lane {name}: {older} older tests will be checked, and {len(missing)} of the {len(every)} edits of the "
                     f"rules have no entry in {where}, so the map will not be used; {how}:")
        found += [f"lane {name}:   edit {each.name} in {each.where}: {each.words[:100]}" for each in missing]
    elif wrong:
        found.append(f"lane {name}: {maps.said('wrong_before')}, so the map will not be used; look for the function that is "
                     f"missing from {where}; {how}")
    names = maps.kept_names(config, product)
    if marked is not None and names and (unknown := [each for each in marked.places(every) if each not in names]):
        found.append(f"lane {name}: the product had no function of these names when airlock last looked, so the marks may be "
                     f"wrong: {', '.join(unknown[:20])}")
    return found


def _recheck_notes(config: lanes.Config, name: str, given: lanes.Agree) -> list[str]:
    """What the next run of a lane with `recheck` will read, before it is paid for: the stale chunks it will read
    whole, and how large the change to the specification is. Never a case."""
    from . import agreement   # here: it reads this module, and the stage is heavy
    from .stages import recheck
    if given.recheck is None or not given.cases.is_dir():
        return []
    try:
        stale = agreement.stale_chunks(given, implement.spec_hash(given.spec))
    except implement._Unfit:
        return []   # the readers' stage says why
    found, records = [], {}
    whole: dict[str, list[str]] = {}
    for chunk, why in recheck.uncarried_each(given, stale).items():
        if why is not None:
            whole.setdefault(why, []).append(chunk)
        else:
            records[chunk] = recheck.agreed(given.answers, chunk)
    found += [f"lane {name}: every case will be read again of {', '.join(chunks)}: {recheck.REASONS[why]}"
              for why, chunks in whole.items()]
    size, limit = max(recheck.change_sizes(given.spec, list(records.values())), default=0), recheck.MAX_CHANGE_BYTES
    if size:
        said = f"lane {name}: the change to the specification its checkers will be handed is {size / 1024:.0f} KB"
        if size > limit:
            said += (f", over the limit of {limit // 1024} KB, so every case will be read again; make the change "
                     "smaller, or in parts, to have only the touched cases read")
        elif size > limit * 3 // 4:
            said += (f", near the limit of {limit // 1024} KB; over it, every case is read again")
        found.append(said)
    return [*found, *_map_notes(config, name, given, records)]


def reading(path: Path) -> list[str]:
    """Of the notes, what the next agreement runs will read. `check` says these also when it refuses: a spec edit always
    has it refuse a lane that writes scenarios, and it is then that the owner wants to know before paying. On a git too
    old to ask, that they were not looked at, never a guess."""
    try:
        config = lanes.load(path)
    except lanes.LaneError:
        return []
    if gitcheck.problem() is not None:
        return [SKIPPED]
    return [said for name, lane in config.agree.items() for said in _recheck_notes(config, name, lane.agree)]


def notes(path: Path, *, actions: Callable[[str], bool | None] | None = None,
          forges: Callable[[lanes.Repo], forge.Forge] | None = None) -> list[str]:
    """Things a person should know that do not stop a run. Empty when the lane file cannot be loaded. `actions`
    asks whether GitHub Actions is on; `forges` gives a GitLab repo's forge; None means each lane's own."""
    try:
        config = lanes.load(path)
    except lanes.LaneError:
        return []
    old_git = gitcheck.problem() is not None
    found: list[str] = [SKIPPED] if old_git else []
    for name, lane in config.lanes.items():
        if lane.budgets.cap == "meter":
            found.append(f"lane {name}: hard cap at the gateway, ${lane.budgets.hard():.2f} a ticket")
        else:
            found.append(f"lane {name}: the engine's own count; a second Claude Code in the sandbox is not counted, "
                         f"and request bodies are not checked; {_overshoot(config, lane)}")
        if lane.packages and lane.lock is None:
            found.append(f"lane {name}: package hosts are open and the lane names no lock file; a pull request "
                         "cannot then say whether the dependencies changed (docs/project-contract.md)")
        if lane.repo.forge in ("github", "gitlab") and lane.repo.pipelines != "gate":
            found.append(f"lane {name}: {NO_GATE_NOTE}")
        if lane.repo.forge == "github":
            enabled = (actions or forge.GitHub().actions_enabled)(lane.repo.name)
            if enabled is not False:
                # The branch is pushed at every collect, before the hidden tests have judged anything.
                state = (f"Actions is on for {lane.repo.name};" if enabled else
                         f"whether Actions is on for {lane.repo.name} could not be asked; if it is,")
                found.append(f"lane {name}: {state} workflows already on the base branch run the worker's build and "
                             "test scripts in its pull request, with whatever that repo gives pull requests; "
                             "airlock does not stop that")
                if lane.repo.allow_workflows:
                    state = "Actions is on" if enabled else "whether Actions is on could not be asked"
                    found.append(f"lane {name}: workflows are allowed and {state} for {lane.repo.name}; "
                                 "a workflow a worker commits would run outside any sandbox")
            if lane.repo.pipelines == "gate":
                if enabled is False:
                    found.append(f"lane {name}: Actions is off for {lane.repo.name}, so pipelines: gate finds no "
                                 "workflow runs and stops every run whose attempt meets the criteria")
                found.append(f"lane {name}: {GITHUB_GATE_NOTE}")
        if lane.repo.forge == "gitlab":
            found += _gitlab_notes(name, lane.repo, (forges or forge.for_repo)(lane.repo))
        found += _plain_body_notes(name, lane)
        if lane.lessons is not None and not lane.lessons.file.exists():
            found.append(f"lane {name}: the lessons file {lane.lessons.file} is not there yet; workers are given no "
                         "lessons until it is")
        if lane.quality is not None and lane.quality.review is not None and lane.graph in config.graphs:
            found += _same_model_note(name, lane, config.graphs[lane.graph])
        found += _carry_notes(config, name, lane)
        if not (old_git and lane.repo.forge == "local"):
            found += _size_notes(name, lane, forges or forge.for_repo)
        found += _auto_raise_note(name, lane) + _open_credential(name, lane.credential)
        if lane.credential is not None and lane.web_search:
            # The accepted risk of search, said where a person sets up a lane. No credential: no model, no search.
            found.append(f"lane {name}: web search is on; a worker can put what it can read (the repo and the spec, "
                         "never the hidden tests or the credential) into search queries; set web_search: false to stop it")
    for name, lane in config.joint.items():
        found.append(f"lane {name}: a joint lane; it builds {', '.join(lane.inputs)} from their base branches and has no worker")
    for name, lane in config.agree.items():
        readers = [each.model for each in lane.agree.readers]
        found.append(f"lane {name}: an agreement lane; {len(readers)} readers ({', '.join(readers)}) read the spec and "
                     "each chunk's cases, with web search off; case inputs cross to them, and nothing else of the "
                     "hidden tests")
        found += _writer_notes(name, lane.agree)
        if lane.agree.recheck is not None and lane.agree.recheck.sample == 0:
            found.append(f"lane {name}: recheck has sample: 0, so what recheck carries is never checked")
        if lane.agree.recheck is not None and not old_git and not _in_checkout(lane.agree.spec):
            found.append(f"lane {name}: recheck is set, but the spec folder is not in a git checkout, so the agreed "
                         "answers name no commit of it and recheck reads every case; commit the spec in a checkout")
        if not old_git:
            found += _recheck_notes(config, name, lane.agree)
        if lane.budgets.cap == "meter":
            found.append(f"lane {name}: hard cap at the gateway, ${lane.budgets.hard():.2f} a run")
        else:
            found.append(f"lane {name}: the engine's own count; a second Claude Code in the sandbox is not counted, "
                         "and request bodies are not checked")
        if lane.agree.scenarios is not None and (loose := scenarios.unmarked_by_hand(lane.agree.scenarios.holdouts)):
            shown = ", ".join(loose[:5]) + (f" and {len(loose) - 5} more" if len(loose) > 5 else "")
            found.append(f"lane {name}: {len(loose)} hidden {'test' if len(loose) == 1 else 'tests'} beside the agreed "
                         f"ones {'was' if len(loose) == 1 else 'were'} not written from agreed answers and "
                         f"{'is' if len(loose) == 1 else 'are'} not marked hand-written ({shown}); no reader agreed "
                         "their expected results, and validate and stubs cannot see a wrong one; put their inputs "
                         "through this lane as cases, or begin each file with the line # hand-written: <why>")
        found += _quote_notes(name, lane.agree)
        for model in dict.fromkeys(model for model in readers if readers.count(model) > 1):
            found.append(f"lane {name}: two readers run {model}; readers on one model can share a misreading, so "
                         "give each a different model where the account has them")
        found += _auto_raise_note(name, lane) + _open_credential(name, lane.credential)
    from . import skills   # here: skills reads this module for its folder checks
    return found + ([] if old_git else _kept_inside(config)) + skills.notes(config) + features.notes(config)
