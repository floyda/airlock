"""The pipeline stage (pipelines: gate), against GitLab faked: what it starts, how it waits, what it gives."""
import dataclasses
from pathlib import Path

import pytest

from airlock_engine import forge, gitio, lanes
from airlock_engine.faults import Fault
from airlock_engine.forge import Job
from engine_helpers import FakeSandboxes, FakeSession, make_context
from test_stages_host import run

URL = "https://gitlab.com/g/p/-/pipelines/%d"


class Lab(forge.Local):
    """The local forge, with GitLab's pipeline calls scripted. Each answer is a value, or an exception to raise."""

    def __init__(self, states=(), *, start=9, jobs=(), traces=None):
        super().__init__(sleep=lambda seconds: None)
        self.states, self.start, self.jobs, self.traces = list(states), start, list(jobs), traces or {}
        self.calls: list[tuple] = []

    @staticmethod
    def _give(answer):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def start_gate_pipeline(self, name, branch, commit):
        self.calls.append(("start", branch, commit))
        answer = self._give(self.start)
        if isinstance(self.start, list):
            answer = self._give(self.start.pop(0))
        return answer if isinstance(answer, forge.Gated) else forge.Gated(answer, "branch")

    def pipeline_state(self, name, number):
        self.calls.append(("state", number))
        return self._give(self.states.pop(0))

    def failed_jobs(self, name, number):
        self.calls.append(("jobs", number))
        return self.jobs

    def job_trace(self, name, job, max_bytes):
        self.calls.append(("trace", job))
        data = self._give(self.traces[job])
        return data[-max_bytes:], len(data) <= max_bytes

    def pipeline_url(self, name, number):
        return URL % number


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def gated(project, tmp_path, lab, *, credential=True, **budgets):
    """A run of the toy lane as a gate lane, prepared, with the scripted GitLab and a clock that sleeps at once."""
    box = FakeSandboxes(tmp_path / "sandboxes")
    box.secret = "glpat-SECRETSECRET"
    ctx = make_context(project, sandboxes=box)
    clock = Clock()
    ctx.services = dataclasses.replace(ctx.services, forge=lab, sleep=clock.sleep, clock=clock)
    run(ctx, "intake")
    run(ctx, "prepare")
    lane = ctx.lane
    held = lanes.Credential(kind="api_key", file=tmp_path / "never-read") if credential else None
    ctx.lane = lane.model_copy(update={"repo": lane.repo.model_copy(update={"pipelines": "gate"}), "credential": held,
                                       "budgets": lane.budgets.model_copy(update=budgets)})
    for iteration in (1, 2):
        ctx.signals[("filter", iteration)] = "passed"
    return ctx, clock


def tip(ctx) -> str:
    return gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1")


def started(ctx) -> list[dict]:
    return [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "pipeline_started"]


def faulted(ctx, iteration=1) -> Fault:
    with pytest.raises(Fault) as caught:
        run(ctx, "pipeline", iteration)
    return caught.value


def test_a_green_pipeline_passes_with_its_address_and_the_branch_tip_it_ran_for(project, tmp_path):
    lab = Lab(["running", "running", "success"])
    ctx, clock = gated(project, tmp_path, lab)
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "passed"
    assert output == {"pipeline": 9, "kind": "branch", "url": URL % 9, "commit": tip(ctx), "state": "success"}
    assert lab.calls[0] == ("start", "ticket/T-001-1", tip(ctx)) and clock.slept == [30, 30]
    assert started(ctx) == [{"iteration": 1, "commit": tip(ctx), "pipeline": 9, "kind": "branch",
                                                  "url": URL % 9}]


def test_each_change_of_the_pipeline_s_state_is_recorded_once_as_it_is_seen(project, tmp_path):
    lab = Lab(["queued", "queued", "running", "running", "success"])
    ctx, _ = gated(project, tmp_path, lab)
    run(ctx, "pipeline", 1)
    moved = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "pipeline_state"]
    assert [(each["pipeline"], each["state"]) for each in moved] == [(9, "queued"), (9, "running"), (9, "success")]
    assert {each["commit"] for each in moved} == {tip(ctx)} and {each["iteration"] for each in moved} == {1}


def test_a_red_pipeline_fails_the_attempt_and_names_each_failed_job_with_its_log_tail(project, tmp_path):
    lab = Lab(["failed"], jobs=[Job(30, "lint", "check"), Job(31, "test", "test")],
              traces={30: b"src/a.py:3: E501\n", 31: b"1 failed\n"})
    ctx, _ = gated(project, tmp_path, lab)
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "failed" and output["state"] == "failed" and output["url"] == URL % 9
    assert output["jobs"] == [{"name": "lint", "stage": "check", "log": "src/a.py:3: E501\n", "said": "whole"},
                              {"name": "test", "stage": "test", "log": "1 failed\n", "said": "whole"}]


def test_only_the_failed_jobs_gitlab_lists_are_read_and_no_other_call_is_made(project, tmp_path):
    lab = Lab(["failed"], jobs=[Job(30, "lint", "check")], traces={30: b"x\n", 31: b"PASSED JOB\n"})
    ctx, _ = gated(project, tmp_path, lab)
    run(ctx, "pipeline", 1)
    assert {call[0] for call in lab.calls} == {"start", "state", "jobs", "trace"}
    assert [call for call in lab.calls if call[0] == "trace"] == [("trace", 30)]


@pytest.mark.parametrize("session", [False, True])
def test_a_log_holding_the_credential_is_withheld_with_or_without_a_worker_session(project, tmp_path, session):
    lab = Lab(["failed"], jobs=[Job(30, "deploy", "release")], traces={30: b"token glpat-SECRETSECRET\n"})
    # With a session open, its redaction is used; without one, the lane's credential's, read by the sandboxes.
    ctx, _ = gated(project, tmp_path, lab, credential=not session)
    if session:
        ctx.session = FakeSession(ctx.services.sandboxes, "worker-1", tmp_path)
    (job,) = run(ctx, "pipeline", 1)[1]["jobs"]
    assert job == {"name": "deploy", "stage": "release", "log": None, "said": "withheld"}


def test_a_job_log_that_cannot_be_read_is_said_so_and_the_job_still_named(project, tmp_path):
    lab = Lab(["failed"], jobs=[Job(30, "lint", "check")], traces={30: forge.Unreachable("down")})
    ctx, _ = gated(project, tmp_path, lab)
    assert run(ctx, "pipeline", 1)[1]["jobs"] == [{"name": "lint", "stage": "check", "log": None, "said": "unread"}]


def test_a_pipeline_that_does_not_finish_in_time_stops_the_run_as_pipeline_unfinished(project, tmp_path):
    lab = Lab(["running"] * 200)
    ctx, clock = gated(project, tmp_path, lab, pipeline_minutes=10)
    fault = faulted(ctx)
    assert fault.kind == "pipeline_unfinished" and fault.detail == "pipeline 9 did not finish within 10 minutes"
    assert sum(clock.slept) == 600 and started(ctx) == [{"iteration": 1, "commit": tip(ctx), "pipeline": 9, "kind": "branch",
                                                  "url": URL % 9}]


@pytest.mark.parametrize("answer, detail", [
    ("canceled", "pipeline 9 ended canceled; it neither passes nor fails the attempt"),
    ("skipped", "pipeline 9 ended skipped; it neither passes nor fails the attempt"),
    ("gone", "pipeline 9 is gone"),
    (forge.Unreachable("glab api GET failed (HTTP 403): secret words"), "GitLab could not be asked about pipeline 9"),
])
def test_a_cancelled_skipped_or_vanished_pipeline_or_a_gitlab_that_refuses_stops_the_run(project, tmp_path, answer,
                                                                                        detail):
    ctx, _ = gated(project, tmp_path, Lab([answer]))
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("pipeline_unfinished", detail)


def test_a_pipeline_gitlab_cannot_be_asked_to_start_stops_the_run_and_records_none(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Lab(start=forge.Unreachable("502")))
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("pipeline_unfinished", "GitLab could not be asked to start a pipeline")
    assert started(ctx) == []


def test_a_branch_for_which_gitlab_starts_no_pipeline_stops_the_run_as_misconfigured(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Lab(start=None))
    fault = faulted(ctx)
    assert fault.kind == "misconfigured" and started(ctx) == []
    assert fault.detail == ("the project's pipeline does not run for the ticket's branch (GitLab would not start a "
                            "branch pipeline); gate needs one that does")


def test_a_merge_request_for_which_gitlab_starts_no_pipeline_stops_the_run_with_words_naming_one(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Lab(start=forge.Gated(None, "merge_request")))
    fault = faulted(ctx)
    assert fault.kind == "misconfigured" and started(ctx) == []
    assert fault.detail == ("the project's pipeline does not run for the ticket's merge request (GitLab would not "
                            "start a merge request pipeline; the project's rules may skip such pipelines); gate needs "
                            "one that does")


@pytest.mark.parametrize("kind", ["merge_request", "merged_result"])
def test_a_merge_request_s_pipeline_is_judged_as_a_branch_pipeline_is_and_its_kind_recorded(project, tmp_path,
                                                                                           kind):
    lab = Lab(["running", "failed"], start=forge.Gated(9, kind), jobs=[Job(30, "lint", "check")],
              traces={30: b"src/a.py:3: E501\n"})
    ctx, _ = gated(project, tmp_path, lab)
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "failed" and output["kind"] == kind and output["pipeline"] == 9
    assert output["jobs"] == [{"name": "lint", "stage": "check", "log": "src/a.py:3: E501\n", "said": "whole"}]
    assert started(ctx) == [{"iteration": 1, "commit": tip(ctx), "pipeline": 9, "kind": kind, "url": URL % 9}]


@pytest.mark.parametrize("kind", ["merge_request", "merged_result"])
def test_resume_asks_again_about_the_recorded_pipeline_of_whichever_kind(project, tmp_path, kind):
    lab = Lab(["running"] * 61, start=forge.Gated(9, kind))
    ctx, _ = gated(project, tmp_path, lab)
    faulted(ctx)
    lab.states, lab.calls = ["running", "success"], []
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "passed" and output["kind"] == kind
    assert lab.calls == [("state", 9), ("state", 9)] and len(started(ctx)) == 1


def test_a_pipeline_recorded_before_kinds_were_is_resumed_as_a_branch_pipeline(project, tmp_path):
    lab = Lab(["success"])
    ctx, _ = gated(project, tmp_path, lab)
    ctx.event("pipeline_started", {"iteration": 1, "commit": tip(ctx), "pipeline": 8, "url": URL % 8})
    lab.states = ["running", "success"]
    output = run(ctx, "pipeline", 1)[1]
    assert (output["pipeline"], output["kind"]) == (8, "branch") and lab.calls[0] == ("state", 8)


def test_resume_asks_about_the_same_pipeline_again_and_starts_none(project, tmp_path):
    lab = Lab(["running"] * 61)
    ctx, _ = gated(project, tmp_path, lab)
    faulted(ctx)
    lab.states, lab.calls = ["running", "success"], []
    assert run(ctx, "pipeline", 1)[0] == "passed"
    assert lab.calls == [("state", 9), ("state", 9)] and len(started(ctx)) == 1


def test_resume_starts_a_new_pipeline_only_when_the_recorded_one_is_gone(project, tmp_path):
    lab = Lab([forge.Unreachable("down")] * 61, start=[9, 10])   # looked at until pipeline_minutes run out
    ctx, _ = gated(project, tmp_path, lab)
    faulted(ctx)
    lab.states, lab.calls = ["gone", "success"], []
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "passed" and output["pipeline"] == 10
    assert lab.calls == [("state", 9), ("start", "ticket/T-001-1", tip(ctx)), ("state", 10)]
    assert [each["pipeline"] for each in started(ctx)] == [9, 10]


def test_a_later_iteration_starts_its_own_pipeline(project, tmp_path):
    lab = Lab(["failed", "success"], start=[9, 10], jobs=[])
    ctx, _ = gated(project, tmp_path, lab)
    assert run(ctx, "pipeline", 1)[0] == "failed"
    assert run(ctx, "pipeline", 2)[1]["pipeline"] == 10


def test_waiting_for_a_pipeline_is_bounded_by_pipeline_minutes_not_stage_minutes(project, tmp_path):
    lab = Lab(["running"] * 100 + ["success"])
    ctx, clock = gated(project, tmp_path, lab, stage_minutes=1, pipeline_minutes=60)
    assert run(ctx, "pipeline", 1)[0] == "passed" and sum(clock.slept) == 3000


@pytest.mark.parametrize("filtered", ["not_passed", "untestable", None])
def test_the_pipeline_stage_runs_nothing_unless_filter_passed_in_the_same_iteration(project, tmp_path, filtered):
    lab = Lab(["success"])
    ctx, _ = gated(project, tmp_path, lab)
    ctx.signals.pop(("filter", 1))
    if filtered:
        ctx.signals[("filter", 1)] = filtered
    fault = faulted(ctx)
    assert fault.kind == "misconfigured" and lab.calls == []


def test_the_pipeline_stage_on_a_lane_that_is_not_gate_is_misconfigured(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Lab(["success"]))
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"pipelines": None})})
    assert faulted(ctx).kind == "misconfigured"


def test_the_worker_after_a_red_pipeline_is_told_its_failed_jobs_and_logs_and_nothing_else_gitlab_said(project,
                                                                                                         tmp_path):
    from airlock_engine.graph import StageNode
    from airlock_engine.stages import implement
    lab = Lab(["failed"], jobs=[Job(30, "lint", "check")], traces={30: b"src/a.py:3: E501 line too long\n"})
    ctx, _ = gated(project, tmp_path, lab)
    ctx.signals[("filter", 1)] = "passed"
    ctx.outputs[("filter", 1)] = {"verdicts": [{"id": "AC-01", "verdict": "met", "failing": 0, "checks": 1}],
                                  "failing_all": 0}
    run(ctx, "pipeline", 1)
    ctx.iteration = 2
    implement.given(ctx, StageNode("implement"))
    told = ctx.plan["text"]
    assert "Every acceptance criterion was met, but the project's own pipeline failed" in told
    assert "- `lint` (stage `check`)" in told and "src/a.py:3: E501 line too long" in told
    assert URL % 9 not in told and "pipelines/9" not in told


@pytest.mark.parametrize("kind, told", [("branch", False), ("merge_request", False), ("merged_result", True)])
def test_the_worker_is_told_the_merged_results_sentence_only_after_a_merged_results_pipeline(project, tmp_path,
                                                                                             kind, told):
    from airlock_engine import crossing
    from airlock_engine.graph import StageNode
    from airlock_engine.stages import implement
    lab = Lab(["failed"], start=forge.Gated(9, kind), jobs=[Job(30, "lint", "check")], traces={30: b"E501\n"})
    ctx, _ = gated(project, tmp_path, lab)
    ctx.outputs[("filter", 1)] = {"verdicts": [{"id": "AC-01", "verdict": "met", "failing": 0, "checks": 1}],
                                  "failing_all": 0}
    run(ctx, "pipeline", 1)
    ctx.iteration = 2
    implement.given(ctx, StageNode("implement"))
    text = ctx.plan["text"]
    assert "- `lint` (stage `check`)" in text
    assert (crossing.MERGED_RESULT in text) is told
    assert "target branch" not in text.replace(crossing.MERGED_RESULT, "")


class RulesLab(forge.GitLab):
    """GitLab with the project's recommended workflow rules, answered in-process: while the ticket's branch has an
    open merge request, a branch pipeline is refused with a 400 and the merge request's pipeline runs green."""

    def __init__(self, tip: str):
        super().__init__(sleep=lambda seconds: None, pipelines="gate")
        self.tip, self.asked = tip, []

    def _api(self, method, path, *, body_file=None):
        self.asked.append(f"{method} {path}")
        if path.startswith("projects/g%2Fp/merge_requests?"):
            return b'[{"iid": 7, "web_url": "https://gitlab.com/g/p/-/merge_requests/7"}]'
        if method == "POST" and path.startswith("projects/g%2Fp/pipeline?"):
            raise forge.Unreachable("glab api POST failed: 400 Pipeline will not run (HTTP 400)")
        if method == "POST" and path == "projects/g%2Fp/merge_requests/7/pipelines":
            return f'{{"id": 12, "sha": "{self.tip}", "ref": "refs/merge-requests/7/head"}}'.encode()
        if path == "projects/g%2Fp/pipelines/12":
            return b'{"status": "success"}'
        raise AssertionError(f"unexpected call {method} {path}")


def test_a_feedback_round_on_a_project_whose_rules_refuse_branch_pipelines_while_a_merge_request_is_open_passes(
        project, tmp_path):
    ctx, _ = gated(project, tmp_path, Lab())
    lab = RulesLab(tip(ctx))
    ctx.services = dataclasses.replace(ctx.services, forge=lab)
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"name": "g/p"})})
    signal, output = run(ctx, "pipeline", 2)
    assert signal == "passed" and (output["pipeline"], output["kind"]) == (12, "merge_request")
    assert not any(each.startswith("POST projects/g%2Fp/pipeline?") for each in lab.asked)
