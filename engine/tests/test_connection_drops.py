"""A dropped connection: told from the worker's own output fields, waited out on the host, and the stage run again.
It never looks like a disagreement, a failed attempt or a rejected login, and it never pays for a follow-on stage."""
import json
from pathlib import Path

import pytest

from airlock_engine import control, forge, network, notify, report, worker
from airlock_engine.context import Services
from airlock_engine.faults import RESPONSES, Fault
from airlock_engine.graph import StageNode
from airlock_engine.ledger import Ledger
from airlock_sandbox.session import Ran
from engine_helpers import FakeSandboxes, answers, commits, once_both_are_open, says, unanswered
from test_agreement import project_with
from test_control import MET, events, pull_requests, stage_ends

PRICED = "claude-haiku-5-5"   # a model with a price, so a dropped stage's spend is more than nothing


def dropped_lines(*, answered: int = 1, closing: bool = True, status: object = None) -> list[bytes]:
    """What Claude Code prints when it loses its connection part way: calls the model answered, its own retries, one
    last call it made up itself, and an error closing line with no HTTP status. As on 19 December."""
    lines = [{"type": "system", "subtype": "init", "session_id": "s-1"}]
    lines += [{"type": "assistant", "session_id": "s-1", "message": {
        "id": f"m-{n}", "model": PRICED, "content": [], "usage": {"input_tokens": 100_000, "output_tokens": 10}}}
        for n in range(answered)]
    lines += [{"type": "system", "subtype": "api_retry", "attempt": n, "error_status": None, "retry_delay_ms": 500 * n}
              for n in range(1, 4)]
    lines.append({"type": "assistant", "session_id": "s-1", "error": "server_error", "message": {
        "id": "made-up", "model": "<synthetic>", "role": "assistant", "content": [],
        "usage": {"input_tokens": 0, "output_tokens": 0}}})
    if closing:
        lines.append({"type": "result", "subtype": "success", "is_error": True, "api_error_status": status,
                      "session_id": "s-1", "num_turns": 11, "result": "API Error", "usage": {"output_tokens": 0}})
    return [json.dumps(each).encode() + b"\n" for each in lines]


def drops(written: dict | None = None, **said):
    """A worker or reader round that loses its connection, having written what it wrote."""
    def act(root, command):
        for case, data in (written or {}).items():
            (root / "answers" / f"{case}.json").write_text(data)
        return dropped_lines(**said), Ran(1, b"", b"")
    return act


class Net:
    """The model's host as the engine sees it from the machine: down for the looks given, then up. Sleeping moves the
    clock on, so a wait of minutes takes none."""

    def __init__(self, *looks: bool) -> None:
        self.looks = list(looks)
        self.now = 0.0
        self.slept: list[float] = []
        self.hosts: list[str] = []

    def reach(self, host: str) -> bool:
        self.hosts.append(host)
        return self.looks.pop(0) if self.looks else True

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


class Down(Net):
    def reach(self, host: str) -> bool:
        self.hosts.append(host)
        return False


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box, net: Net) -> Services:
    return Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None), reach=net.reach, sleep=net.sleep,
                    clock=net.clock)


def kinds(project, run_id, *wanted):
    return [(e.kind, e.body) for e in events(project, run_id) if e.kind in wanted]


# What the worker's own output says.

def test_a_worker_whose_last_call_was_made_up_by_claude_code_after_answered_calls_has_dropped():
    reader = worker.Reader(Path("/dev/null"), lambda call: None)
    for line in dropped_lines(answered=10):
        reader.feed(line)
    assert reader.dropped() and not reader.unanswered() and reader.fault() is None


def test_a_worker_that_ends_with_no_closing_line_after_a_made_up_call_has_dropped_too():
    reader = worker.Reader(Path("/dev/null"), lambda call: None)
    for line in dropped_lines(closing=False):
        reader.feed(line)
    assert reader.dropped()


def test_a_finished_worker_a_rejected_login_or_a_limit_is_never_a_drop():
    for lines, why in ((says(), None), (dropped_lines(status=401), "login_rejected"),
                       (dropped_lines(status=429), "usage_limit")):
        reader = worker.Reader(Path("/dev/null"), lambda call: None)
        for line in lines:
            reader.feed(line)
        assert not reader.dropped() and reader.fault() == why


def test_a_5xx_closing_line_after_a_made_up_call_is_a_drop():
    reader = worker.Reader(Path("/dev/null"), lambda call: None)
    for line in dropped_lines(status=503):
        reader.feed(line)
    assert reader.dropped()


def test_connection_lost_and_reader_failed_are_faults_with_their_own_fixed_response():
    assert RESPONSES["connection_lost"].action == "stop"       # the runner waits and runs the stage again first
    assert (RESPONSES["reader_failed"].action, RESPONSES["reader_failed"].limit) == ("retry", 1)


# Readers.

def test_a_dropped_reader_raises_connection_lost_not_done(project, box):
    from test_read_stage import agreement_context, reads
    ctx = agreement_context(project, box)
    box.rounds.append(drops({"case-1": "1"}, answered=10))
    with pytest.raises(Fault) as caught:
        reads(ctx)
    assert (caught.value.kind, caught.value.ended_by) == ("connection_lost", "connection")


def test_a_reader_dropped_part_way_is_run_again_fresh_after_the_network_answers_and_the_chunk_agrees(project, box):
    path = project_with(project)
    net = Net(False, False, True)        # down for a minute, then back
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), drops(answered=10),
                   answers({"case-1": "1", "case-2": "2"})]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, net))
    assert (result, reason) == ("passed", "")
    first, again = [each for each in box.commands if "claude-opus-5-5" in each]   # the second reader's
    assert first == again                                         # handed exactly what it was handed before
    assert [each["role"] for each in box.opened] == ["reader"] * 3 and len({each["name"] for each in box.opened}) == 3
    said = [(kind, body.get("kind"), body.get("response"), body.get("stage")) for kind, body in
            kinds(project, run_id, "fault", "network_waiting", "network_back")]
    assert said == [("fault", "connection_lost", "wait", "read-2"), ("network_waiting", None, None, "read-2"),
                    ("network_back", None, None, "read-2")]
    assert net.slept == [network.PROBE_S, network.PROBE_S] and set(net.hosts) == {"api.anthropic.com"}
    assert not [body for kind, body in kinds(project, run_id, "stage_finished") if body["stage"] == "explain"]


def test_a_dropped_stage_s_spend_is_recorded_and_counted_against_the_run(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), drops(answered=4),
                   answers({"case-1": "1", "case-2": "2"})]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box, Net(True)))
    cut = [body for kind, body in kinds(project, run_id, "stage_finished") if body.get("ended_by") == "connection"]
    (only,) = cut
    assert only["signal"] is None and only["stage"] == "read-2" and only["cost_usd"] > 0
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        from airlock_engine.summary import summarise
        assert summarise(ledger.events(run_id)).cost_usd >= only["cost_usd"]
        from airlock_engine import lanes
        text = report.spend_text(lanes.load(path), ledger)
        line = report.connection_lines(ledger.events(run_id))
    finally:
        ledger.close()
    assert f"lost to dropped connections, in the total: ${only['cost_usd']:.2f} today" in text
    assert line == [f"The connection was lost once; the run waited 0 s and ran 1 stage again (read-2) "
                    f"(${only['cost_usd']:.2f} spent by the stages it cut short)."]


def test_a_reader_with_no_answer_taken_is_read_again_once_then_the_run_stops_and_is_never_compared(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({}), answers({})]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, Net(True)))
    assert result == "stopped" and reason.startswith("reader_failed")
    said = [(body["kind"], body["response"]) for kind, body in kinds(project, run_id, "fault")]
    assert said == [("reader_failed", "retry"), ("reader_failed", "stop")]
    stages = [body["stage"] for kind, body in kinds(project, run_id, "stage_finished")]
    assert "compare" not in stages and "explain" not in stages
    assert not (project / "answers" / "chunk-01" / run_id).exists()


def test_compare_refuses_a_round_in_which_a_reader_took_no_answer(project, box):
    from airlock_engine.stages import compare_answers
    from test_read_stage import agreement_context
    ctx = agreement_context(project, box)
    ctx.iteration = 1
    ctx.outputs[("read-1", 1)] = {"reader": 1, "cases": 2, "taken": 2}
    ctx.outputs[("read-2", 1)] = {"reader": 2, "cases": 2, "taken": 0}
    with pytest.raises(Fault) as caught:
        compare_answers.run(ctx, StageNode("compare"))
    assert caught.value.kind == "reader_failed"


def test_a_stage_dropped_by_the_connection_is_run_again_at_most_twice_in_a_run(project, box):
    path = project_with(project)
    # The reader beside it works on until it is stopped.
    box.rounds += [once_both_are_open(box, drops()), None, drops(), drops()]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, Net(True)))
    assert result == "stopped" and reason.startswith("connection_lost") and "2 stages again" in reason
    said = [body["response"] for kind, body in kinds(project, run_id, "fault")]
    assert said == ["wait", "wait", "stop"] and len(box.opened) == 4


def test_a_run_whose_network_does_not_come_back_within_the_wait_stops_and_neither_fails_nor_hands_back(project, box):
    path = project_with(project)
    net = Down()
    box.rounds += [drops()]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, net))
    assert result == "stopped" and "did not come back within 15 minutes" in reason
    assert sum(net.slept) >= 15 * 60 and max(net.slept) == network.PROBE_S
    assert not kinds(project, run_id, "network_back")
    assert not list((project / "answers" / "chunk-01").glob("*/disagreements-*.json"))
    assert {body["stage"]: body["ended_by"] for kind, body in kinds(project, run_id, "stage_finished")} == {
        "read-1": "connection", "read-2": "called_off"}   # nothing was compared


def test_a_lane_may_set_how_long_to_wait_and_how_many_reruns(project, box):
    from test_agreement_lanes import AGREE
    path = project_with(project, text=AGREE + "    network: {wait_minutes: 2, reruns: 0}\n")
    net = Down()
    box.rounds += [drops()]
    _, result, reason = control.start(path, "agree-tests", services=services(box, net))
    assert result == "stopped" and "run 0 stages again" in reason and net.slept == []


def test_a_worker_with_no_call_answered_while_the_network_is_up_still_stops_as_model_unreachable(project, box):
    path = project_with(project)
    box.rounds += [lambda root, command: (unanswered(), Ran(0, b"", b""))]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, Net(True)))
    assert result == "stopped" and reason.startswith("model_unreachable")
    assert not kinds(project, run_id, "network_waiting")


def test_a_worker_with_no_call_answered_while_the_network_is_down_is_a_dropped_connection(project, box):
    path = project_with(project)
    box.rounds += [lambda root, command: (unanswered(), Ran(0, b"", b"")),
                   answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "2"})]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box, Net(False, False, True)))
    assert result == "passed"
    assert [(body["kind"], body["response"]) for kind, body in kinds(project, run_id, "fault")] == [
        ("connection_lost", "wait")]


# A ticket worker.

def test_a_ticket_worker_dropped_by_the_connection_does_not_spend_a_round_and_the_next_worker_is_told_nothing(
        project, box):
    box.rounds += [drops(answered=3), commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=services(box, Net(False, True)))
    assert (result, reason) == ("passed", "")
    prompts = [command[command.index("-p") + 1] for command in box.commands]
    assert prompts[0] == prompts[1] and "connection" not in prompts[1].lower()
    assert len(box.validated) == 1                                 # the dropped round was never tested
    restarted = [body for kind, body in kinds(project, run_id, "iteration_restarted")]
    assert restarted == [{"iteration": 1, "reason": "connection_lost"}]
    assert [(signal, ended) for signal, ended, _ in stage_ends(project, run_id)] == [(None, "connection"), ("done", None)]
    assert not [body for kind, body in kinds(project, run_id, "fault") if body["response"] == "fresh_worker"]


def test_dropped_workers_never_use_up_the_fresh_worker_restarts(project, box):
    from engine_helpers import crashes
    box.rounds += [drops(), drops(), crashes(), crashes(), commits("thing.py", session="s-2", message="m-2")]
    box.cards.append(MET)
    run_id, result, _ = control.start(project / "lanes.yaml", "toy", services=services(box, Net(True)))
    assert result == "passed"
    said = [(body["kind"], body["response"]) for kind, body in kinds(project, run_id, "fault")]
    assert said == [("connection_lost", "wait")] * 2 + [("worker_crashed", "fresh_worker")] * 2


def test_a_ticket_run_stopped_by_a_dropped_connection_resumes_and_opens_no_draft(project, box):
    box.rounds += [drops()]
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=services(box, Down()))
    assert result == "stopped" and reason.startswith("connection_lost") and pull_requests(project) == []
    box.rounds.append(commits("thing.py", session="s-2", message="m-2"))
    box.cards.append(MET)
    assert control.resume(project / "lanes.yaml", run_id, services=services(box, Net(True))) == ("passed", "")


def test_reruns_used_before_a_resume_still_count_after_it(project, box):
    box.rounds += [drops(), drops(), drops()]
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=services(box, Net(True)))
    assert result == "stopped" and "2 stages again" in reason
    box.rounds += [drops()]
    _, reason = control.resume(project / "lanes.yaml", run_id, services=services(box, Net(True)))
    assert "2 stages again" in reason


# The forge, the pipeline gate and notifications.

class Flaky(forge.GitHub):
    """GitHub whose `gh auth status` fails, as it does with no network at all."""

    def __init__(self) -> None:
        self.waits: list[float] = []
        super().__init__(sleep=self.waits.append)
        self.asked_login = 0

    def _login_ok(self) -> bool:
        self.asked_login += 1
        return False                    # with no network, gh auth status fails as well


def test_a_forge_call_that_fails_while_the_forge_s_host_cannot_be_reached_is_retried_not_a_rejected_login(monkeypatch):
    monkeypatch.setattr(network, "reachable", lambda host, timeout=None: False)
    hub = Flaky()
    calls = []

    def call():
        calls.append(1)
        raise forge.Unreachable("could not resolve host: github.com")

    with pytest.raises(Fault) as caught:
        hub._retry("push", call)
    assert caught.value.kind == "forge_unreachable" and hub.waits == list(forge.DELAYS) and len(calls) == 4
    assert hub.asked_login == 0


def test_a_forge_that_answers_and_rejects_the_login_is_still_login_rejected(monkeypatch):
    monkeypatch.setattr(network, "reachable", lambda host, timeout=None: True)
    hub = Flaky()

    def call():
        raise forge.Unreachable("authentication failed")

    with pytest.raises(Fault) as caught:
        hub._retry("push", call)
    assert caught.value.kind == "login_rejected" and hub.waits == []


def test_a_failed_notification_is_tried_once_more_a_minute_later_without_holding_up_the_run(monkeypatch, tmp_path):
    from airlock_engine import lanes
    sent = []
    outcomes = [notify.Sent(1, False, True), notify.Sent(0, False, True)]
    monkeypatch.setattr(notify, "send", lambda config, payload, **kw: (sent.append(payload), outcomes.pop(0))[1])
    started, slept = [], []
    config = type("C", (), {"notify": type("N", (), {"events": ("ended",)})()})()
    monkeypatch.setattr(notify, "pinned", lambda config: None)
    notifier = notify.Notifier(config, run_id="R-1", ticket="T", lane="toy", sleep=slept.append,
                               start=started.append)
    ledger = Ledger(tmp_path / "ledger.db")
    run_id = ledger.new_run("T", "toy", "h")
    monkeypatch.setattr(notify.view, "ended", lambda *a, **k: {"kind": "ended"})
    ctx = type("X", (), {"ledger": ledger, "run_id": run_id})()
    notifier.run_id = run_id
    seq = ledger.add(run_id, "graph_result", {"result": "passed"})
    notifier.after(ctx, seq, "graph_result", {"result": "passed"})
    assert len(sent) == 1 and len(started) == 1 and slept == []     # the run went on; the retry waits on its thread
    started[0]()
    assert len(sent) == 2 and slept == [notify.RETRY_S]
    assert not [e for e in ledger.events(run_id) if e.kind == "notify_failed"]


def test_a_notification_that_fails_twice_is_recorded_as_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "send", lambda config, payload, **kw: notify.Sent(None, True, True))
    started = []
    config = type("C", (), {"notify": type("N", (), {"events": ("ended",)})()})()
    monkeypatch.setattr(notify, "pinned", lambda config: None)
    ledger = Ledger(tmp_path / "ledger.db")
    run_id = ledger.new_run("T", "toy", "h")
    notifier = notify.Notifier(config, run_id=run_id, ticket="T", lane="toy", sleep=lambda s: None,
                               start=started.append)
    monkeypatch.setattr(notify.view, "ended", lambda *a, **k: {"kind": "ended"})
    ctx = type("X", (), {"ledger": ledger, "run_id": run_id})()
    seq = ledger.add(run_id, "graph_result", {"result": "passed"})
    notifier.after(ctx, seq, "graph_result", {"result": "passed"})
    assert not [e for e in ledger.events(run_id) if e.kind == "notify_failed"]
    started[0]()
    (failed,) = [e.body for e in ledger.events(run_id) if e.kind == "notify_failed"]
    assert failed == {"kind": "ended", "timed_out": True}


def test_a_gitlab_pipeline_look_that_cannot_be_made_is_retried_and_a_later_good_look_carries_on(project, tmp_path):
    from test_pipeline_stage import Lab, gated
    from test_stages_host import run
    lab = Lab(["running", forge.Unreachable("could not resolve host"), OSError("no route"), "running", "success"])
    ctx, clock = gated(project, tmp_path, lab)
    signal, _ = run(ctx, "pipeline", 1)
    assert signal == "passed" and clock.slept == [30] * 4
    said = [e.kind for e in ctx.ledger.events(ctx.run_id) if e.kind.startswith("pipeline_look")]
    assert said == ["pipeline_look_failed", "pipeline_look_back"]


def test_a_gitlab_pipeline_that_cannot_be_asked_about_until_pipeline_minutes_run_out_stops_the_run(project, tmp_path):
    from test_pipeline_stage import Lab, gated, faulted
    lab = Lab([forge.Unreachable("could not resolve host")] * 200)
    ctx, clock = gated(project, tmp_path, lab, pipeline_minutes=5)
    fault = faulted(ctx)
    assert fault.kind == "pipeline_unfinished" and fault.detail.startswith("GitLab could not be asked about pipeline 9")
    assert clock.now >= 5 * 60


def test_a_github_look_that_cannot_be_made_is_retried_and_a_later_good_look_carries_on(project, tmp_path):
    from airlock_engine.forge import Run
    from test_pipeline_stage_github import Hub, gated
    from test_stages_host import run
    lint = Run(11, "lint")
    hub = Hub([forge.Unreachable("could not resolve host"), [lint]], {11: [OSError("reset"), "success"]})
    ctx, _ = gated(project, tmp_path, hub)
    signal, _ = run(ctx, "pipeline", 1)
    assert signal == "passed"
    said = [e.kind for e in ctx.ledger.events(ctx.run_id) if e.kind.startswith("pipeline_look")]
    assert said == ["pipeline_look_failed", "pipeline_look_back"]


# The checker, the explainer and a saboteur try their worker once more themselves.

def test_a_dropped_checker_is_run_once_more_when_the_network_answers_before_the_chunk_is_read_whole(project, box):
    from test_agreement_recheck import CHANGED, agreed_then_edited, checker, finished
    path, _ = agreed_then_edited(project, box)
    box.rounds += [drops(), checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run_id, result, _ = control.start(path, "agree-tests", "chunk-01", services=services(box, Net(False, True)))
    assert result == "passed"
    (checked,) = finished(project, run_id, "recheck")
    assert checked["signal"] == "touched" and checked["cost_usd"] > 0.05   # the dropped try's spend is kept
    assert [each["role"] for each in box.opened[2:]] == ["checker", "checker", "reader", "reader"]
    assert [body["stage"] for kind, body in kinds(project, run_id, "network_back")] == ["recheck"]


def test_a_dropped_checker_whose_network_does_not_come_back_stops_the_run_and_no_reader_starts(project, box):
    from test_agreement_recheck import agreed_then_edited, finished
    path, _ = agreed_then_edited(project, box)
    box.rounds += [drops()]
    run_id, result, reason = control.start(path, "agree-tests", "chunk-01", services=services(box, Down()))
    assert result == "stopped" and reason.startswith("connection_lost")
    (checked,) = finished(project, run_id, "recheck")
    assert checked["output"]["reason"] == "connection_lost"
    assert [each["role"] for each in box.opened[2:]] == ["checker"]


def test_a_dropped_explainer_is_run_once_more_and_the_run_is_handed_back_as_before(project, box):
    from test_agreement_explain import EXPLAIN, disagree, explains, finished
    from engine_helpers import spec_checkout
    path = project_with(project, text=EXPLAIN)
    spec_checkout(project / "spec")
    disagree(box)
    box.rounds += [drops(), explains()]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, Net(True)))
    assert (result, reason) == ("failed", "not_agreed")
    (explained,) = finished(project, run_id)
    assert explained["output"]["explained"] is True


def test_an_explainer_whose_network_does_not_come_back_says_so_and_the_run_is_still_handed_back(project, box):
    from test_agreement_explain import EXPLAIN, disagree, finished
    from engine_helpers import spec_checkout
    path = project_with(project, text=EXPLAIN)
    spec_checkout(project / "spec")
    disagree(box)
    box.rounds += [drops()]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, Down()))
    assert (result, reason) == ("failed", "not_agreed")
    (explained,) = finished(project, run_id)
    assert (explained["output"]["explained"], explained["output"]["reason"]) == (False, "connection_lost")


def test_a_dropped_saboteur_is_tried_once_more_and_its_criterion_is_judged(project, box, monkeypatch):
    from airlock_engine.stages import sabotage
    from test_sabotage import SABOTAGE, finished, with_sabotage
    monkeypatch.setattr(sabotage.secrets, "randbits", lambda bits: 7)
    with_sabotage(project, SABOTAGE.replace("sample: 2", "sample: 1"))
    box.rounds += [commits("thing.py", "right"), drops(), commits("thing.py", "wrong", subject="tidy")]
    box.cards += [MET, {"AC-01": "not_met", "AC-02": "not_met"}]
    run_id, result, _ = control.start(project / "lanes.yaml", "toy", services=services(box, Net(True)))
    assert result == "passed"
    (sabotaged,) = finished(project, "sabotage")
    assert [each["result"] for each in sabotaged["output"]["tried"]] == ["caught"]
    assert [body["stage"] for kind, body in kinds(project, run_id, "network_back")] == ["sabotage"]
