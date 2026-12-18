"""A ticket is judged on the criteria earlier tickets delivered, too: the hidden tests as a regression suite
(airlock-lab design note 2026-12-16-airlock-carried-gate-design.md)."""
import json

from airlock_engine import carry, checks, crossing, lanes, report
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from engine_helpers import LANES, TICKET, make_context
from test_stages_host import card_with, run

MANIFEST = "project: thing\ncriteria: [AC-01, AC-02, AC-03, AC-04, AC-05]\nentry_points:\n  thing: bin/thing\n"


def tested(project, *criteria):
    (project / "holdouts" / "scenarios" / "fixture.yaml").write_text(
        f"id: runs\ncriteria: [{', '.join(criteria)}]\nsteps:\n  - run: thing\n    expect: {{exit: 0}}\n")


def manifest(project, extra=""):
    (project / "holdouts" / "airlock.yaml").write_text(MANIFEST + extra)


def ticket(project, ident, gate, header=""):
    (project / "tickets" / f"{ident}.md").write_text(
        TICKET.replace("id: T-001", f"id: {ident}").replace("gate: [AC-01, AC-02]", f"gate: [{', '.join(gate)}]" + header))


def earlier(project, ident, gate, result="passed", lane="toy"):
    """A run of an earlier ticket in the ledger, as the runner records one."""
    ledger = Ledger(project / ".airlock" / "ledger.db")
    run_id = ledger.new_run(ident, lane, "sha256:graph")
    ledger.add(run_id, "stage_finished", {"stage": "intake", "iteration": 0, "signal": "accepted",
                                          "output": {"id": ident, "gate": list(gate)}})
    ledger.add(run_id, "graph_result", {"result": result, "reason": ""})
    ledger.close()


def later(project, gate=("AC-04",), header=""):
    """The context of a run of T-009, a later ticket, on the toy lane, carrying what the toy lane delivered."""
    ticket(project, "T-001", gate, header)
    ctx = make_context(project)
    ctx.product = ("toy",)
    return ctx


def test_a_ticket_s_gate_carries_the_criteria_every_earlier_passed_ticket_of_the_lane_was_judged_on(project):
    manifest(project)
    tested(project, "AC-01", "AC-02", "AC-03", "AC-04", "AC-05")
    earlier(project, "T-000a", ["AC-01"])
    earlier(project, "T-000b", ["AC-02", "AC-03"])
    signal, output = run(later(project), "intake")
    assert signal == "accepted"
    assert output["gate"] == ["AC-01", "AC-02", "AC-03", "AC-04"]
    assert (output["own"], output["carried"], output["carried_from"]) == (["AC-04"], ["AC-01", "AC-02", "AC-03"],
                                                                         ["T-000a", "T-000b"])


def test_a_ticket_that_never_passed_carries_nothing_to_later_tickets(project):
    manifest(project)
    tested(project, "AC-01", "AC-02", "AC-03", "AC-04")
    earlier(project, "T-000a", ["AC-01"], result="failed")
    earlier(project, "T-000b", ["AC-02"], result="stopped")
    assert run(later(project), "intake")[1]["gate"] == ["AC-04"]


def test_what_is_carried_is_read_from_the_ledger_so_a_ticket_file_changed_after_it_passed_carries_what_it_was_judged_on(project):
    manifest(project)
    tested(project, "AC-01", "AC-02", "AC-03", "AC-04")
    earlier(project, "T-000", ["AC-01", "AC-02"])
    ticket(project, "T-000", ["AC-03"])   # rewritten after it passed; its run was judged on AC-01 and AC-02
    ctx = later(project)
    assert run(ctx, "intake")[1]["carried"] == ["AC-01", "AC-02"]


def test_a_lane_with_the_same_repo_and_hidden_tests_carries_the_other_lane_s_delivered_tickets(project):
    twin = LANES.replace("lanes:\n  toy:\n", "lanes:\n  twin:\n" + LANES.split("  toy:\n")[1].split("graphs:")[0] + "  toy:\n")
    (project / "lanes.yaml").write_text(twin)
    config = lanes.load(project / "lanes.yaml")
    assert set(carry.same_product(config, "toy")) == {"toy", "twin"}
    manifest(project)
    tested(project, "AC-01", "AC-04")
    earlier(project, "T-000", ["AC-01"], lane="twin")
    ctx = later(project)
    ctx.product = carry.same_product(config, "toy")
    assert run(ctx, "intake")[1]["gate"] == ["AC-01", "AC-04"]


def test_a_lane_with_other_hidden_tests_carries_nothing_from_this_one(project):
    other = LANES.replace("lanes:\n  toy:\n", "lanes:\n  other:\n" + LANES.split("  toy:\n")[1].split("graphs:")[0]
                          .replace("holdouts:   holdouts", "holdouts:   elsewhere") + "  toy:\n")
    (project / "lanes.yaml").write_text(other)
    (project / "elsewhere").mkdir()
    assert carry.same_product(lanes.load(project / "lanes.yaml"), "toy") == ("toy",)


def test_an_id_both_carried_and_in_the_ticket_s_own_gate_is_judged_once(project):
    manifest(project)
    tested(project, "AC-01", "AC-02")
    earlier(project, "T-000", ["AC-01", "AC-02"])
    output = run(later(project, gate=("AC-02",)), "intake")[1]
    assert (output["gate"], output["carried"]) == (["AC-01", "AC-02"], ["AC-01"])


def test_with_carry_set_to_false_a_ticket_is_judged_on_its_own_gate_only(project):
    (project / "lanes.yaml").write_text(LANES.replace("    graph:      default", "    carry:      false\n    graph:      default"))
    manifest(project)
    tested(project, "AC-01", "AC-04")
    earlier(project, "T-000", ["AC-01"])
    config = lanes.load(project / "lanes.yaml")
    assert config.lanes["toy"].carry is False
    ctx = later(project)
    ctx.product = ()   # what control gives a lane with carry: false
    assert run(ctx, "intake")[1]["gate"] == ["AC-04"]
    assert any("carry is false" in each for each in checks.notes(project / "lanes.yaml", actions=lambda name: None))


def test_a_ticket_s_leave_out_takes_those_criteria_out_of_its_run_and_the_next_ticket_carries_them_again(project):
    manifest(project)
    tested(project, "AC-01", "AC-02", "AC-04", "AC-05")
    earlier(project, "T-000", ["AC-01", "AC-02"])
    output = run(later(project, header="\nleave_out: [AC-02]\nbecause: the rewrite breaks it for one step"), "intake")[1]
    assert (output["gate"], output["left_out"], output["because"]) == (
        ["AC-01", "AC-04"], ["AC-02"], "the rewrite breaks it for one step")
    earlier(project, "T-001", output["gate"])   # T-001 passes on what it was judged on
    ticket(project, "T-002", ["AC-05"])
    ctx = make_context(project)
    ctx.ticket_path, ctx.product = project / "tickets" / "T-002.md", ("toy",)
    assert run(ctx, "intake")[1]["gate"] == ["AC-01", "AC-02", "AC-04", "AC-05"]


def test_a_leave_out_without_a_because_is_refused(project):
    manifest(project)
    signal, output = run(later(project, header="\nleave_out: [AC-02]"), "intake")
    assert (signal, output) == ("refused", {"reason": "leave_out needs a because: one line saying why"})


def test_a_retired_criterion_is_never_carried_and_never_judged(project):
    manifest(project, "retired: [AC-02]\n")
    tested(project, "AC-01", "AC-04")
    earlier(project, "T-000", ["AC-01", "AC-02"])
    assert run(later(project), "intake")[1]["gate"] == ["AC-01", "AC-04"]


def test_a_next_ticket_that_names_a_retired_criterion_in_its_own_gate_is_refused_at_intake(project):
    manifest(project, "retired: [AC-02]\n")
    tested(project, "AC-01", "AC-04")
    signal, output = run(later(project, gate=("AC-02", "AC-04")), "intake")
    assert signal == "refused" and output["reason"].startswith("the gate names AC-02, which the hidden tests list as retired")


def test_check_accepts_an_old_ticket_that_names_a_retired_criterion(project):
    manifest(project, "retired: [AC-03]\n")
    tested(project, "AC-01", "AC-02", "AC-04", "AC-05")
    ticket(project, "T-000", ["AC-03"])
    assert not [each for each in checks.problems(project / "lanes.yaml", ask_meter=False) if "AC-03" in each]


def test_check_refuses_a_retired_criterion_that_still_has_scenarios(project):
    manifest(project, "retired: [AC-03]\n")
    tested(project, "AC-01", "AC-02", "AC-03", "AC-04", "AC-05")
    assert "lane toy: AC-03 is retired but has hidden tests; take them out, or take it off the list" in \
        checks.problems(project / "lanes.yaml", ask_meter=False)


def test_check_refuses_a_criterion_that_has_no_written_scenario_and_is_neither_retired_nor_judged_by_a_person(project):
    manifest(project, "retired: [AC-05]\nby_person: [AC-04]\n")
    tested(project, "AC-01", "AC-02")
    found = checks.problems(project / "lanes.yaml", ask_meter=False)
    assert "lane toy: AC-03 has no hidden tests; write some, or list it under by_person or retired in the hidden " \
           "tests' manifest" in found
    assert not [each for each in found if "AC-04" in each or "AC-05" in each]


def test_a_ticket_run_refuses_to_start_while_a_criterion_of_its_lane_has_no_hidden_tests(project):
    from airlock_engine import control
    manifest(project)
    tested(project, "AC-01", "AC-02")
    config = lanes.load(project / "lanes.yaml")
    try:
        control._one_spec(config, "toy")
    except control.CannotStart as stop:
        assert stop.code == "lane_file" and any("AC-03 has no hidden tests" in each for each in stop.problems)
    else:
        raise AssertionError("the run started")


def test_with_generators_in_the_manifest_a_criterion_with_no_written_scenario_is_a_note_from_check(project):
    manifest(project, "generators: [generators/more]\n")
    tested(project, "AC-01", "AC-02")
    assert not [each for each in checks.coverage_problems(lanes.load(project / "lanes.yaml")) if "no hidden tests" in each]
    assert "lane toy: AC-03, AC-04, AC-05 have no written hidden test; a generator may give some: " \
           "`airlock-harness validate` says" in checks.notes(project / "lanes.yaml", actions=lambda name: None)


def test_a_criterion_judged_by_a_person_is_never_carried_and_is_refused_in_a_ticket_s_own_gate(project):
    manifest(project, "by_person: [AC-02]\n")
    tested(project, "AC-01", "AC-03", "AC-04", "AC-05")
    earlier(project, "T-000", ["AC-01", "AC-02"])
    assert run(later(project), "intake")[1]["gate"] == ["AC-01", "AC-04"]
    signal, output = run(later(project, gate=("AC-02",)), "intake")
    assert signal == "refused" and "which a person judges (by_person)" in output["reason"]
    ticket(project, "T-001", ["AC-02"])
    assert "T-001.md: gate names AC-02, which a person judges (by_person); the hidden tests cannot judge it" in \
        checks.problems(project / "lanes.yaml", ask_meter=False)


def test_intake_refuses_a_gate_criterion_with_no_hidden_tests_before_any_worker_starts(project):
    manifest(project)
    tested(project, "AC-01")
    signal, output = run(later(project, gate=("AC-02",)), "intake")
    assert (signal, output) == ("refused", {"reason": "no hidden tests for AC-02; write some, or list them under "
                                                      "by_person or retired"})


def test_a_carried_criterion_with_no_hidden_tests_stops_the_ticket_at_intake_before_any_worker_starts(project):
    manifest(project)
    tested(project, "AC-04")
    earlier(project, "T-000", ["AC-01"])
    signal, output = run(later(project), "intake")
    assert (signal, output) == ("refused", {"reason": "AC-01 was delivered by an earlier ticket and now has no hidden "
                                                      "tests; write some, or list them under by_person or retired"})


def test_a_carried_criterion_gone_from_the_manifest_is_refused_with_words_saying_to_retire_it(project):
    manifest(project)
    tested(project, "AC-04")
    earlier(project, "T-000", ["AC-09"])
    signal, output = run(later(project), "intake")
    assert signal == "refused" and output["reason"] == ("AC-09 was delivered by an earlier ticket and no longer in the "
                                                        "hidden tests' manifest; list it under retired")


def test_a_worker_is_told_which_gate_criteria_were_met_by_earlier_work_in_fixed_words_and_nothing_else_new(project, tmp_path):
    manifest(project)
    tested(project, "AC-01", "AC-04")
    earlier(project, "T-000", ["AC-01"])
    ctx = later(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-04": "met"},
              [{"id": "SCN-a", "criteria": ["AC-01"], "result": "fail"},
               {"id": "SCN-b", "criteria": ["AC-04"], "result": "pass"}])
    signal, output = run(ctx, "filter", iteration=1)
    assert signal == "not_passed"
    said = crossing._said(crossing.from_filter(output))
    assert said.splitlines()[:2] == ["- AC-01: not met (1 of 1 check fails). Met by earlier work: keep it met.",
                                     "- AC-04: met"]
    assert "SCN" not in said and "T-000" not in said


def test_a_carried_mark_that_is_not_exactly_true_adds_nothing(project):
    output = {"verdicts": [{"id": "AC-01", "verdict": "met", "carried": "yes"}]}
    assert crossing._said(crossing.from_filter(output)) == "- AC-01: met\n"


def test_a_carried_criterion_s_id_is_refused_in_a_commit_under_criteria_true(project):
    from airlock_engine import words
    manifest(project)
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    lane = lane.model_copy(update={"footprint": lanes.Footprint(criteria=True)})
    matcher = words.for_lane(lane, ["AC-01", "AC-04"])   # the gate intake gives, carried criteria in it
    assert matcher.first("# AC-01 done") == "AC-01"


def test_the_report_says_how_many_criteria_a_run_was_judged_on_how_many_were_carried_and_from_which_tickets():
    events = [_started("intake"), _event("stage_finished", {"stage": "intake", "signal": "accepted", "output": {
        "gate": ["AC-01", "AC-02", "AC-04"], "own": ["AC-04"], "carried": ["AC-01", "AC-02"],
        "carried_from": ["T-001", "T-003"], "left_out": ["AC-03"], "because": "rewritten next"}})]
    assert report.gate_lines(summarise(events)) == [
        "Judged on 3 criteria: 1 its own, 2 carried from T-001 to T-003 (left out: AC-03, because rewritten next)."]


def test_a_run_that_broke_a_carried_criterion_does_not_pass_and_its_report_marks_the_criterion_as_carried(project, tmp_path):
    manifest(project)
    tested(project, "AC-01", "AC-04")
    earlier(project, "T-000", ["AC-01"])
    ctx = later(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-04": "met"},
              [{"id": "SCN-a", "criteria": ["AC-01"], "result": "fail"},
               {"id": "SCN-b", "criteria": ["AC-04"], "result": "pass"}])
    signal, output = run(ctx, "filter", iteration=1)
    assert signal == "not_passed"
    events = [_started("intake"),
              _event("stage_finished", {"stage": "intake", "signal": "accepted", "output": ctx.out("intake")}),
              _started("filter"), _event("stage_finished", {"stage": "filter", "signal": signal, "output": output}),
              _event("graph_result", {"result": "failed", "reason": ""})]
    assert "Not met, though earlier tickets delivered it: AC-01." in report.gate_lines(summarise(events))


def test_also_met_lists_no_carried_criterion(project, tmp_path):
    from airlock_engine.stages.filter import also_met
    card = tmp_path / "card.json"
    card.write_text(json.dumps({"scenarios": [{"criteria": ["AC-01"], "result": "pass"},
                                              {"criteria": ["AC-05"], "result": "pass"}]}))
    assert also_met(str(card), ["AC-01", "AC-04"]) == ["AC-05"]


def test_a_passed_run_s_report_lists_the_criteria_for_a_person_to_judge():
    events = [_event("graph_result", {"result": "passed", "reason": "", "also_met": [], "by_person": ["AC-24", "AC-25"]})]
    assert report.gate_lines(summarise(events)) == ["For a person to judge: AC-24, AC-25."]


def test_a_plain_merge_request_body_counts_carried_criteria_and_names_none():
    from airlock_engine.stages import deliver
    verdicts = crossing.Verdicts((("AC-01", "met"), ("AC-04", "met")), carried=(True, False))
    assert deliver.acceptance(verdicts) == "Acceptance: passed (2 of 2)."


def test_check_says_what_the_next_ticket_of_each_ticket_lane_would_carry(project):
    manifest(project)
    tested(project, "AC-01", "AC-02", "AC-03", "AC-04", "AC-05")
    earlier(project, "T-000", ["AC-01", "AC-02"])
    ticket(project, "T-001", ["AC-04"])
    assert "lane toy: the next ticket (T-001) carries 2 criteria from 1 delivered ticket" in \
        checks.notes(project / "lanes.yaml", actions=lambda name: None)


def _event(kind, body):
    from airlock_engine.ledger import Event
    return Event(1, "2026-12-18T20:00:00+00:00", kind, body)


def _started(stage):
    return _event("stage_started", {"stage": stage, "iteration": 0})


def test_the_dashboard_is_given_the_carried_criteria_and_where_they_came_from_and_never_the_owner_s_reason():
    from airlock_engine import view
    from airlock_engine.ledger import Event, Run
    events = [Event(1, "2026-12-18T20:00:00+00:00", "run_started", {"ticket": "T-004", "lane": "toy"}),
              Event(2, "2026-12-18T20:00:01+00:00", "stage_started", {"stage": "intake", "iteration": 0}),
              Event(3, "2026-12-18T20:00:02+00:00", "stage_finished", {
                  "stage": "intake", "iteration": 0, "signal": "accepted", "output": {
                      "gate": ["AC-01", "AC-04"], "own": ["AC-04"], "carried": ["AC-01"], "carried_from": ["T-001"],
                      "left_out": ["AC-02"], "because": "a private reason"}}),
              Event(4, "2026-12-18T20:05:00+00:00", "graph_result",
                    {"result": "passed", "reason": "", "also_met": [], "by_person": ["AC-24"]})]
    made = view.export(Run("T-004-1", "T-004", "toy", "sha256:abc", "2026-12-18T20:00:00+00:00"), events,
                       title=None, body=None, forge=None, graph=None)
    assert (made["run"]["carried"], made["run"]["carried_from"], made["run"]["left_out"], made["run"]["by_person"]) == (
        ["AC-01"], ["T-001"], ["AC-02"], ["AC-24"])
    assert "a private reason" not in json.dumps(made)
