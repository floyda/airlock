"""The stages the engine has: their signals, and the settings their lines may carry."""
from __future__ import annotations

from dataclasses import replace

from .graph import Choice, Loop, StageNode, StageSpec

SPECS: dict[str, StageSpec] = {
    "intake": StageSpec(("accepted", "refused")),
    "prepare": StageSpec(("ready",)),
    "implement": StageSpec(("done", "timeout"), continues=frozenset({"timeout"}), worker=True,
                           settings=frozenset({"model", "max_turns", "session", "fresh_after", "program"})),
    "collect": StageSpec(("new_commit", "no_commit")),
    "validate": StageSpec(("scored", "build_failed")),
    "filter": StageSpec(("passed", "not_passed", "untestable")),
    # pipelines: gate only, as the build loop's last stage and its until: failed starts the next attempt.
    "pipeline": StageSpec(("passed", "failed")),
    "deliver": StageSpec(("delivered",)),
    "hand_back": StageSpec(("handed_back", "nothing"), continues=frozenset({"nothing"})),
    "gather": StageSpec(("gathered",)),
    "assemble": StageSpec(("scored", "build_failed")),
    "verdict": StageSpec(("passed", "not_passed", "untestable")),
    "take": StageSpec(("taken", "no_merge")),
    "try_build": StageSpec(("scored", "build_failed")),
    "judgement": StageSpec(("met", "not_met", "untestable")),
    # Placed by the engine at the end of the build loop on a lane with `quality.size`: over sends the worker round once.
    "size": StageSpec(("passed", "over"), settings=frozenset({"attempts"})),
    # Run by the engine when no attempt after that passed: the branch goes back to the files of the one that did.
    "restore": StageSpec(("restored",), settings=frozenset({"attempt"})),
    # Placed before deliver on a lane with `quality.review`, and run after the delivery of every so many tickets. Both
    # only report.
    "review": StageSpec(("done",)),
    "review_whole": StageSpec(("done",)),
    # Placed by the engine before deliver on a lane with `sabotage`; it never stops the ticket.
    "sabotage": StageSpec(("done",)),
    # Run by the engine after a run has passed or failed, on a lane with `lessons`; it never changes how it ended.
    "draft_lessons": StageSpec(("done",)),
}
JOINT_STAGES = ("gather", "assemble", "verdict")   # a joint lane's fixed graph's: they read the lane's inputs
JUDGE_STAGES = ("take", "try_build", "judgement")   # `airlock judge`'s fixed graph's: no lane file names them
# Run by the engine from a lane's setting, by the setting's name: no graph names them.
PLACED_STAGES = {"sabotage": "sabotage", "draft_lessons": "lessons", "size": "quality", "restore": "quality",
                 "review": "quality", "review_whole": "quality"}


def _sized(loop: Loop) -> Loop:
    """A build loop that ends on the size limit: its own last stage goes on to it, and any other signal of that stage
    starts the next attempt, as it did when the loop ended there."""
    stage, signal = loop.until
    body: list = []
    for node in loop.body:
        if isinstance(node, StageNode) and node.stage == stage:
            again = tuple(each for each in SPECS[stage].signals if each != signal
                          and each not in node.stop_on and each not in node.end_on)
            body += [replace(node, repeat_on=again), StageNode("size", {"attempts": loop.max})]
        else:
            body.append(node)
    return replace(loop, body=tuple(body), until=("size", "passed"))


def placed(nodes: tuple, lane: object) -> tuple:
    """A ticket lane's graph as it runs. Just before each deliver in a choice's converged branch: a sabotage stage with
    `sabotage` set, and a review stage with `quality.review`. With `quality.size`, a size stage at the end of each loop
    whose converged branch delivers."""
    quality = getattr(lane, "quality", None)
    before = (*((StageNode("sabotage"),) if getattr(lane, "sabotage", None) is not None else ()),
              *((StageNode("review"),) if quality is not None and quality.review is not None else ()))

    def delivers(branch: tuple) -> bool:
        return any(isinstance(node, StageNode) and node.stage == "deliver" for node in branch)

    def put(branch: tuple) -> tuple:
        out: list = []
        for node in branch:
            if isinstance(node, StageNode) and node.stage == "deliver":
                out += before
            out.append(node)
        return tuple(out)
    built = {node.loop for node in nodes if isinstance(node, Choice) and delivers(node.converged)}
    sized = quality is not None and quality.size is not None
    return tuple(replace(node, converged=put(node.converged)) if isinstance(node, Choice)
                 else _sized(node) if sized and isinstance(node, Loop) and node.name in built else node for node in nodes)


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def setting_problems(node: StageNode) -> list[str]:
    """What is wrong with the values of a stage's settings."""
    given, found = node.settings, []
    if "model" in given and not isinstance(given["model"], str):
        found.append("model must be text; it is passed to the worker as written")
    if "max_turns" in given and not _count(given["max_turns"]):
        found.append("max_turns must be a number from 1")
    if "session" in given and given["session"] not in ("continue", "fresh"):
        found.append("session must be continue or fresh")
    if "fresh_after" in given and not _count(given["fresh_after"]):
        found.append("fresh_after must be a number from 1")
    program = given.get("program", ["claude"])
    if not isinstance(program, list) or not program or not all(isinstance(word, str) for word in program):
        found.append("program must be a list of at least one word")
    return found
