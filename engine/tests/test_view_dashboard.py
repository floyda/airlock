"""view.export: what the dashboard needs to tell runs of each kind apart and to show the checks added since 0.4.0,
and nothing a case, a diff or a saboteur said."""
import json

from airlock_engine import view
from airlock_engine.ledger import Run

from test_view_export import Ledger, a_run_that_repairs_twice_and_meets_a_red_pipeline, exported, finished


def kind_of(ticket, agree=False):
    led = Ledger()
    led.add("run_started", {"ticket": ticket, "lane": "l", **({"agree": {"readers": ["m-1", "m-2"]}} if agree else {})})
    run = Run(run_id=f"{ticket}-1", ticket=ticket, lane="l", graph_hash="sha256:00",
              created_at="2026-12-11T10:00:00+00:00")
    return view.export(run, led.events, title=None, body=None, forge="gitlab", graph=None,
                       sources=view.Sources())["run"]["kind"]


def test_every_kind_of_run_is_named_in_the_words_the_dashboard_s_key_explains():
    assert kind_of("T-001") == "ticket"
    assert kind_of("chunk-01", agree=True) == "agreement"
    assert kind_of("pool", agree=True) == "pool"
    assert kind_of("case-writer", agree=True) == "case writer"
    assert [kind_of(each) for each in ("judge", "stubs", "verdict")] == ["judge", "stubs", "verdict"]


def test_a_checker_and_a_saboteur_sandbox_keep_their_role_and_an_unknown_role_is_left_out():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy"})
    for role in ("checker", "saboteur", "SOMETHING-ELSE"):
        led.add("sandbox_started", {"name": "SANDBOX-NAME-MARKER", "role": role})
    made = exported(led.events)
    roles = [each["role"] for each in made["items"] if each["kind"] == "sandbox_started"]
    assert roles == ["checker", "saboteur", None] and "SANDBOX-NAME-MARKER" not in json.dumps(made)


def test_a_pool_s_comparison_gives_each_chunk_s_counts_by_name_and_never_a_case():
    led = Ledger()
    led.add("run_started", {"ticket": "pool", "lane": "agree", "agree": {"readers": ["m-1", "m-2"]}})
    led.add("stage_finished", {"stage": "recheck-2", "iteration": 1, "signal": "touched",
                               "output": {"cases": 40, "touched": 3, "carried": 37, "chunk": "chunk-02",
                                          "sampled_file": "CASE-MARKER"}})
    led.add("stage_finished", {"stage": "compare", "iteration": 1, "signal": "split", "output": {
        "cases": 80, "disagreed": 2, "undecided": 0, "sampled": 4, "differed": 0, "relooked": 2, "split_again": 1,
        "report": "REPORT-MARKER", "chunks": {
            "chunk-01": {"signal": "agreed", "cases": 40, "disagreed": 0, "undecided": 0, "held_answers": "CASE-MARKER"},
            "chunk-02": {"signal": "split", "cases": 40, "disagreed": 2, "undecided": 0, "relooked": 2,
                         "split_again": 1},
            "../CASE-MARKER": {"signal": "agreed"}}}})
    made = exported(led.events)
    checked, compared = [each for each in made["items"] if each["kind"] == "stage_finished"]
    assert checked["chunk"] == "chunk-02" and (checked["touched"], checked["carried"]) == (3, 37)
    assert (compared["sampled"], compared["differed"], compared["relooked"], compared["split_again"]) == (4, 0, 2, 1)
    assert sorted(compared["chunks"]) == ["chunk-01", "chunk-02"]
    assert compared["chunks"]["chunk-02"] == {"signal": "split", "cases": 40, "disagreed": 2, "undecided": 0,
                                             "relooked": 2, "split_again": 1}
    assert "CASE-MARKER" not in json.dumps(made) and "REPORT-MARKER" not in json.dumps(made)


def test_the_saboteur_s_tries_reach_the_page_as_counts_and_never_its_diff():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    led = Ledger()
    led.events = list(events[:-2])
    led.add("stage_finished", finished("sabotage", 3, "done", {"seed": 7, "caught": 1, "escaped": 1, "void": 1, "tried": [
        {"id": "AC-01", "result": "caught", "failing": 3, "checks": 5, "cost_usd": 0.2},
        {"id": "AC-02", "result": "escaped", "failing": 0, "checks": 4, "diff": "DIFF-MARKER", "cost_usd": 0.2},
        {"id": "AC-03", "result": "void", "reason": "no_commit", "said": "SAID-MARKER"}]}))
    made = exported(led.events, workers)
    tried = next(each for each in made["items"] if each.get("stage") == "sabotage")["tried"]
    assert tried == [{"criterion": "AC-01", "result": "caught", "failing": 3, "checks": 5, "reason": None},
                     {"criterion": "AC-02", "result": "escaped", "failing": 0, "checks": 4, "reason": None},
                     {"criterion": "AC-03", "result": "void", "failing": None, "checks": None, "reason": "no_commit"}]
    assert "DIFF-MARKER" not in json.dumps(made) and "SAID-MARKER" not in json.dumps(made)


def test_criteria_the_stubs_did_not_prove_and_chunks_whose_carried_tests_alone_failed_are_named():
    led = Ledger()
    led.add("run_started", {"ticket": "T-002", "lane": "toy"})
    led.add("stubs_record", {"proved": ["AC-01"], "hash": "sha256:1"})
    led.add("stage_finished", finished("intake", 0, "accepted", {"gate": ["AC-01", "AC-02"], "own": ["AC-02"],
                                                                 "carried": ["AC-01"]}))
    led.add("carried_suspect", {"chunks": {"chunk-03": 2, "../x": 1, "chunk-04": "many"}})
    made = exported(led.events)
    assert made["run"]["unproved"] == ["AC-02"] and made["run"]["suspect"] == {"chunk-03": 2}


def test_a_run_with_no_stubs_record_or_suspect_chunks_names_neither():
    made = exported()
    assert made["run"]["unproved"] is None and made["run"]["suspect"] is None and made["run"]["kind"] == "ticket"
