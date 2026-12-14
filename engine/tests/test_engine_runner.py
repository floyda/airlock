import json

import pytest

from airlock_engine import graph, lanes
from airlock_engine.faults import Fault
from airlock_engine.runner import Runner
from airlock_engine.specs import SPECS
from airlock_engine.stages import Stage
from engine_helpers import git, FakeSandboxes, commits, make_context


def scripted(script: dict[str, list]) -> dict[str, Stage]:
    """Stages that do nothing but give the next thing in their list: a signal, (signal, output), or a fault."""
    def make(name: str) -> Stage:
        def run(ctx, node):
            step = script[name].pop(0)
            if isinstance(step, BaseException):
                raise step
            return step if isinstance(step, tuple) else (step, {})
        return Stage(run)
    return {name: make(name) for name in SPECS}


def round_(filter_signal="passed", cost=0.0):
    return {"implement": [("done", {"cost_usd": cost})], "collect": ["new_commit"], "validate": ["scored"],
            "filter": [filter_signal]}


def script(*rounds, **other) -> dict[str, list]:
    whole = {"intake": ["accepted"], "prepare": ["ready"], "implement": [], "collect": [], "validate": [], "filter": [],
             "deliver": ["delivered"]}
    for each in rounds:
        for name, steps in each.items():
            whole[name] += steps
    return whole | other


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture
def ctx(project, box):
    return make_context(project, sandboxes=box)


def go(ctx, steps, **settings):
    parsed = graph.parse(lanes.load(ctx.folder.parents[2] / "lanes.yaml").graphs["default"])
    return Runner(ctx, parsed, stages=scripted(steps), **settings).run()


def trail(ctx, kind="stage_finished") -> list[tuple]:
    return [(e.body["stage"], e.body["iteration"], e.body.get("signal") or e.body.get("response"))
            for e in ctx.ledger.events(ctx.run_id) if e.kind == kind]


def result(ctx) -> dict:
    return [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "graph_result"][-1]


def test_a_ticket_that_passes_first_time_goes_straight_through(ctx):
    assert go(ctx, script(round_())) == ("passed", "")
    assert trail(ctx) == [("intake", 0, "accepted"), ("prepare", 0, "ready"), ("implement", 1, "done"),
                          ("collect", 1, "new_commit"), ("validate", 1, "scored"), ("filter", 1, "passed"),
                          ("deliver", 0, "delivered")]
    kinds = [e.kind for e in ctx.ledger.events(ctx.run_id)]
    assert kinds[-2:] == ["graph_result", "run_closed"] and kinds.count("stage_started") == 7
    assert result(ctx) == {"result": "passed", "reason": "", "stopped_at": None, "code": "", "also_met": []}


def test_a_round_that_does_not_pass_is_followed_by_another(ctx):
    assert go(ctx, script(round_("not_passed"), round_())) == ("passed", "")
    assert [each for each in trail(ctx) if each[0] == "filter"] == [("filter", 1, "not_passed"), ("filter", 2, "passed")]
    assert trail(ctx)[-1] == ("deliver", 0, "delivered")


def test_the_loop_ends_at_its_max_and_the_ticket_fails_undelivered(ctx):
    steps = script(round_("not_passed"), round_("not_passed"), round_("not_passed"))
    assert go(ctx, steps) == ("failed", "attempts_exhausted")
    assert max(iteration for _, iteration, _ in trail(ctx)) == 3 and steps["deliver"] == ["delivered"]


def test_a_repeat_on_signal_ends_the_iteration_there(ctx):
    steps = script({"implement": ["done"], "collect": ["no_commit"]},
                   {"implement": ["done"], "collect": ["new_commit"], "validate": ["build_failed"]}, round_())
    assert go(ctx, steps) == ("passed", "")
    assert [(s, i) for s, i, _ in trail(ctx)][2:9] == [("implement", 1), ("collect", 1), ("implement", 2), ("collect", 2),
                                                        ("validate", 2), ("implement", 3), ("collect", 3)]


def test_a_worker_that_timed_out_still_has_its_work_collected(ctx):
    steps = script(round_())
    steps["implement"] = ["timeout"]
    assert go(ctx, steps) == ("passed", "")


def test_a_stop_on_signal_stops_the_run_and_says_where(ctx):
    steps = script(intake=[("refused", {"reason": "no hidden tests for AC-09"})])
    assert go(ctx, steps) == ("stopped", "intake gave refused: no hidden tests for AC-09")
    assert result(ctx)["stopped_at"] == {"stage": "intake", "iteration": 0} and trail(ctx) == [("intake", 0, "refused")]


def test_untestable_stops_the_run_for_a_person(ctx):
    steps = script(round_())
    steps["filter"] = [("untestable", {"untestable": ["AC-02"]})]
    assert go(ctx, steps)[0] == "stopped" and result(ctx)["stopped_at"] == {"stage": "filter", "iteration": 1}
    assert steps["deliver"] == ["delivered"]


def test_a_fault_with_retries_is_retried_that_many_times(ctx):
    lost = Fault("sandbox_failed", "sandbox was not ready")
    steps = script(round_())
    steps["validate"] = [lost, lost, "scored"]
    assert go(ctx, steps) == ("passed", "")
    assert trail(ctx, "fault") == [("validate", 1, "retry"), ("validate", 1, "retry")]
    again = make_context(ctx.folder.parents[2], sandboxes=ctx.services.sandboxes)
    steps = script(round_())
    steps["validate"] = [lost, lost, lost, "scored"]
    assert go(again, steps) == ("stopped", "sandbox_failed: sandbox was not ready")
    assert trail(again, "fault")[-1] == ("validate", 1, "stop") and result(again)["stopped_at"] is None


def test_a_lost_worker_restarts_the_iteration_with_a_fresh_one(ctx):
    steps = script(round_())
    steps["implement"] = ["done", "done"]
    steps["collect"] = [Fault("worker_lost", "phase Error"), "new_commit"]
    ctx.session = type("Session", (), {"close": lambda self: closed.append(1)})()
    closed: list[int] = []
    assert go(ctx, steps) == ("passed", "")
    assert [(s, i) for s, i, _ in trail(ctx)][2:5] == [("implement", 1), ("implement", 1), ("collect", 1)]
    assert trail(ctx, "fault") == [("collect", 1, "fresh_worker")] and closed == [1]


def test_fresh_worker_restarts_share_one_count_of_two(ctx):
    steps = script(round_())
    steps["implement"] = [Fault("worker_crashed", "no result"), "done", "done", "done"]
    steps["collect"] = [Fault("worker_lost", "gone"), Fault("worker_lost", "gone again")]
    assert go(ctx, steps) == ("stopped", "worker_lost: gone again")
    assert trail(ctx, "fault") == [("implement", 1, "fresh_worker"), ("collect", 1, "fresh_worker"), ("collect", 1, "stop")]


@pytest.mark.parametrize("kind", ["login_rejected", "usage_limit", "holdouts_faulty", "forge_unreachable",
                                  "secret_in_repo", "misconfigured", "something_new"])
def test_some_faults_stop_at_once(ctx, kind):
    steps = script(round_())
    steps["implement"] = [Fault(kind, "detail"), "done"]
    assert go(ctx, steps) == ("stopped", f"{kind}: detail")
    assert trail(ctx, "fault") == [("implement", 1, "stop")] and steps["implement"] == ["done"]


def test_the_dollar_budget_is_checked_before_each_worker_stage(ctx):
    steps = script(round_("not_passed", cost=1.5), round_("not_passed", cost=0.6), round_())
    assert go(ctx, steps) == ("failed", "budget_spent: ticket_usd")   # 2.10 of 2.00 spent before the third round
    assert [each for each in trail(ctx) if each[0] == "implement"] == [("implement", 1, "done"), ("implement", 2, "done")]
    assert trail(ctx, "fault") == [("implement", 3, "fail")]
    finished = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "stage_finished" and e.body["stage"] == "implement"]
    assert [each["cost_usd"] for each in finished] == [1.5, 0.6]


def test_money_spent_before_a_resume_counts(ctx):
    assert go(ctx, script(round_()), spent=2.0) == ("failed", "budget_spent: ticket_usd")


def test_stages_finished_before_a_resume_are_not_run_again(ctx):
    recorded = {("intake", 0): ("accepted", {"gate": ["AC-01"]}), ("prepare", 0): ("ready", {"clone": "/x"}),
                ("implement", 1): ("done", {}), ("collect", 1): ("new_commit", {"after": "abc"})}
    steps = script(round_())
    assert go(ctx, steps, recorded=recorded) == ("passed", "")
    assert trail(ctx) == [("validate", 1, "scored"), ("filter", 1, "passed"), ("deliver", 0, "delivered")]
    assert steps["intake"] == ["accepted"] and steps["implement"] == [("done", {"cost_usd": 0.0})]
    assert ctx.outputs[("prepare", 0)] == {"clone": "/x"} and ctx.signals[("collect", 1)] == "new_commit"


def test_the_result_is_recorded_before_clean_up_and_survives_a_clean_up_that_fails(ctx, box):
    ctx.event("sandbox_started", {"name": "airlock-test-0", "role": "test"})
    ctx.event("sandbox_started", {"name": "airlock-gone-1", "role": "build"})
    box.alive.add("airlock-test-0")
    assert go(ctx, script(round_())) == ("passed", "")
    assert box.deleted == ["airlock-test-0"]
    assert [e.body for e in ctx.ledger.events(ctx.run_id)][-1] == {"sandboxes_deleted": ["airlock-test-0"]}
    again = make_context(ctx.folder.parents[2], sandboxes=box)
    box.names = lambda: (_ for _ in ()).throw(RuntimeError("gateway down"))
    assert go(again, script(round_())) == ("passed", "")
    assert [e.kind for e in again.ledger.events(again.run_id)][-2:] == ["graph_result", "run_closed"]


def test_an_error_that_is_not_a_fault_leaves_the_run_open_and_the_worker_closed(ctx, box):
    steps = script(round_())
    steps["validate"] = [RuntimeError("a bug")]
    closed: list[int] = []
    ctx.session = type("Session", (), {"close": lambda self: closed.append(1)})()
    ctx.event("sandbox_started", {"name": "airlock-test-0", "role": "test"})
    box.alive.add("airlock-test-0")
    with pytest.raises(RuntimeError, match="a bug"):
        go(ctx, steps)
    kinds = [e.kind for e in ctx.ledger.events(ctx.run_id)]
    assert "graph_result" not in kinds and "run_closed" not in kinds and closed == [1]
    assert box.deleted == ["airlock-test-0"]   # swept, though no result or run_closed is recorded


def test_the_real_stages_repair_a_wrong_first_attempt(project, box):
    ctx = make_context(project, sandboxes=box)
    box.rounds += [commits("thing.py", "wrong", cost=0.10), commits("thing.py", "right", cost=0.16, message="m-2")]
    box.cards += [{"AC-01": "met", "AC-02": "not_met"}, {"AC-01": "met", "AC-02": "met"}]
    parsed = graph.parse(lanes.load(project / "lanes.yaml").graphs["default"])
    assert Runner(ctx, parsed).run() == ("passed", "")
    origin = project / "origin.git"
    assert git(origin, "log", "--format=%s", "ticket/T-001-1").splitlines() == ["add thing.py", "add thing.py", "skeleton"]
    assert git(origin, "show", "ticket/T-001-1:thing.py") == "right"
    (made,) = json.loads((origin / "airlock-pull-requests.json").read_text())
    assert made["title"] == "T-001: Write the thing" and "Iterations: 2." in made["body"] and "Cost: $0.16." in made["body"]
    assert box.alive == set() and len(box.opened) == 1 and "--resume" in box.commands[1]
    assert "not met" in box.commands[1][2] and "SCN-secret" not in box.commands[1][2]


def test_a_fault_from_given_is_recorded_and_answered_like_one_from_run(ctx):
    steps = script(round_())

    def refuses(ctx, node):
        raise Fault("misconfigured", "the lane names something that is not there")
    stages = scripted(steps)
    stages["implement"] = Stage(stages["implement"].run, refuses)
    parsed = graph.parse(lanes.load(ctx.folder.parents[2] / "lanes.yaml").graphs["default"])
    assert Runner(ctx, parsed, stages=stages).run() == ("stopped", "misconfigured: the lane names something that is not there")
    assert trail(ctx, "fault") == [("implement", 1, "stop")]
    assert "implement" not in [e.body["stage"] for e in ctx.ledger.events(ctx.run_id) if e.kind == "stage_started"]


def test_clean_up_attempts_every_sandbox_and_says_what_it_left(ctx, box):
    for name in ("airlock-a-0", "airlock-b-1", "airlock-c-2"):
        ctx.event("sandbox_started", {"name": name, "role": "test"})
        box.alive.add(name)
    real = box.delete

    def delete(name):
        if name == "airlock-a-0":
            raise RuntimeError("gateway down")
        real(name)
    box.delete = delete
    assert go(ctx, script(round_())) == ("passed", "")
    assert box.deleted == ["airlock-b-1", "airlock-c-2"]
    assert [e.body for e in ctx.ledger.events(ctx.run_id)][-1] == {
        "sandboxes_deleted": ["airlock-b-1", "airlock-c-2"], "sandboxes_left": ["airlock-a-0"]}


def test_clean_up_that_cannot_list_deletes_what_the_run_recorded_anyway(ctx, box):
    for name in ("airlock-a-0", "airlock-b-1"):
        ctx.event("sandbox_started", {"name": name, "role": "test"})
        box.alive.add(name)
    box.names = lambda: (_ for _ in ()).throw(RuntimeError("gateway down at secret-host"))
    real = box.delete

    def delete(name):
        if name == "airlock-a-0":
            raise RuntimeError("no")
        real(name)
    box.delete = delete
    assert go(ctx, script(round_())) == ("passed", "")
    assert [e.body for e in ctx.ledger.events(ctx.run_id)][-1] == {
        "sandboxes_deleted": ["airlock-b-1"], "sandboxes_left": ["airlock-a-0"], "list_failed": "RuntimeError"}


def test_clean_up_that_cannot_read_the_record_says_so_by_type_name_only(ctx, monkeypatch):
    real = ctx.ledger.events
    calls = []

    def events(run_id, after=0):
        calls.append(1)
        raise KeyError("secret detail")
    monkeypatch.setattr(ctx.ledger, "events", events)
    assert go(ctx, script(round_())) == ("passed", "")
    monkeypatch.setattr(ctx.ledger, "events", real)
    assert calls and [e.body for e in ctx.ledger.events(ctx.run_id)][-1] == {
        "sandboxes_deleted": [], "record_failed": "KeyError"}


def test_a_restarted_iteration_is_marked_before_its_first_stage(ctx):
    steps = script(round_())
    steps["implement"] = ["done", "done"]
    steps["collect"] = [Fault("worker_lost", "phase Error"), "new_commit"]
    assert go(ctx, steps) == ("passed", "")
    events = [e for e in ctx.ledger.events(ctx.run_id)]
    at_ = next(i for i, e in enumerate(events) if e.kind == "iteration_restarted")
    assert events[at_].body == {"iteration": 1, "reason": "worker_lost"}
    assert events[at_ - 1].kind == "fault" and events[at_ - 1].body["response"] == "fresh_worker"
    assert events[at_ + 1].kind == "stage_started" and events[at_ + 1].body["stage"] == "implement"


STUCK = {"choice": "build", "converged": [{"stage": "deliver"}], "exhausted": [{"fail": "attempts_exhausted"}],
         "stuck": [{"fail": "worker_stuck"}]}


def go_with(ctx, steps, choice=STUCK, most=None, **settings):
    raw = lanes.load(ctx.folder.parents[2] / "lanes.yaml").graphs["default"]
    loop = raw[2] | ({"max": most} if most else {})
    parsed = graph.parse(raw[:2] + [loop, choice])
    return Runner(ctx, parsed, stages=scripted(steps), **settings).run()


def nothing(refused=False):
    return {"implement": ["done"], "collect": [("no_commit", {"refused": "workflows"} if refused else {})]}


def iterations(ctx) -> int:
    return max(iteration for _, iteration, _ in trail(ctx))


def test_two_no_commits_running_end_the_loop_as_stuck_without_using_the_rest(ctx):
    steps = script(round_("not_passed"), nothing(), nothing(), round_())
    assert go_with(ctx, steps, most=4) == ("failed", "worker_stuck")
    assert iterations(ctx) == 3 and steps["filter"] == ["passed"]


def test_one_no_commit_sends_the_worker_round_again(ctx):
    steps = script(nothing(), round_())
    assert go_with(ctx, steps) == ("passed", "")


def test_a_commit_refused_for_changing_ci_workflows_does_not_count_as_a_plain_no_commit(ctx):
    steps = script(nothing(), nothing(refused=True), nothing())
    assert go_with(ctx, steps) == ("failed", "attempts_exhausted")
    steps = script(nothing(refused=True), nothing(), nothing())
    assert go_with(make_context(ctx.folder.parents[2], sandboxes=ctx.services.sandboxes), steps) == ("failed", "worker_stuck")


def test_a_graph_without_a_stuck_branch_takes_exhausted(ctx):
    steps = script(round_("not_passed"), nothing(), nothing())
    plain = {key: value for key, value in STUCK.items() if key != "stuck"}
    assert go_with(ctx, steps, plain, most=4) == ("failed", "attempts_exhausted")
    assert iterations(ctx) == 3


def test_a_resumed_run_counts_no_commits_from_before_the_resume(ctx):
    recorded = {("intake", 0): ("accepted", {}), ("prepare", 0): ("ready", {}),
                ("implement", 1): ("done", {}), ("collect", 1): ("no_commit", {})}
    steps = script(nothing(), round_())
    steps["intake"], steps["prepare"] = [], []
    assert go_with(ctx, steps, recorded=recorded) == ("failed", "worker_stuck")
    assert steps["filter"] == ["passed"]


HANDED = {"choice": "build", "converged": [{"stage": "deliver"}],
          "exhausted": [{"stage": "hand_back"}, {"fail": "attempts_exhausted"}],
          "stuck": [{"stage": "hand_back"}, {"fail": "worker_stuck"}]}


@pytest.mark.parametrize("rounds, ending, reason", [
    ((round_("not_passed"),) * 3, "exhausted", "attempts_exhausted"),
    ((nothing(), nothing()), "stuck", "worker_stuck"),
])
def test_a_run_that_did_not_pass_is_handed_back_and_still_fails_with_its_reason(ctx, rounds, ending, reason):
    steps = script(*rounds)
    seen = []
    stages = scripted(steps)
    stages["hand_back"] = Stage(lambda ctx, node: (seen.append(ctx.ending), ("handed_back", {"url": "u"}))[1])
    raw = lanes.load(ctx.folder.parents[2] / "lanes.yaml").graphs["default"]
    assert Runner(ctx, graph.parse(raw[:3] + [HANDED]), stages=stages).run() == ("failed", reason)
    assert seen == [ending] and trail(ctx)[-1] == ("hand_back", 0, "handed_back")


def test_a_no_commit_after_a_failed_build_is_one_plain_no_commit(ctx):
    failed = {"implement": ["done"], "collect": ["new_commit"], "validate": ["build_failed"]}
    steps = script(failed, nothing(), round_())
    assert go_with(ctx, steps) == ("passed", "")
    steps = script(failed, nothing(), nothing())
    again = make_context(ctx.folder.parents[2], sandboxes=ctx.services.sandboxes)
    assert go_with(again, steps, most=4) == ("failed", "worker_stuck")
    assert iterations(again) == 3


def _coded(ctx) -> dict:
    return {key: value for key, value in result(ctx).items() if key not in ("reason", "stopped_at", "result", "also_met")}


@pytest.mark.parametrize("change, expected", [
    ({}, {"code": ""}),
    ({"validate": [Fault("forge_unreachable", "/Users/someone/clone: refused")]}, {"code": "forge_unreachable"}),
    ({"implement": [Fault("over_budget", "$3.14 of $2.00", ended_by="budget")]}, {"code": "over_budget"}),
    ({"implement": [Fault("a_kind_never_listed", "detail")]}, {"code": "other"}),
    ({"intake": [("refused", {"reason": "no hidden tests for AC-09"})]},
     {"code": "stage_signal", "stage": "intake", "signal": "refused"}),
    ({"filter": ["not_passed"] * 3, "implement": ["done"] * 3, "collect": ["new_commit"] * 3,
      "validate": ["scored"] * 3}, {"code": "graph", "fail": "attempts_exhausted"}),
])
def test_graph_result_records_a_fixed_code_for_a_pass_a_fault_a_stage_signal_and_a_fail_node(ctx, change, expected):
    steps = script(round_())
    steps.update(change)
    go(ctx, steps)
    assert _coded(ctx) == expected


# pipelines: gate: the build loop ends on the pipeline stage.
def gate_go(ctx, steps):
    from engine_helpers import GATE
    parsed = graph.parse(__import__("yaml").safe_load(GATE)["graphs"]["default"])
    return Runner(ctx, parsed, stages=scripted(steps)).run()


def gate_round(filter_signal="passed", cost=0.0):
    return round_(filter_signal, cost)


def test_a_red_pipeline_uses_an_iteration_and_the_next_attempt_goes_through_the_hidden_tests_again(ctx):
    steps = script(gate_round(), gate_round(), pipeline=["failed", "passed"])
    assert gate_go(ctx, steps) == ("passed", "")
    assert [each for each in trail(ctx) if each[1] > 0] == [
        ("implement", 1, "done"), ("collect", 1, "new_commit"), ("validate", 1, "scored"), ("filter", 1, "passed"),
        ("pipeline", 1, "failed"),
        ("implement", 2, "done"), ("collect", 2, "new_commit"), ("validate", 2, "scored"), ("filter", 2, "passed"),
        ("pipeline", 2, "passed")]


def test_an_attempt_that_does_not_meet_every_criterion_runs_no_pipeline(ctx):
    steps = script(gate_round(filter_signal="not_passed"), gate_round(), pipeline=["passed"])
    assert gate_go(ctx, steps) == ("passed", "")
    assert ("pipeline", 1, "passed") not in trail(ctx) and ("pipeline", 2, "passed") in trail(ctx)


def test_red_pipelines_to_the_last_iteration_end_the_loop_exhausted(ctx):
    steps = script(*[gate_round() for _ in range(3)], pipeline=["failed"] * 3)
    assert gate_go(ctx, steps) == ("failed", "attempts_exhausted")
    assert [each for each in trail(ctx) if each[0] == "pipeline"] == [("pipeline", n, "failed") for n in (1, 2, 3)]


def test_after_a_red_pipeline_the_next_attempt_is_held_to_the_cost_limit_like_any_other(ctx):
    # The pipeline costs nothing itself: what this shows is that a red pipeline is an ordinary not-passed attempt,
    # after which the check before the next worker stage still applies.
    steps = script(gate_round(cost=2.50), gate_round(), pipeline=["failed", "passed"])
    assert gate_go(ctx, steps)[0] == "failed"
    # ticket_usd is 2.00: after an attempt that cost $2.50 and a red pipeline, no second worker is started.
    assert ("pipeline", 1, "failed") in trail(ctx) and ("implement", 2, "done") not in trail(ctx)
    assert [kind for _, _, kind in trail(ctx, "fault")] == ["fail"]
    assert [e.body["kind"] for e in ctx.ledger.events(ctx.run_id) if e.kind == "fault"] == ["budget_spent"]


def test_a_pipeline_unfinished_fault_stops_the_run_for_a_person(ctx):
    steps = script(gate_round(), pipeline=[Fault("pipeline_unfinished", "pipeline 9 did not finish within 30 minutes")])
    result_, reason = gate_go(ctx, steps)
    assert result_ == "stopped" and "pipeline_unfinished" in reason
