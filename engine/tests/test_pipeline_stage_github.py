"""The pipeline stage (pipelines: gate) against GitHub faked: it starts nothing, waits for the runs a push started to
settle and end, and gives what crosses from the red ones."""
import pytest

from airlock_engine import forge
from airlock_engine.faults import Fault
from airlock_engine.forge import Job, Run
from test_pipeline_stage import gated as gated_lab, started, tip
from test_stages_host import run

URL = "https://github.com/o/r/actions/runs/%d"
SKIP_WORDS = ("no workflow runs for a push to the ticket's branch; gate needs one that does (Actions may be off, no "
              "workflow may run on a push to the branch, or the commit message may skip CI)")


class Hub(forge.Local):
    """The local forge, with GitHub's gate calls scripted. `runs` is what each look at the push's runs gives, the
    last answer repeated; `states` each run's states, in turn, the last repeated. An answer may be an exception."""

    def __init__(self, runs=(), states=None, *, jobs=None, logs=None):
        super().__init__(sleep=lambda seconds: None)
        self.runs, self.states = list(runs), {key: list(value) for key, value in (states or {}).items()}
        self.jobs, self.logs = jobs or {}, logs or {}
        self.calls: list[tuple] = []

    @staticmethod
    def _give(answer):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def push_runs(self, name, branch, commit):
        self.calls.append(("runs", branch, commit))
        return self._give(self.runs.pop(0) if len(self.runs) > 1 else self.runs[0])

    def run_state(self, name, run, commit):
        self.calls.append(("state", run))
        states = self.states[run]
        return self._give(states.pop(0) if len(states) > 1 else states[0])

    def run_jobs_failed(self, name, run):
        self.calls.append(("jobs", run.id))
        return self._give(self.jobs.get(run.id, []))

    def job_log(self, name, job, max_bytes):
        self.calls.append(("log", job))
        data = self._give(self.logs[job])
        return data[-max_bytes:], len(data) <= max_bytes

    def pipeline_url(self, name, run):
        return URL % run


def gated(project, tmp_path, hub, **budgets):
    ctx, clock = gated_lab(project, tmp_path, hub, **budgets)
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"forge": "github"})})
    return ctx, clock


def faulted(ctx, iteration=1) -> Fault:
    with pytest.raises(Fault) as caught:
        run(ctx, "pipeline", iteration)
    return caught.value


LINT, TESTS = Run(11, "lint"), Run(12, "tests")


def test_an_attempt_whose_push_runs_are_all_green_passes_and_airlock_starts_no_run(project, tmp_path):
    hub = Hub([[LINT, TESTS]], {11: ["running", "success"], 12: ["success"]})
    ctx, clock = gated(project, tmp_path, hub)
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "passed"
    assert output == {"runs": [11, 12], "urls": [URL % 11, URL % 12], "red": [], "commit": tip(ctx),
                      "state": "success"}
    assert {call[0] for call in hub.calls} == {"runs", "state"}
    assert hub.calls[0] == ("runs", "ticket/T-001-1", tip(ctx))
    assert started(ctx) == [{"iteration": 1, "commit": tip(ctx), "run": 11, "workflow": "lint", "url": URL % 11},
                            {"iteration": 1, "commit": tip(ctx), "run": 12, "workflow": "tests", "url": URL % 12}]
    assert sum(clock.slept) >= 30   # the set of runs is settled before it can be green


def moves(ctx) -> list[tuple]:
    return [(e.body["run"], e.body["state"]) for e in ctx.ledger.events(ctx.run_id) if e.kind == "pipeline_state"]


def test_each_run_s_change_of_state_is_recorded_once_as_it_is_seen_queued_running_and_ended(project, tmp_path):
    hub = Hub([[LINT]], {11: ["queued", "queued", "running", "running", "failed"]}, jobs={11: []})
    ctx, _ = gated(project, tmp_path, hub)
    run(ctx, "pipeline", 1)
    assert moves(ctx) == [(11, "queued"), (11, "running"), (11, "failed")]


def test_neutral_counts_as_success_for_github_as_github_itself_counts_it(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Hub([[LINT]], {11: ["success"]}))
    assert run(ctx, "pipeline", 1)[0] == "passed"


def test_a_red_lint_run_fails_the_attempt_with_each_failed_jobs_name_workflow_step_and_log_tail(project, tmp_path):
    hub = Hub([[LINT, TESTS]], {11: ["failed"], 12: ["success"]},
              jobs={11: [Job(31, "ruff", "lint", "Run ruff")]},
              logs={31: b"2026-12-12T00:00:01.0000000Z a.py:1:1: D100 Missing docstring\n"})
    ctx, _ = gated(project, tmp_path, hub)
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "failed" and output["state"] == "failed" and output["red"] == [URL % 11]
    assert output["jobs"] == [{"name": "ruff", "stage": "lint", "log": "a.py:1:1: D100 Missing docstring\n",
                               "said": "whole", "step": "Run ruff"}]
    assert [call for call in hub.calls if call[0] in ("jobs", "log")] == [("jobs", 11), ("log", 31)]


def test_nothing_from_a_passed_or_skipped_job_or_another_commits_runs_reaches_the_worker(project, tmp_path):
    from airlock_engine.graph import StageNode
    from airlock_engine.stages import implement
    # The forge lists only the failed jobs of red runs of this commit's push; a passed run's jobs are never asked.
    hub = Hub([[LINT, TESTS]], {11: ["failed"], 12: ["success"]},
              jobs={11: [Job(31, "ruff", "lint", "Run ruff")], 12: [Job(40, "PASSED RUN JOB", "tests")]},
              logs={31: b"ruff says\n", 40: b"PASSED RUN LOG\n"})
    ctx, _ = gated(project, tmp_path, hub)
    ctx.outputs[("filter", 1)] = {"verdicts": [{"id": "AC-01", "verdict": "met", "failing": 0, "checks": 1}],
                                  "failing_all": 0}
    run(ctx, "pipeline", 1)
    ctx.iteration = 2
    implement.given(ctx, StageNode("implement"))
    told = ctx.plan["text"]
    assert "- `ruff` (workflow `lint`, failed step `Run ruff`)" in told and "ruff says" in told
    assert "PASSED RUN" not in told and "actions/runs" not in told
    assert ("jobs", 12) not in hub.calls and ("log", 40) not in hub.calls


def test_a_run_that_appears_inside_the_settling_time_is_waited_for_and_the_gate_is_not_green_before_it_ends(
        project, tmp_path):
    late = Run(13, "late")
    # The first two looks find one green run; a third run appears 60 seconds in, and ends red a minute later.
    hub = Hub([[LINT], [LINT], [LINT, late]], {11: ["success"], 13: ["running", "running", "failed"]}, jobs={13: []})
    ctx, clock = gated(project, tmp_path, hub)
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "failed" and output["runs"] == [11, 13] and output["red"] == [URL % 13]
    assert [each["run"] for each in started(ctx)] == [11, 13]


def test_a_push_whose_runs_have_all_ended_is_judged_once_no_new_run_has_come_for_30_seconds(project, tmp_path):
    hub = Hub([[LINT]], {11: ["success"]})
    ctx, clock = gated(project, tmp_path, hub)
    assert run(ctx, "pipeline", 1)[0] == "passed"
    # Looks come quickly at first: 5, 5, 10 and 10 seconds apart, then every 30.
    assert clock.slept == [5, 5, 10, 10] and sum(clock.slept) == 30


def test_a_run_that_comes_late_holds_the_set_open_another_30_seconds(project, tmp_path):
    late = Run(13, "late")
    hub = Hub([[LINT]] * 4 + [[LINT, late]], {11: ["success"], 13: ["success"]})
    ctx, clock = gated(project, tmp_path, hub)
    assert run(ctx, "pipeline", 1)[0] == "passed"
    # The run seen at 30 seconds holds the set open until 60.
    assert clock.slept == [5, 5, 10, 10, 30] and sum(clock.slept) == 60


def test_a_run_still_going_is_looked_at_every_30_seconds_once_the_first_looks_are_done(project, tmp_path):
    hub = Hub([[LINT]], {11: ["running"] * 6 + ["success"]})
    ctx, clock = gated(project, tmp_path, hub)
    assert run(ctx, "pipeline", 1)[0] == "passed"
    assert clock.slept == [5, 5, 10, 10, 30, 30]


def test_a_commit_with_no_runs_once_settled_stops_as_misconfigured_and_names_a_skip_marker(project, tmp_path):
    hub = Hub([[]])
    ctx, clock = gated(project, tmp_path, hub)
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("misconfigured", SKIP_WORDS)
    assert sum(clock.slept) == 120 and started(ctx) == []   # no runs at all: two minutes before saying so


def test_a_commit_whose_message_skips_ci_so_no_runs_come_is_never_delivered(project, tmp_path):
    # GitHub makes no run for a push whose commit message holds [skip ci]: the gate finds none and stops.
    ctx, _ = gated(project, tmp_path, Hub([[]]))
    fault = faulted(ctx)
    assert fault.kind == "misconfigured" and "the commit message may skip CI" in fault.detail


@pytest.mark.parametrize("state", ["cancelled", "skipped", "action_required", "startup_failure", "stale"])
def test_a_run_cancelled_skipped_needing_approval_or_failing_to_start_is_pipeline_unfinished(project, tmp_path,
                                                                                             state):
    hub = Hub([[LINT, TESTS]], {11: ["failed"], 12: [state]}, jobs={11: []})
    ctx, _ = gated(project, tmp_path, hub)
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("pipeline_unfinished",
                                          f"workflow run 12 ended {state}; it neither passes nor fails the attempt")


def test_a_run_github_no_longer_has_is_pipeline_unfinished(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Hub([[LINT]], {11: ["running", "gone"]}))
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("pipeline_unfinished", "workflow run 11 is gone")


@pytest.mark.parametrize("where", ["runs", "state", "jobs"])
def test_a_refused_login_or_permission_is_pipeline_unfinished_never_red(project, tmp_path, where):
    refused = forge.Unreachable("gh api failed: gh: Forbidden (HTTP 403); the gh login needs Actions: read")
    hub = Hub([refused] if where == "runs" else [[LINT]], {11: [refused if where == "state" else "failed"]},
              jobs={11: refused} if where == "jobs" else {11: []})
    ctx, _ = gated(project, tmp_path, hub)
    fault = faulted(ctx)
    assert fault.kind == "pipeline_unfinished" and fault.detail.startswith("GitHub could not be asked")
    # airlock's own words: the permission likely missing, and nothing GitHub said.
    assert fault.detail.endswith("; the gh login may lack Actions: read") and "Forbidden" not in fault.detail


def test_a_job_log_that_cannot_be_read_is_said_so_and_the_job_still_named(project, tmp_path):
    hub = Hub([[LINT]], {11: ["failed"]}, jobs={11: [Job(31, "ruff", "lint", None)]},
              logs={31: forge.Unreachable("the job's log is longer than 64 MB")})
    ctx, _ = gated(project, tmp_path, hub)
    assert run(ctx, "pipeline", 1)[1]["jobs"] == [{"name": "ruff", "stage": "lint", "log": None, "said": "unread",
                                                   "step": None}]


def test_a_refused_log_is_pipeline_unfinished_and_not_a_red_attempt(project, tmp_path):
    refused = forge.Unreachable("gh api failed: gh: Forbidden (HTTP 403); the gh login needs Actions: read")
    hub = Hub([[LINT]], {11: ["failed"]}, jobs={11: [Job(31, "ruff", "lint", None)]}, logs={31: refused})
    ctx, _ = gated(project, tmp_path, hub)
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("pipeline_unfinished", "GitHub could not be asked about the log of job 31; "
                                                                  "the gh login may lack Actions: read")


def test_more_runs_than_airlock_reads_says_so_and_is_pipeline_unfinished(project, tmp_path):
    ctx, _ = gated(project, tmp_path, Hub([forge.TooMany("the push started more than 100 workflow runs")]))
    fault = faulted(ctx)
    assert fault.kind == "pipeline_unfinished" and "more than 100 workflow runs" in fault.detail


def test_a_log_holding_the_credential_is_withheld_whole(project, tmp_path):
    hub = Hub([[LINT]], {11: ["failed"]}, jobs={11: [Job(31, "deploy", "lint", "Push")]},
              logs={31: b"2026-12-12T00:00:01.0000000Z token glpat-SECRETSECRET\nmore\n"})
    ctx, _ = gated(project, tmp_path, hub)
    (job,) = run(ctx, "pipeline", 1)[1]["jobs"]
    assert (job["log"], job["said"]) == (None, "withheld")


def test_more_than_1000_failed_jobs_across_the_runs_is_pipeline_unfinished(project, tmp_path):
    many = [Job(n, f"j{n}", "lint") for n in range(1, 601)]
    hub = Hub([[LINT, TESTS]], {11: ["failed"], 12: ["failed"]}, jobs={11: many, 12: many})
    ctx, _ = gated(project, tmp_path, hub)
    assert faulted(ctx).kind == "pipeline_unfinished"
    assert not any(call[0] == "log" for call in hub.calls)


def test_a_wait_longer_than_pipeline_minutes_is_pipeline_unfinished(project, tmp_path):
    ctx, clock = gated(project, tmp_path, Hub([[LINT]], {11: ["running"]}), pipeline_minutes=10)
    fault = faulted(ctx)
    assert (fault.kind, fault.detail) == ("pipeline_unfinished", "the workflow runs did not finish within 10 minutes")
    assert sum(clock.slept) == 600


def test_a_short_pipeline_minutes_still_waits_the_settling_time_for_a_push_with_no_runs(project, tmp_path):
    ctx, clock = gated(project, tmp_path, Hub([[]]), pipeline_minutes=1)
    assert faulted(ctx).kind == "misconfigured" and sum(clock.slept) == 120


def test_resume_reads_the_recorded_runs_again_and_takes_a_re_run_jobs_new_conclusion(project, tmp_path):
    hub = Hub([[LINT]], {11: ["running"]})
    ctx, _ = gated(project, tmp_path, hub, pipeline_minutes=5)
    assert faulted(ctx).kind == "pipeline_unfinished"
    # A person re-ran the failed job in GitHub; the run keeps its id. GitHub's listing has lost it meanwhile.
    hub.runs, hub.states, hub.calls = [[]], {11: ["success"]}, []
    signal, output = run(ctx, "pipeline", 1)
    assert signal == "passed" and output["runs"] == [11]
    assert ("state", 11) in hub.calls and len(started(ctx)) == 1


def test_a_later_iteration_judges_its_own_commits_runs(project, tmp_path):
    hub = Hub([[LINT]], {11: ["failed"], 21: ["success"]}, jobs={11: []})
    ctx, _ = gated(project, tmp_path, hub)
    assert run(ctx, "pipeline", 1)[0] == "failed"
    hub.runs = [[Run(21, "lint")]]
    assert run(ctx, "pipeline", 2)[1]["runs"] == [21]


@pytest.mark.parametrize("filtered", ["not_passed", "untestable", None])
def test_the_github_pipeline_stage_runs_nothing_unless_filter_passed_in_the_same_iteration(project, tmp_path,
                                                                                          filtered):
    hub = Hub([[LINT]], {11: ["success"]})
    ctx, _ = gated(project, tmp_path, hub)
    ctx.signals.pop(("filter", 1))
    if filtered:
        ctx.signals[("filter", 1)] = filtered
    assert faulted(ctx).kind == "misconfigured" and hub.calls == []
