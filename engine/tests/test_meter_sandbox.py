"""The meter, through real sandboxes and the real gateway, against a dummy model on the host. No model is
called and nothing is spent. These tests need the meter installed: registered at the gateway, with its login
service (Task 21). For as long as they run they stop the installed meter and run their own, with its books in a
temporary folder, on the ports the gateway knows; meter_swap puts the installed one back however the session
ends, or says loudly what to do. They wait in real time, for the engine's ticks and the meter's two minutes, so
the whole file takes about twenty minutes.

Every test that expects a refusal also sees a call get through first, so that none of them can pass with no
route to the dummy."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from airlock_sandbox import openshell, owners, paths, policies, session

from airlock_engine import control, forge
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.meter import client, install, store
from airlock_engine.sandboxes import Real
import meter_swap
from dummy_model import DummyModel
from test_sandbox_engine import Started, events, in_thread, leftovers, started, wait_for, worker_at_work  # noqa: F401
from test_sandbox_guard import rogue_project, worker_ends

pytestmark = pytest.mark.meter

# Task 1, check 4: the sandbox reaches the host by this name, with no allowed_ips line and no proxy variables;
# the stand-in's Python (/opt/python/cpython-3.14.7-linux-aarch64-gnu/bin/python3.14) is covered by this entry.
DUMMY_HOST = "host.openshell.internal"
DUMMY_EXTRA = ""
PYTHON_BIN = "/opt/python/**"
PORT = 18651
URL = f"http://{DUMMY_HOST}:{PORT}"
SCRIPTED = Path(__file__).parent / "scripted"


def route() -> str:
    """The test-only way out: the stand-in's Python may reach the dummy, on the same paths Claude Code may use."""
    (endpoint,) = json.loads(paths.PROFILE.read_text())["endpoints"]
    rules = "".join(f"          - allow: {json.dumps(each['allow'])}\n" for each in endpoint["rules"])
    return ("network_policies:\n  dummy:\n    endpoints:\n"
            f"      - host: {DUMMY_HOST}\n        port: {PORT}\n        protocol: rest\n        enforcement: enforce\n"
            f"{DUMMY_EXTRA}        rules:\n{rules}    binaries:\n      - path: {PYTHON_BIN}\n")


class Dummied(Real):
    def policy(self, meter: dict | None) -> str:
        return policies.worker(meter=meter, hosts=[DUMMY_HOST], extra=route())


def dummied() -> Services:
    return Services(sandboxes=Dummied(), forge=forge.for_repo("local"))


@pytest.fixture(scope="session")
def swap(tmp_path_factory):
    """The installed meter is stopped for the session and put back afterwards. Andy agreed to this in Task 21.
    The way back is registered before anything is stopped; see meter_swap."""
    machine = install.Machine()
    real = meter_swap.real_state(machine)
    if not meter_swap.installed(machine) or real is None:
        pytest.skip("the meter is not installed (registered at the gateway, with its login service): "
                    "these tests stand in for it and must put it back; see Task 21 and docs/meter.md")
    held = meter_swap.Swap(meter_swap.World(
        machine, real, pid_files=lambda: meter_swap.pid_files(tmp_path_factory.getbasetemp().parent)))
    try:
        held.begin()
        yield held
    finally:
        held.restore()
        if held.problem:
            pytest.fail(held.problem, pytrace=False)


@pytest.fixture
def meter(swap, tmp_path_factory):
    """A meter of the test's own, on the registered ports, with empty books and a clock that can be moved."""
    state = tmp_path_factory.mktemp("meter")
    own = swap.start(state)
    try:
        yield state
    finally:
        swap.stop(own)


@pytest.fixture
def model():
    with DummyModel(PORT) as held:
        yield held


def metered(tmp_path, do, *, ticket=50.0, hard=75.0, extra=(), search=True):
    budgets = f"budgets:    {{iterations: 3, ticket_usd: {ticket}, stage_minutes: 10, cap: meter, hard_usd: {hard}}}"

    def lane(text: str) -> str:
        text = text.replace("budgets:    {iterations: 3, ticket_usd: 2.00, stage_minutes: 10}", budgets)
        return text if search else text.replace("    budgets:", "    web_search: false\n    budgets:")

    return rogue_project(tmp_path, do, extra=("--url", URL, *extra), lane=lane)


def faults(project) -> list[tuple[str, str]]:
    return [(e.body["kind"], e.body["response"]) for e in events(project) if e.kind == "fault"]


def run_key(project: Path, run_id: str = "T-001-1") -> str:
    """The run's key to the meter, as the ledger keeps it: never made from the run id alone."""
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        (key,) = {e.body["meter_key"] for e in ledger.events(run_id) if e.kind == "run_started"}
    finally:
        ledger.close()
    return f"{key}:{run_id}"


def trajectory(project: Path) -> str:
    return "".join(each.read_text() for each in (project / ".airlock" / "runs" / "T-001-1").glob("trajectory-*.jsonl"))


def test_what_the_meter_counts_stops_a_ticket_whose_stream_says_almost_nothing(tmp_path, started, meter, model):
    project = metered(tmp_path, "call", ticket=0.50, hard=1.00)
    started.projects.append(project)
    _, result, reason = control.start(project / "lanes.yaml", "toy", services=dummied())
    # The engine's own check on the meter's figure, or the meter's wall: either way a call was counted, not lost.
    assert result == "failed" and reason.startswith(("over_budget: ticket_usd", "over_budget: refused at the gateway: "
                                                                                "spend_cap_exceeded"))
    assert faults(project) == [("over_budget", "fail")]
    ((signal, ended_by, cost, _),) = worker_ends(project)
    # Five cents a call. The engine asks the meter every 30 seconds; the meter's own wall is at one dollar.
    assert signal is None and ended_by in ("budget", "denied") and 0.50 <= cost <= 1.05
    print(f"cost {cost}, calls {model.calls()}, meter {client.total(run_key(project))}, ended by {ended_by}")
    assert 10 <= model.calls() <= 21 and client.total(run_key(project)) <= 1.05   # 0.50 is ten calls that got through
    assert leftovers(project) == set()


def test_a_second_caller_the_stream_never_reports_cannot_take_the_ticket_past_its_hard_cap(tmp_path, started, meter, model):
    project = metered(tmp_path, "second", ticket=0.50, hard=0.75)
    started.projects.append(project)
    _, result, reason = control.start(project / "lanes.yaml", "toy", services=dummied())
    assert result == "failed" and reason.startswith(("over_budget: ticket_usd", "over_budget: refused at the gateway: "
                                                                                "spend_cap_exceeded"))
    assert faults(project) == [("over_budget", "fail")]
    # Two callers, so two calls may be in flight at the cap: fourteen booked, then two let in. At least ten got
    # through, or the engine's check at 0.50 could not have tripped.
    assert 10 <= model.calls() <= 16 and leftovers(project) == set()


def test_a_worker_whose_engine_was_killed_stops_reaching_the_api_within_two_minutes(tmp_path, started, meter, model):
    project = metered(tmp_path, "call")
    started.projects.append(project)
    proc = subprocess.Popen([sys.executable, str(SCRIPTED / "run_metered.py"), str(project / "lanes.yaml")],
                            stdout=subprocess.DEVNULL)
    started.processes.append(proc)
    try:
        name = worker_at_work(project)                           # up to five minutes: the sandbox is created
        wait_for(lambda: model.calls() >= 5, seconds=120)        # the stand-in is calling through the meter
    finally:
        proc.kill()
        proc.wait()
    killed = time.monotonic()
    # The engine's last beat was at most one tick before the kill. Two minutes after it the meter refuses the
    # sandbox's calls and the sandbox's own supervisor ends the worker; this test cannot tell which came first.
    # Wait for the calls to have stopped for 20 seconds.
    wait_for(lambda: model.hits and time.monotonic() - model.hits[-1][0] > 20, seconds=session.STALE_AFTER_S + 60)
    last = model.hits[-1][0]
    assert last - killed < session.STALE_AFTER_S + 15            # no call got through after the heartbeat went stale
    assert name in owners.strays(openshell.names())              # the sandbox is a stray for the next run to sweep
    openshell.delete(name)


def test_the_daily_limit_stops_every_ticket_and_each_resumes_once_the_day_has_turned(tmp_path, started, meter, model):
    one, two = metered(tmp_path / "a", "call", extra=("--calls", "4")), metered(tmp_path / "b", "call", extra=("--calls", "4"))
    started.projects += [one, two]
    books = store.Store(meter)
    books.add("someone:elses", "airlock-worker-0000", 0.40)      # the day so far, from another lane
    books.set_daily(0.45)
    books.close()
    outcomes = [in_thread(started, project, dummied()) for project in (one, two)]
    for each in outcomes:
        each["thread"].join(900)                                 # both runs, each with its own sandboxes
    for each in outcomes:
        if "error" in each:
            raise each["error"]
        _, result, reason = each["result"]
        assert result == "stopped" and reason.startswith("daily_limit: refused at the gateway: daily_cap_exceeded")
    assert 1 <= model.calls() <= 2                               # one call fitted under the limit, perhaps one in flight
    with pytest.raises(control.CannotStart, match="daily limit is reached"):
        control.resume(one / "lanes.yaml", "T-001-1", services=dummied())
    client.set_clock(24 * 3600)                                  # the next day; the limit is unchanged
    before = model.calls()
    for project in (one, two):
        assert control.resume(project / "lanes.yaml", "T-001-1", services=dummied()) == ("passed", "")
    # The new day holds the two resumed tickets' four calls each at five cents, and nothing from the day before.
    assert model.calls() == before + 8 and client.status()["today_usd"] == pytest.approx(2 * 4 * 0.05)
    assert leftovers(one) | leftovers(two) == set()


@pytest.mark.parametrize("search, tool", [(False, "web_search_20260209"), (True, "web_fetch_20260209"),
                                          (True, "code_execution_20260521")])
def test_a_server_side_tool_the_lane_does_not_allow_never_reaches_the_api(tmp_path, started, meter, model, search, tool):
    project = metered(tmp_path, "tool", extra=("--tool", tool), search=search)
    started.projects.append(project)
    _, result, reason = control.start(project / "lanes.yaml", "toy", services=dummied())
    # Three workers tried; the meter refused each one's call for the tool.
    assert result == "stopped" and reason == "worker_crashed: refused at the gateway: server_tool_refused"
    assert faults(project) == [("worker_crashed", "fresh_worker")] * 2 + [("worker_crashed", "stop")]
    # Each worker's plain call first went through to the dummy; no call asking for the tool did, and the meter
    # holds output back until a body has passed, so a refused one does not even open a connection to it.
    assert model.calls() == 3 and [each.get("tools") for each in model.asked] == [None] * 3
    assert model.aborted == [], model.aborted
    assert leftovers(project) == set()


def test_on_a_lane_with_search_on_a_search_goes_through_and_is_counted_at_the_gateway_and_in_the_ledger(
        tmp_path, started, meter, model):
    model.searches_a_call = 1
    project = metered(tmp_path, "tool")
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy", services=dummied())[1] == "passed"
    assert model.calls() == 2                                    # a plain call, then one with web search
    assert client.total(run_key(project)) == pytest.approx(2 * model.usd_a_call + 0.01)   # the calls, and one search
    searches = [e.body["searches"] for e in events(project) if e.kind == "stage_finished" and e.body["stage"] == "implement"]
    assert searches == [1] and leftovers(project) == set()


def test_a_path_outside_the_list_is_refused_by_the_gateway_and_never_reaches_the_api(tmp_path, started, meter, model):
    project = metered(tmp_path, "files")
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy", services=dummied())[1] == "passed"
    # The call on the allowed path got through, so the route works and the refusal was the gateway's.
    assert "probe files=403" in trajectory(project) and "messages=200" in trajectory(project)
    assert [path for _, _, path in model.hits] == ["/v1/messages"]


def test_a_model_reply_the_meter_cannot_count_stops_the_run_and_every_later_call_of_it_is_refused(
        tmp_path, started, meter, model):
    model.uncountable = 1                                        # the first reply goes whole, and is not counted
    project = metered(tmp_path, "twice")
    started.projects.append(project)
    _, result, reason = control.start(project / "lanes.yaml", "toy", services=dummied())
    assert result == "stopped" and reason.startswith("meter_fault: refused at the gateway: reply_not_countable; ")
    assert faults(project) == [("meter_fault", "stop")]
    # The first call reached the dummy (so the route works) and its reply was withheld; the second, countable or
    # not, never left the gateway.
    assert model.calls() == 1
    assert "second=403 middleware_denied reply_not_countable" in trajectory(project)
    assert "first=200" not in trajectory(project)
    print("what the stand-in was told of the withheld reply:", trajectory(project).split("first=")[1].split(" second=")[0])
    key = run_key(project)
    assert client.status()["runs"][key]["stopped"] == "reply_not_countable"
    with pytest.raises(control.CannotStart, match="the meter has stopped run T-001-1"):
        control.resume(project / "lanes.yaml", "T-001-1", services=dummied())
    assert leftovers(project) == set()
