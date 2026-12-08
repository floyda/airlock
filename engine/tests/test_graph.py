import copy

import pytest
import yaml

from airlock_engine import graph
from airlock_engine.graph import Choice, Fail, GraphError, Loop, StageNode
from airlock_engine.specs import SPECS, setting_problems
from engine_helpers import LANES

DEFAULT = yaml.safe_load(LANES)["graphs"]["default"]


def problems(raw) -> list[str]:
    return graph.check(graph.parse(raw), SPECS, {"iterations"})


def changed(change) -> list:
    raw = copy.deepcopy(DEFAULT)
    change(raw)
    return raw


def test_the_default_graph_parses_into_its_parts():
    intake, prepare, loop, choice = graph.parse(DEFAULT)
    assert intake == StageNode("intake", {}, (), ("refused",)) and prepare == StageNode("prepare", {})
    assert isinstance(loop, Loop) and (loop.name, loop.max, loop.until) == ("build", "iterations", ("filter", "passed"))
    assert [node.stage for node in loop.body] == ["implement", "collect", "validate", "filter"]
    assert loop.body[0].settings == {"model": "test-model", "max_turns": 5, "session": "continue", "fresh_after": 2}
    assert loop.body[1].repeat_on == ("no_commit",) and loop.body[3].stop_on == ("untestable",)
    assert choice == Choice("build", (StageNode("deliver", {}),), (Fail("attempts_exhausted"),))


def test_the_default_graph_has_no_problems():
    assert problems(DEFAULT) == []


@pytest.mark.parametrize("change, says", [
    (lambda g: g.insert(0, {"stage": "polish"}), "unknown stage polish"),
    (lambda g: g[1].update(model="x"), "prepare takes no setting model"),
    (lambda g: g[2].pop("max"), "needs a max"),
    (lambda g: g[2].update(max=0), "needs a max"),
    (lambda g: g[2].update(max="patience"), "needs a max"),
    (lambda g: g[2].update(until={"deliver": "delivered"}), "until names deliver, which is not in the loop"),
    (lambda g: g[2].update(until={"filter": "perfect"}), "filter cannot emit perfect"),
    (lambda g: g[2]["body"][1].pop("repeat_on"), "signal no_commit of stage collect is not handled"),
    (lambda g: g[0].pop("stop_on"), "signal refused of stage intake is not handled"),
    (lambda g: g[0].update(repeat_on=["refused"], stop_on=[]), "repeat_on is only for a stage inside a loop"),
    (lambda g: g[2]["body"][3].update(stop_on=["untestable", "bored"]), "filter cannot emit bored"),
    (lambda g: g[3].update(choice="other"), "choice names other, which is not an earlier loop"),
    (lambda g: g.append(copy.deepcopy(g[2])), "two loops are named build"),
])
def test_a_graph_with_a_fault_is_refused(change, says):
    found = problems(changed(change))
    assert any(says in p for p in found), found


@pytest.mark.parametrize("change, says", [
    (lambda g: g.append("deliver"), "not a mapping"),
    (lambda g: g.append({"stage": "deliver", "fail": "x"}), "exactly one of"),
    (lambda g: g.append({}), "exactly one of"),
    (lambda g: g[3].pop("exhausted"), "needs both converged and exhausted"),
    (lambda g: g[2]["body"].append({"loop": "inner", "max": 2, "body": [], "until": {"filter": "passed"}}), "cannot be nested"),
    (lambda g: g[2].update(until={"filter": "passed", "collect": "new_commit"}), "until needs one stage and one signal"),
    (lambda g: g[2].update(colour="blue"), "loop has no setting colour"),
    (lambda g: g[2].update(body="implement"), "body must be a list"),
])
def test_a_graph_that_is_misshapen_does_not_parse(change, says):
    with pytest.raises(GraphError) as caught:
        graph.parse(changed(change))
    assert any(says in p for p in caught.value.problems), caught.value.problems


def test_the_until_stage_may_leave_its_other_signals_unhandled():
    raw = changed(lambda g: g[2]["body"][3].pop("stop_on"))
    assert problems(raw) == []   # not_passed and untestable both start the next iteration


def test_the_first_signal_and_the_listed_ones_go_on():
    spec = SPECS["implement"]
    assert spec.goes_on("done") and spec.goes_on("timeout") and spec.worker
    assert SPECS["collect"].goes_on("new_commit") and not SPECS["collect"].goes_on("no_commit")
    assert not SPECS["collect"].worker


@pytest.mark.parametrize("settings, says", [
    ({"max_turns": "many"}, "max_turns"), ({"max_turns": 0}, "max_turns"), ({"session": "sticky"}, "session"),
    ({"fresh_after": 0}, "fresh_after"), ({"program": "claude"}, "program"), ({"program": []}, "program"),
    ({"model": 5}, "model"),
])
def test_a_setting_with_a_wrong_value_is_a_problem(settings, says):
    assert any(says in p for p in setting_problems(StageNode("implement", settings)))


def test_good_settings_have_no_problems():
    good = {"model": "m", "max_turns": 60, "session": "fresh", "fresh_after": 2, "program": ["python3", "w.py"]}
    assert setting_problems(StageNode("implement", good)) == []


def test_a_choice_may_have_a_stuck_branch_and_without_one_has_none():
    raw = changed(lambda g: g[3].update(stuck=[{"fail": "worker_stuck"}]))
    assert graph.parse(raw)[3] == Choice("build", (StageNode("deliver", {}),), (Fail("attempts_exhausted"),),
                                         (Fail("worker_stuck"),))
    assert graph.parse(DEFAULT)[3].stuck is None and problems(raw) == []


def test_a_stuck_branch_that_is_not_a_list_does_not_parse_and_its_stages_are_checked():
    with pytest.raises(GraphError) as caught:
        graph.parse(changed(lambda g: g[3].update(stuck={"fail": "x"})))
    assert any("stuck must be a list" in p for p in caught.value.problems)
    found = problems(changed(lambda g: g[3].update(stuck=[{"stage": "polish"}])))
    assert any("[3].stuck[0]: unknown stage polish" in p for p in found), found
