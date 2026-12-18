"""The stages the engine has: their signals, and the settings their lines may carry."""
from __future__ import annotations

from .graph import StageNode, StageSpec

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
}
JOINT_STAGES = ("gather", "assemble", "verdict")   # a joint lane's fixed graph's: they read the lane's inputs
JUDGE_STAGES = ("take", "try_build", "judgement")   # `airlock judge`'s fixed graph's: no lane file names them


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
