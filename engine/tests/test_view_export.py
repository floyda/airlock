"""view.export: a run's whole story for the replay page, and nothing that may not leave the host."""
import json

from airlock_engine import graph as graphs
from airlock_engine import view
from airlock_engine.ledger import Event, Run
from airlock_engine.watch import Action

RUN = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="sha256:00", created_at="2026-12-11T10:00:00+00:00")
GRAPH = graphs.parse([
    {"stage": "intake", "stop_on": ["refused"]}, {"stage": "prepare"},
    {"loop": "build", "max": "iterations", "until": {"pipeline": "passed"}, "body": [
        {"stage": "implement"}, {"stage": "collect", "repeat_on": ["no_commit"]},
        {"stage": "validate", "repeat_on": ["build_failed"]}, {"stage": "filter", "repeat_on": ["not_passed"]},
        {"stage": "pipeline"}]},
    {"choice": "build", "converged": [{"stage": "deliver"}], "exhausted": [{"stage": "hand_back"}, {"fail": "out_of_attempts"}]},
])
MARKERS = ("SCORECARD-MARKER", "BUILDLOG-MARKER", "HARNESS-MARKER", "FAULT-MARKER", "CHECKER-MARKER", "JOBLOG-MARKER",
           "REASON-MARKER", "REFUSED-MARKER", "SANDBOX-NAME-MARKER", "COMMIT-MARKER")


class Ledger:
    """Events as a run makes them, numbered and timed in order."""

    def __init__(self):
        self.events = []

    def add(self, kind, body):
        seq = len(self.events) + 1
        self.events.append(Event(seq, f"2026-12-11T10:{seq:02d}:00+00:00", kind, body))
        return seq


def finished(stage, iteration, signal, output=None, cost=0.0):
    return {"stage": stage, "iteration": iteration, "signal": signal, "duration_s": 60.0, "cost_usd": cost,
            "output": output or {}}


def verdicts(*failing):
    return {"verdicts": [{"id": f"AC-0{n + 1}", "verdict": "not met" if bad else "met", "failing": bad, "checks": 5,
                          "scenarios": ["SCORECARD-MARKER"]} for n, bad in enumerate(failing)],
            "failing_all": sum(failing), "holdouts_hash": "sha256:SCORECARD-MARKER",
            "scorecard": "/x/SCORECARD-MARKER.json"}


def worker_stage(led, iteration, cost):
    seq = led.add("stage_started", {"stage": "implement", "iteration": iteration, "mode": "fresh",
                                    "prompt_hash": "sha256:1", "trajectory": f"trajectory-{iteration}.jsonl"})
    led.add("sandbox_started", {"name": "airlock-SANDBOX-NAME-MARKER", "role": "worker"})
    led.add("stage_finished", finished("implement", iteration, "done", {"summary": "/x/summary.md", "turns": 3}, cost))
    return seq


def a_run_that_repairs_twice_and_meets_a_red_pipeline():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:00", "resumed": False,
                            "budgets": {"iterations": 6, "ticket_usd": 45.0, "stage_minutes": 30, "secret": "x"}})
    led.add("stage_started", {"stage": "intake", "iteration": 0})
    led.add("stage_finished", finished("intake", 0, "accepted"))
    led.add("stage_finished", finished("prepare", 0, "ready", {"clone": "/Users/someone/.airlock/clone.git",
                                                               "branch": "feature/T-001-1", "base_commit": "abc"}))
    workers = [worker_stage(led, 1, 1.4)]
    led.add("stage_finished", finished("collect", 1, "new_commit", {"after": "COMMIT-MARKER", "pushed": True}))
    led.add("sandbox_started", {"name": "SANDBOX-NAME-MARKER-build", "role": "build"})
    led.add("stage_finished", finished("validate", 1, "scored", {"build_log": "BUILDLOG-MARKER",
                                                                 "harness_log": "HARNESS-MARKER"}))
    led.add("stage_finished", finished("filter", 1, "not_passed", verdicts(0, 3, 0, 2)))
    workers.append(worker_stage(led, 2, 0.9))
    led.add("stage_finished", finished("filter", 2, "passed", verdicts(0, 0, 0, 0)))
    led.add("pipeline_started", {"iteration": 2, "commit": "COMMIT-MARKER", "pipeline": 1182})
    led.add("stage_finished", finished("pipeline", 2, "failed", {
        "pipeline": 1182, "url": "https://gitlab.example.com/g/p/-/pipelines/1182", "state": "failed",
        "commit": "COMMIT-MARKER", "jobs": [{"name": "lint", "stage": "check", "log": "JOBLOG-MARKER",
                                             "said": "JOBLOG-MARKER"}]}))
    led.add("fault", {"stage": "implement", "iteration": 3, "kind": "worker_crashed", "detail": "FAULT-MARKER at /x",
                      "response": "fresh_worker"})
    led.add("iteration_restarted", {"iteration": 3, "reason": "worker_crashed"})
    workers.append(worker_stage(led, 3, 0.5))
    led.add("repo_refused", {"reason": "REFUSED-MARKER changes CI"})
    led.add("stage_finished", finished("filter", 3, "passed", verdicts(0, 0, 0, 0)))
    led.add("stage_finished", finished("pipeline", 3, "passed", {
        "pipeline": 1185, "url": "https://gitlab.example.com/g/p/-/pipelines/1185", "state": "success"}))
    led.add("stage_finished", finished("deliver", 3, "delivered", {"url": "https://gitlab.example.com/g/p/-/merge_requests/4",
                                                                   "draft": False}))
    led.add("graph_result", {"result": "passed", "reason": "REASON-MARKER", "code": "", "stopped_at": None})
    led.add("run_closed", {"sandboxes_deleted": ["SANDBOX-NAME-MARKER"]})
    return led.events, workers


def sources(workers, **more):
    said = {seq: [Action("2026-12-11T10:00:30Z", "edit", f"src/step{n}.py")] for n, seq in enumerate(workers)}
    given = {"actions": lambda seq: said.get(seq, []), "summary": lambda seq: f"Summary {seq}.\nSecond line.",
             "vouched": lambda url: url.startswith("https://gitlab.example.com/"),
             "vouched_pull": lambda url: url.startswith("https://gitlab.example.com/g/p/-/merge_requests/"), **more}
    return view.Sources(**given)


def exported(events=None, workers=(), **kw):
    if events is None:
        events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    return view.export(RUN, events, title=kw.pop("title", "Quote one parcel"), body=kw.pop("body", "The body."),
                       forge="gitlab", graph=kw.pop("graph", GRAPH), sources=kw.pop("sources", sources(workers)))


def test_an_export_tells_a_run_that_repairs_twice_and_meets_a_red_pipeline():
    made = exported()
    assert made["schema"] == view.EXPORT_SCHEMA == 1 and made["source"] == "recorded"
    assert made["run"]["branch"] == "feature/T-001-1" and made["run"]["result"] == "passed"
    assert made["run"]["pull_request"] == {"url": "https://gitlab.example.com/g/p/-/merge_requests/4", "draft": False}
    tested = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "filter"]
    assert [each["failing_all"] for each in tested] == [5, 0, 0]
    assert tested[0]["verdicts"][1] == {"criterion": "AC-02", "met": False, "failing": 3, "checks": 5, "carried": False}
    red = next(each for each in made["items"] if each.get("stage") == "pipeline" and each["signal"] == "failed")
    assert red["pipeline"] == 1182 and red["jobs"] == [{"name": "lint", "stage": "check"}]
    assert red["url"] == "https://gitlab.example.com/g/p/-/pipelines/1182"
    assert [each["text"] for each in made["items"] if each["kind"] == "action"] == ["src/step0.py", "src/step1.py",
                                                                                   "src/step2.py"]
    assert made["totals"]["iterations"] == 3 and made["totals"]["rounds"] == 1
    assert made["totals"]["cost_usd"] == 2.8
    assert made["budgets"] == {"iterations": 6.0, "ticket_usd": 45.0, "hard_usd": None, "stage_minutes": 30.0,
                               "pipeline_minutes": None}


def test_every_item_holds_only_its_named_fields():
    made = exported()
    assert set(made) == view.EXPORT_FIELDS["export"]
    assert set(made["run"]) == view.EXPORT_FIELDS["run"] and set(made["totals"]) == view.EXPORT_FIELDS["totals"]
    assert set(made["limits"]) == view.EXPORT_FIELDS["limits"]
    for each in made["items"]:
        assert set(each) <= view.EXPORT_FIELDS[each["kind"]], each


def test_nothing_from_the_hidden_tests_logs_faults_or_sandboxes_is_in_an_export():
    text = json.dumps(exported())
    for marker in MARKERS:
        assert marker not in text, marker
    assert "/Users/someone" not in text and "secret" not in text


def test_the_graph_is_given_as_plain_names_with_the_pipeline_in_the_loop():
    made = exported()["graph"]
    assert made[0] == {"stage": "intake"} and made[2]["loop"] == "build" and made[2]["max"] == "iterations"
    assert [each["stage"] for each in made[2]["body"]][-1] == "pipeline"
    assert made[3]["exhausted"] == [{"stage": "hand_back"}, {"fail": "out_of_attempts"}]
    assert exported(graph=None)["graph"] is None


def test_a_pipeline_address_the_forge_does_not_vouch_for_is_left_out():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    made = exported(events, workers, sources=sources(workers, vouched=lambda url: False))
    assert all(each.get("url") is None for each in made["items"] if each["kind"] == "stage_finished")


def test_the_owner_s_text_and_the_worker_s_summary_are_kept_as_plain_lines():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    made = exported(events, workers, body="Line one\r\nLine\x1b[31m two three​")
    assert made["run"]["body"] == "Line one\nLine[31m two\nthree"
    summaries = [each["text"] for each in made["items"] if each["kind"] == "summary"]
    assert summaries == [f"Summary {seq}.\nSecond line." for seq in workers]


def test_feedback_starts_a_new_round_and_carries_the_owner_s_words():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    led = Ledger()
    led.events = list(events)
    led.add("feedback", {"round": 2, "file": "feedback-2.md", "hash": "sha256:1", "from_iteration": 4})
    led.add("run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:00", "resumed": True, "round": 2,
                            "budgets": {}})
    made = view.export(RUN, led.events, title="t", body="b", forge="gitlab", graph=GRAPH,
                       sources=view.Sources(feedback=lambda round_: f"Round {round_}: see section 4.3."))
    given = next(each for each in made["items"] if each["kind"] == "feedback")
    assert given["round"] == 2 and given["text"] == "Round 2: see section 4.3."
    assert made["totals"]["rounds"] == 2
    assert made["run"]["result"] is None   # the round after feedback has not ended


def test_a_run_ended_by_a_fault_gives_the_fault_s_kind_never_its_detail():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:00", "resumed": False})
    led.add("fault", {"stage": "implement", "iteration": 1, "kind": "over_budget", "detail": "FAULT-MARKER",
                      "response": "fail"})
    led.add("graph_result", {"result": "failed", "reason": "over_budget: FAULT-MARKER", "code": "over_budget"})
    made = exported(led.events)
    assert made["run"]["reason"] == "over_budget" and "FAULT-MARKER" not in json.dumps(made)


def test_a_fault_or_restart_of_a_kind_airlock_does_not_know_is_called_other():
    led = Ledger()
    led.add("fault", {"stage": "x", "iteration": 1, "kind": "made up words", "detail": "", "response": "stop"})
    led.add("iteration_restarted", {"iteration": 1, "reason": "FAULT-MARKER"})
    made = exported(led.events)
    assert [each["fault"] for each in made["items"]] == ["other", "other"]


def test_an_old_ledger_with_missing_or_odd_fields_still_exports_with_unknowns():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy"})
    led.add("stage_finished", {"stage": "prepare", "iteration": 0, "signal": "ready", "output": "not a dict"})
    led.add("stage_started", {"stage": "implement", "iteration": "one", "trajectory": "trajectory-3.jsonl"})
    led.add("stage_finished", {"stage": "filter", "iteration": 1, "signal": "not_passed",
                               "output": {"verdicts": "not a list", "failing_all": "many"}})
    led.add("stage_finished", {"stage": "deliver", "iteration": 1, "signal": "delivered",
                               "output": {"url": "javascript:alert(1)", "draft": "no"}})
    led.add("graph_result", {"result": "passed", "reason": "old free text REASON-MARKER"})
    made = exported(led.events, graph=None, sources=view.Sources())
    assert made["run"]["branch"] is None and made["run"]["reason"] == ""   # a pass has no reason, however old
    tested = next(each for each in made["items"] if each.get("stage") == "filter")
    assert tested["verdicts"] is None and tested["failing_all"] is None
    assert made["run"]["pull_request"] == {"url": None, "draft": None}
    assert "REASON-MARKER" not in json.dumps(made) and "javascript" not in json.dumps(made)
    assert made["budgets"]["iterations"] is None


def test_a_red_pipeline_is_an_attempt_for_notifications_too():
    facts = view.RunFacts(run_id="T-001-1", ticket="T-001", lane="toy", title="t")
    red = Event(5, "2026-12-11T10:00:00+00:00", "stage_finished", finished("pipeline", 2, "failed", {"pipeline": 1}))
    made = view.attempt(facts, red, [red])
    assert made["outcome"] == "pipeline_red" and made["criteria_met"] is None


def test_the_size_line_is_kept_as_one_short_plain_item():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    made = exported(events, workers, sources=sources(workers, size="This change adds 184 lines\x07 in 4 files."))
    assert [each["text"] for each in made["items"] if each["kind"] == "size"] == ["This change adds 184 lines in 4 files."]


def test_a_pull_request_address_the_forge_does_not_vouch_for_is_left_out():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    made = exported(events, workers, sources=sources(workers, vouched_pull=lambda url: False))
    assert made["run"]["pull_request"] == {"url": None, "draft": False}
    assert "merge_requests" not in json.dumps(made)


def test_an_agreement_run_never_reads_a_reader_s_actions_or_summary_whatever_it_is_given():
    led = Ledger()
    led.add("run_started", {"ticket": "chunk-01", "lane": "agree", "agree": {"readers": ["m-1", "m-2"]}})
    led.add("stage_started", {"stage": "read-1", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    led.add("stage_finished", {"stage": "read-1", "iteration": 1, "signal": "done",
                               "output": {"reader": 1, "cases": 8, "taken": 8, "missing": 0,
                                          "answers_dir": "ANSWERS-MARKER", "summary": "PATH-MARKER"}})
    led.add("stage_finished", {"stage": "compare", "iteration": 1, "signal": "not_agreed",
                               "output": {"cases": 8, "disagreed": 2, "undecided": 1, "report": "REPORT-MARKER"}})
    given = view.Sources(actions=lambda seq: [Action(None, "write", "answers/CASE-MARKER.json")],
                         summary=lambda seq: "ANSWER-MARKER")
    made = exported(led.events, sources=given)
    for marker in ("CASE-MARKER", "ANSWER-MARKER", "ANSWERS-MARKER", "PATH-MARKER", "REPORT-MARKER"):
        assert marker not in json.dumps(made)
    compared = made["items"][-1]
    assert made["run"]["readers"] == 2 and (compared["disagreed"], compared["undecided"]) == (2, 1)



def test_a_model_call_is_kept_as_its_stage_and_its_price_and_never_its_tokens_or_its_session():
    call = {"stage": "read-1", "iteration": 1, "session": "SESSION-MARKER", "message": "MESSAGE-MARKER",
            "model": "m-1", "input": 12345, "cache_read": 67890}
    led = Ledger()
    led.add("run_started", {"ticket": "chunk-01", "lane": "agree", "agree": {"readers": ["m-1"]}})
    led.add("stage_started", {"stage": "read-1", "iteration": 1})
    led.add("model_call", call)
    led.add("model_call", {**call, "stage": "compare"})
    made = exported(led.events)
    calls = [each for each in made["items"] if each["kind"] == "model_call"]
    assert calls == [{"kind": "model_call", "seq": 3, "at": led.events[2].at, "stage": "read-1", "iteration": 1,
                      "usd": calls[0]["usd"]}]
    assert calls[0]["usd"] > 0
    for marker in ("SESSION-MARKER", "MESSAGE-MARKER", "12345", "67890"):
        assert marker not in json.dumps(made)
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    events = events + [Event(len(events) + 1, events[-1].at, "model_call", {**call, "stage": "implement"})]
    (made,) = [each for each in exported(events, workers)["items"] if each["kind"] == "model_call"]
    assert made["stage"] == "implement" and set(made) == view.EXPORT_FIELDS["model_call"]


def test_the_model_calls_of_a_stage_at_work_are_priced_and_go_once_the_stage_has_ended():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy"})
    led.add("stage_started", {"stage": "implement", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    led.add("model_call", {"stage": "implement", "iteration": 1, "session": "SESSION-MARKER", "model": "claude-sonnet-5-5",
                           "input": 0, "cache_read": 0, "cache_write": 1_000_000})
    (at_work,) = view.working(led.events)
    assert (at_work["stage"], at_work["iteration"], at_work["started"]) == ("implement", 1, 2)
    ((when, usd),) = at_work["calls"]
    assert when == led.events[2].at and usd > 0 and "MARKER" not in json.dumps(at_work)
    led.add("stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "cost_usd": 1.0})
    assert view.working(led.events) == []


def test_a_limit_that_went_up_says_whose_it_was_how_far_and_who_raised_it():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy", "budgets": {"ticket_usd": 2.0, "auto_raise": True}})
    led.add("allowed", {"usd": 6.0, "from_usd": 2.0, "by": "auto_raise"})
    led.add("allowed", {"usd": 9.0, "from_usd": 6.0, "by": "NAME-MARKER", "why": "WHY-MARKER"})
    led.add("cap_raised", {"stage": "review", "iteration": 1, "from_usd": 0.5, "usd": 2.5})
    made = exported(led.events)
    raised = [(each["stage"], each["from_usd"], each["usd"], each["by"]) for each in made["items"]
              if each["kind"] == "limit_raised"]
    assert raised == [(None, 2.0, 6.0, "auto_raise"), (None, 6.0, 9.0, "owner"), ("review", 0.5, 2.5, "auto_raise")]
    assert made["limits"]["ticket_usd"] == 2.0 and made["budgets"]["ticket_usd"] == 9.0
    assert "MARKER" not in json.dumps(made)


def test_the_limits_of_an_export_are_its_lane_s_and_are_null_for_a_lane_not_known():
    from types import SimpleNamespace as Of
    lane = Of(quality=Of(review=Of(usd=0.75, whole_usd=1.5), size=Of(file_lines=800)), sabotage=Of(usd=0.4, sample=3),
              network=Of(wait_minutes=15, reruns=2), review=Of(max_added_lines=4000))
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    known = view.export(RUN, events, title="t", body="b", forge="gitlab", graph=GRAPH, sources=sources(workers),
                        lane=lane)["limits"]
    assert known["stages"] == {"review": 0.75, "review_whole": 1.5, "sabotage": 0.4}
    assert (known["tries"], known["wait_minutes"], known["reruns"]) == (3, 15, 2)
    assert (known["file_lines"], known["added_lines"]) == (800, 4000)
    unknown = exported()["limits"]
    assert set(unknown) == view.EXPORT_FIELDS["limits"] and unknown["stages"] == {} and unknown["tries"] is None


def test_each_attempt_is_judged_once_when_the_next_begins_or_the_run_ends():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy"})
    for iteration, failing in ((1, (0, 3)), (2, (0, 3)), (3, (0, 0))):
        if iteration == 2:   # its first worker crashed, so it began twice
            led.add("stage_started", {"stage": "implement", "iteration": 2})
            led.add("iteration_restarted", {"iteration": 2, "reason": "worker_crashed"})
        led.add("stage_started", {"stage": "implement", "iteration": iteration})
        led.add("stage_finished", finished("implement", iteration, "done"))
        led.add("stage_finished", finished("collect", iteration, "new_commit", {"after": str(iteration) * 40}))
        led.add("stage_finished", finished("validate", iteration, "scored"))
        led.add("stage_finished", finished("filter", iteration, "not_passed" if any(failing) else "passed", verdicts(*failing)))
    led.add("graph_result", {"result": "passed"})
    events, given = led.events, sources([])
    judged = [each for each in exported(events)["items"] if each["kind"] == "attempt_judged"]
    assert [(each["iteration"], each["further"], each["without"]) for each in judged] == [
        (1, True, 0), (2, False, 1), (3, True, 0)]
    assert all(set(each) == view.EXPORT_FIELDS["attempt_judged"] for each in judged)
    for cut in range(1, len(events)):
        assert [each for each in pieces(events, given, [cut, len(events)]) if each["kind"] == "attempt_judged"] == judged


def test_what_was_kept_of_a_worker_a_limit_stopped_is_one_of_airlock_s_own_lines():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy"})
    led.add("work_kept", {"stage": "implement", "iteration": 1, "commit": "a" * 40, "unfinished": "b" * 40})
    (kept,) = [each for each in exported(led.events)["items"] if each["kind"] == "work_kept"]
    assert set(kept) == view.EXPORT_FIELDS["work_kept"] and kept["text"] and "\n" not in kept["text"]


def pieces(events, given, cuts):
    """The items of a run read as it grows: each cut is how many events there are at that read."""
    seen, after = [], (0, -1)
    for cut in cuts:
        for place, item in view.items_after(events[:cut], given, after=after):
            seen.append(item)
            after = place
    return seen


def test_items_built_in_three_pieces_equal_one_export_of_the_whole_run_in_order_and_none_twice():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    given = sources(workers)
    whole = view.export(RUN, events, title="t", body="b", forge="gitlab", graph=GRAPH, sources=given)["items"]
    assert pieces(events, given, [6, 15, len(events)]) == whole
    assert pieces(events, given, [len(events)]) == whole


def test_items_after_a_whole_event_number_leave_out_everything_of_that_event_and_before():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    given = sources(workers)
    later = [item for _, item in view.items_after(events, given, after=workers[0])]
    assert later and all(item["seq"] > workers[0] for item in later)


def test_a_worker_stage_cut_in_the_middle_gives_its_actions_so_far_and_the_rest_next_time():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    said = []
    given = sources(workers, actions=lambda seq: list(said) if seq == workers[0] else [])
    cut = workers[0]   # the worker's stage has started and nothing after it is in the ledger yet
    said += [Action("2026-12-11T10:00:30Z", "bash", "ls"), Action("2026-12-11T10:00:31Z", "edit", "a.py")]
    first = view.items_after(events[:cut], given, after=(0, -1))
    assert [item["text"] for _, item in first if item["kind"] == "action"] == ["ls", "a.py"]
    said += [Action("2026-12-11T10:00:32Z", "edit", "b.py")]
    second = view.items_after(events[:cut + 2], given, after=first[-1][0])
    assert [item["text"] for _, item in second if item["kind"] == "action"] == ["b.py"]
    assert [item["kind"] for _, item in second] == ["action", "sandbox_started", "stage_finished", "summary"]


def test_what_the_worker_says_keeps_its_lines_in_an_export_and_every_action_s_text_is_capped():
    events, workers = a_run_that_repairs_twice_and_meets_a_red_pipeline()
    said = {workers[0]: [Action("2026-12-11T10:00:30Z", "says", "Found it.\n\nThe cap\x07 is 16." + " more" * 900),
                         Action("2026-12-11T10:00:31Z", "thinks", ""),
                         Action("2026-12-11T10:00:32Z", "bash", "cat <<'EOF'\n" + "z" * 900),
                         Action("2026-12-11T10:00:33Z", "done", "ok, 3 lines")]}
    made = exported(events, sources=sources(workers, actions=lambda seq: said.get(seq, [])))
    acts = [each for each in made["items"] if each["kind"] == "action"]
    assert acts[0]["tool"] == "says" and acts[0]["text"].startswith("Found it.\n\nThe cap is 16.")
    assert len(acts[0]["text"]) <= 2000 and acts[1] == {**acts[1], "tool": "thinks", "text": ""}
    assert acts[2]["text"].startswith("cat <<'EOF'\nzzz") and len(acts[2]["text"]) <= 400
    assert acts[3]["text"] == "ok, 3 lines" and set(acts[0]) == {"kind", "seq", "at", "stage", "iteration", "tool", "text"}


def a_github_gate_run_whose_lint_run_goes_red():
    led = Ledger()
    led.add("run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:00", "resumed": False})
    led.add("stage_finished", finished("filter", 1, "passed", verdicts(0)))
    led.add("stage_started", {"stage": "pipeline", "iteration": 1})
    led.add("pipeline_started", {"iteration": 1, "commit": "COMMIT-MARKER", "run": 11, "workflow": "lint\x1b[31m",
                                 "url": "https://github.com/o/r/actions/runs/11"})
    led.add("pipeline_started", {"iteration": 1, "commit": "COMMIT-MARKER", "run": 12, "workflow": "tests",
                                 "url": "https://elsewhere.example/o/r/actions/runs/12"})
    for run, state in ((11, "queued"), (12, "running"), (11, "running"), (11, "failed"), (12, "success"),
                       (12, "SOMETHING-GITHUB-SAID")):
        led.add("pipeline_state", {"iteration": 1, "commit": "COMMIT-MARKER", "run": run, "state": state})
    led.add("stage_finished", finished("pipeline", 1, "failed", {
        "runs": [11, 12], "urls": ["https://github.com/o/r/actions/runs/11", "https://github.com/o/r/actions/runs/12"],
        "red": ["https://github.com/o/r/actions/runs/11"], "commit": "COMMIT-MARKER", "state": "failed",
        "jobs": [{"name": "ruff", "stage": "lint", "step": "Run ruff check", "log": "JOBLOG-MARKER",
                  "said": "JOBLOG-MARKER"}]}))
    return led.events


def test_a_github_run_s_workflow_runs_reach_the_page_with_their_names_states_and_vouched_addresses():
    vouch = sources((), vouched=lambda url: url.startswith("https://github.com/o/r/actions/runs/"))
    made = exported(a_github_gate_run_whose_lint_run_goes_red(), sources=vouch)
    seen = [each for each in made["items"] if each["kind"] == "pipeline_started"]
    assert [(each["run"], each["workflow"], each["url"]) for each in seen] == [
        (11, "lint[31m", "https://github.com/o/r/actions/runs/11"), (12, "tests", None)]
    moved = [(each["run"], each["state"]) for each in made["items"] if each["kind"] == "pipeline_state"]
    assert moved == [(11, "queued"), (12, "running"), (11, "running"), (11, "failed"), (12, "success"), (12, None)]
    red = next(each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "pipeline")
    assert red["runs"] == [{"run": 11, "url": "https://github.com/o/r/actions/runs/11", "red": True},
                           {"run": 12, "url": "https://github.com/o/r/actions/runs/12", "red": False}]
    assert red["jobs"] == [{"name": "ruff", "stage": "lint", "step": "Run ruff check"}]
    text = json.dumps(made)
    assert "JOBLOG-MARKER" not in text and "COMMIT-MARKER" not in text and "SOMETHING-GITHUB-SAID" not in text
    for each in made["items"]:
        assert set(each) <= view.EXPORT_FIELDS[each["kind"]], each


def test_a_gitlab_pipeline_s_number_and_vouched_address_reach_the_page_as_soon_as_it_is_started():
    led = Ledger()
    led.add("pipeline_started", {"iteration": 2, "commit": "COMMIT-MARKER", "pipeline": 1182,
                                 "url": "https://gitlab.example.com/g/p/-/pipelines/1182"})
    led.add("pipeline_state", {"iteration": 2, "commit": "COMMIT-MARKER", "pipeline": 1182, "state": "queued"})
    made = exported(led.events)
    started = next(each for each in made["items"] if each["kind"] == "pipeline_started")
    assert (started["pipeline"], started["url"]) == (1182, "https://gitlab.example.com/g/p/-/pipelines/1182")
    assert next(each for each in made["items"] if each["kind"] == "pipeline_state")["state"] == "queued"
