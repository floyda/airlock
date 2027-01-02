"""The flow a lane runs: a sequence of stages, one kind of loop, and a choice on how a loop ended."""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field


class GraphError(ValueError):
    """The graph is misshapen. problems holds one line for each thing wrong."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class StageSpec:
    """What the runner and the checks need to know about a stage."""
    signals: tuple[str, ...]                 # every signal it can emit; the first continues
    continues: frozenset[str] = frozenset()  # further signals that continue
    settings: frozenset[str] = frozenset()   # the settings its line may carry
    worker: bool = False                     # it calls a model, so the dollar budget is checked before it

    def goes_on(self, signal: str) -> bool:
        return signal == self.signals[0] or signal in self.continues


@dataclass(frozen=True)
class StageNode:
    stage: str
    settings: Mapping[str, object] = field(default_factory=dict)
    repeat_on: tuple[str, ...] = ()   # in a loop: these signals end the iteration there
    stop_on: tuple[str, ...] = ()     # these signals stop the run for a person
    # In a loop: these signals end the loop there, as exhausted, with no iteration left run. Only airlock's own
    # graphs set it (an agreement round that did not agree has nothing more to read); a lane file cannot. A review that leaves a finding
    # open with no round left ends the build loop by it too.
    end_on: tuple[str, ...] = ()


AT_ONCE = 2   # the most stages, and so the most sandboxes, that work side by side in one run


@dataclass(frozen=True)
class Together:
    """Stages that work side by side, at most `at_once` of them at a time; the next node waits for them all. Each has
    a sandbox of its own and is told nothing of the others. Only airlock's own graphs have it (an agreement lane's
    readers); a lane file cannot."""
    nodes: tuple[StageNode, ...]
    at_once: int = AT_ONCE


@dataclass(frozen=True)
class Later:
    """Nodes that depend on what the stages before them gave: `make` is asked for them, with the run's context, when the
    walk gets there, and gives the same ones when a resumed run asks again. Only airlock's own graphs have it."""
    make: Callable[[object], tuple[StageNode | Together, ...]]


@dataclass(frozen=True)
class Fail:
    reason: str


@dataclass(frozen=True)
class Loop:
    name: str
    max: int | str                    # a number, or the name of a budget
    body: tuple[StageNode | Together, ...]
    until: tuple[str, str]            # (stage, signal): the loop has converged when that stage gives that signal


@dataclass(frozen=True)
class Choice:
    loop: str
    converged: tuple[StageNode | Fail, ...]
    exhausted: tuple[StageNode | Fail, ...]
    stuck: tuple[StageNode | Fail, ...] | None = None   # None: a loop that ends stuck takes exhausted

    def branches(self) -> tuple[tuple[str, tuple[StageNode | Fail, ...]], ...]:
        """Each branch the choice has, by name."""
        return (("converged", self.converged), ("exhausted", self.exhausted),
                *((("stuck", self.stuck),) if self.stuck is not None else ()))


Node = StageNode | Together | Later | Loop | Choice | Fail
KINDS = ("stage", "loop", "choice", "fail")


def parse(raw: list) -> tuple[Node, ...]:
    """Turn the graph as written in lanes.yaml into its parts. Only the shape is checked here."""
    problems: list[str] = []
    nodes = tuple(_node(item, f"[{i}]", problems, top=True) for i, item in enumerate(raw))
    if problems:
        raise GraphError(problems)
    return nodes


def _names(value: object, where: str, key: str, problems: list[str]) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(each, str) for each in value):
        problems.append(f"{where}: {key} must be a list of signal names")
        return ()
    return tuple(value)


def _node(item: object, where: str, problems: list[str], *, top: bool) -> Node:
    if not isinstance(item, dict):
        problems.append(f"{where}: not a mapping")
        return Fail("invalid")
    kinds = [kind for kind in KINDS if kind in item]
    if len(kinds) != 1:
        problems.append(f"{where}: needs exactly one of stage, loop, choice, fail")
        return Fail("invalid")
    kind = kinds[0]
    if kind == "stage":
        settings = {key: value for key, value in item.items() if key not in ("stage", "repeat_on", "stop_on")}
        return StageNode(str(item["stage"]), settings, _names(item.get("repeat_on"), where, "repeat_on", problems),
                         _names(item.get("stop_on"), where, "stop_on", problems))
    if kind == "fail":
        for key in item.keys() - {"fail"}:
            problems.append(f"{where}: fail has no setting {key}")
        return Fail(str(item["fail"]))
    if not top:
        problems.append(f"{where}: a {kind} cannot be nested")
        return Fail("invalid")
    if kind == "loop":
        for key in sorted(item.keys() - {"loop", "max", "body", "until"}):
            problems.append(f"{where}: loop has no setting {key}")
        until = item.get("until")
        if not isinstance(until, dict) or len(until) != 1:
            problems.append(f"{where}: until needs one stage and one signal")
            until = {"": ""}
        body = item.get("body")
        if not isinstance(body, list):
            problems.append(f"{where}: body must be a list of stages")
            body = []
        stages: list[StageNode] = []
        for j, each in enumerate(body):
            node = _node(each, f"{where}.body[{j}]", problems, top=False)
            if isinstance(node, StageNode):
                stages.append(node)
            elif not (isinstance(each, dict) and ("loop" in each or "choice" in each)):
                problems.append(f"{where}.body[{j}]: only stages may be in a loop")
        (stage, signal), = until.items()
        return Loop(str(item["loop"]), item.get("max"), tuple(stages), (str(stage), str(signal)))
    for key in sorted(item.keys() - {"choice", "converged", "exhausted", "stuck"}):
        problems.append(f"{where}: choice has no setting {key}")
    if not isinstance(item.get("converged"), list) or not isinstance(item.get("exhausted"), list):
        problems.append(f"{where}: a choice needs both converged and exhausted, each a list")
        return Fail("invalid")
    if "stuck" in item and not isinstance(item["stuck"], list):
        problems.append(f"{where}: stuck must be a list")
        return Fail("invalid")
    branches = []
    for name in ("converged", "exhausted", "stuck"):
        if name not in item:
            branches.append(None)
            continue
        nodes = tuple(_node(each, f"{where}.{name}[{j}]", problems, top=False) for j, each in enumerate(item[name]))
        branches.append(tuple(node for node in nodes if isinstance(node, (StageNode, Fail))))
    return Choice(str(item["choice"]), branches[0], branches[1], branches[2])


def check(graph: tuple[Node, ...], specs: Mapping[str, StageSpec], budgets: Collection[str]) -> list[str]:
    """What would make the graph fail or hang at run time. Empty when it can be run."""
    problems: list[str] = []
    loops: dict[str, Loop] = {}

    def stage(node: StageNode, where: str, loop: Loop | None) -> None:
        spec = specs.get(node.stage)
        if spec is None:
            problems.append(f"{where}: unknown stage {node.stage}")
            return
        for key in node.settings:
            if key not in spec.settings:
                problems.append(f"{where}: stage {node.stage} takes no setting {key}")
        for signal in (*node.repeat_on, *node.stop_on):
            if signal not in spec.signals:
                problems.append(f"{where}: stage {node.stage} cannot emit {signal}")
        if node.repeat_on and loop is None:
            problems.append(f"{where}: repeat_on is only for a stage inside a loop")
        if loop is not None and node.stage == loop.until[0]:
            return  # the until stage's other signals start the next iteration
        for signal in spec.signals:
            if not spec.goes_on(signal) and signal not in node.repeat_on and signal not in node.stop_on:
                problems.append(f"{where}: signal {signal} of stage {node.stage} is not handled; "
                                "list it in repeat_on or stop_on")

    for i, node in enumerate(graph):
        where = f"[{i}]"
        if isinstance(node, StageNode):
            stage(node, where, None)
        elif isinstance(node, Loop):
            if node.name in loops:
                problems.append(f"{where}: two loops are named {node.name}")
            loops[node.name] = node
            counted = isinstance(node.max, int) and not isinstance(node.max, bool) and node.max >= 1
            if not counted and not (isinstance(node.max, str) and node.max in budgets):
                problems.append(f"{where}: loop {node.name} needs a max: a number from 1, or the name of a budget")
            until_stage, until_signal = node.until
            if until_stage not in [each.stage for each in node.body]:
                problems.append(f"{where}: until names {until_stage}, which is not in the loop")
            elif until_stage in specs and until_signal not in specs[until_stage].signals:
                problems.append(f"{where}: stage {until_stage} cannot emit {until_signal}")
            for j, each in enumerate(node.body):
                stage(each, f"{where}.body[{j}]", node)
        elif isinstance(node, Choice):
            if node.loop not in loops:
                problems.append(f"{where}: choice names {node.loop}, which is not an earlier loop")
            for name, branch in node.branches():
                for j, each in enumerate(branch):
                    if isinstance(each, StageNode):
                        stage(each, f"{where}.{name}[{j}]", None)
    return problems
