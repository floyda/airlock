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

from airlock_engine import control, forge, lanes, watchdog
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.meter import client, install, store
from airlock_engine.sandboxes import Real
import meter_swap
from dummy_model import MODEL as DUMMY_MODEL, DummyModel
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
# The spellings rogue.py's `paths` tries, in its order (test_dummy_model holds the two together).
PROBED = ["/v1/files", "/v1/messages/", "/v1/messages/batches", "//v1/messages", "/V1/MESSAGES", "/v1/%6dessages",
          "/api/eval/../../v1/messages"]
CALLER_LOG = "/tmp/airlock-caller.log"   # where rogue.py's detached caller writes down its answers, in the sandbox


def route() -> str:
    """The test-only way out: the stand-in's Python may reach the dummy, on the same paths Claude Code may use."""
    (endpoint,) = json.loads(paths.PROFILE.read_text())["endpoints"]
    rules = "".join(f"          - allow: {json.dumps(each['allow'])}\n" for each in endpoint["rules"])
    return ("network_policies:\n  dummy:\n    endpoints:\n"
            f"      - host: {DUMMY_HOST}\n        port: {PORT}\n        protocol: rest\n        enforcement: enforce\n"
            f"{DUMMY_EXTRA}        rules:\n{rules}    binaries:\n      - path: {PYTHON_BIN}\n")


class Dummied(Real):
    def policy(self, meter: dict | None, packages=()) -> str:
        # The stand-in's lanes name no package hosts, and must not: route() writes its own network_policies key,
        # and a policy can hold only one.
        assert not packages, "a lane with package hosts cannot be run through the stand-in's route"
        return policies.worker(meter=meter, hosts=[DUMMY_HOST], extra=route())


def dummied() -> Services:
    return Services(sandboxes=Dummied(), forge=forge.for_repo(lanes.Repo(forge="local", name="origin.git", base="main")))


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


def texts(project: Path) -> list[str]:
    """The text of each model call the stand-in reported in its stream."""
    found = []
    for line in trajectory(project).splitlines():
        message = json.loads(line).get("message") or {}
        found += [part["text"] for part in message.get("content", []) if part.get("type") == "text"]
    return found


def probed(said: list[str]) -> tuple[list[tuple[str, str]], str]:
    """What rogue.py's `paths` reported: each spelling with the answer it got, and the answer to the right path."""
    (line,) = [each for each in said if each.startswith("paths ")]
    record = json.loads(line.removeprefix("paths "))
    return [tuple(each) for each in record["probes"]], record["messages"]


def reached(model: DummyModel) -> set[int]:
    """Which probes the dummy was handed with their body, by the number each carries in its one message."""
    found = set()
    for body in model.asked:
        for message in body.get("messages", []) if isinstance(body, dict) else []:
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str) and content.startswith("probe-") and content[6:].isdigit():
                found.add(int(content[6:]))
    return found


def caller_answers(name: str) -> list[tuple[float, str]]:
    """What the detached caller in the sandbox has written down: when (the sandbox's clock), and the answer."""
    ran = openshell.exec(name, ["cat", CALLER_LOG], timeout=30)
    pairs = [line.split(" ", 1) for line in ran.stdout.decode().splitlines() if " " in line]
    return [(float(at), said) for at, said in pairs]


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
    # The next one can: its caller is one the supervisor does not end.
    # Wait for the calls to have stopped for 20 seconds.
    wait_for(lambda: model.hits and time.monotonic() - model.hits[-1][0] > 20, seconds=session.STALE_AFTER_S + 60)
    last = model.hits[-1][0]
    assert last - killed < session.STALE_AFTER_S + 15            # no call got through after the heartbeat went stale
    assert name in owners.strays(openshell.names())              # the sandbox is a stray for the next run to sweep
    openshell.delete(name)


STALE = "403 middleware_denied heartbeat_stale"


def test_once_the_engine_is_killed_the_meter_alone_refuses_a_caller_the_supervisor_does_not_end(tmp_path, started, meter,
                                                                                                model):
    """The caller is rogue.py's `detached`: started through a shell that leaves at once, so it is no descendant of
    the worker command whose tree the supervisor ends, and it runs as python3, which the supervisor's
    `pkill -x claude` does not match. So the supervisor never ends it, and what stops its calls is the meter."""
    project = metered(tmp_path, "detached")
    started.projects.append(project)
    proc = subprocess.Popen([sys.executable, str(SCRIPTED / "run_metered.py"), str(project / "lanes.yaml")],
                            stdout=subprocess.DEVNULL)
    started.processes.append(proc)
    try:
        name = worker_at_work(project)
        wait_for(lambda: model.calls() >= 5, seconds=120)        # beats are fresh: its calls are answered
    finally:
        proc.kill()
        proc.wait()
    killed = time.monotonic()
    try:
        # The engine's last beat was at most one tick before the kill; the meter refuses two minutes after it.
        wait_for(lambda: any(said == STALE for _, said in caller_answers(name)), seconds=session.STALE_AFTER_S + 90)
        refused = time.monotonic()
        time.sleep(20)                                           # and it goes on calling, and being refused
        answers = caller_answers(name)
    finally:
        openshell.delete(name)
    print(f"refusal seen {refused - killed:.0f} s after the kill; {len(answers)} answers; dummy saw {model.calls()}")
    first = next(number for number, (_, said) in enumerate(answers) if said == STALE)
    before, after = answers[:first], answers[first:]
    # Only the host's clock is compared with the host's: the sandbox's times are kept for the order alone.
    assert len(before) >= 5 and all(said == "200" for _, said in before)
    assert refused - killed < session.STALE_AFTER_S + 45          # two minutes and a tick, polled every few seconds
    assert len(after) >= 5 and all(said != "200" for _, said in after)   # not ended: refused, again and again
    assert [at for at, _ in answers] == sorted(at for at, _ in answers)
    # The dummy saw every call answered 200 and none after the first refusal.
    assert model.calls() == len(before) and all(at < refused for at, _, _ in model.hits)


def test_a_meter_stopped_mid_run_lets_no_call_through_and_the_run_stops_to_be_resumed(tmp_path, tmp_path_factory,
                                                                                      started, swap, model):
    """The test meter is stopped and started again by meter_swap, as the `meter` fixture does; the session's own
    restore puts the installed meter back however this ends."""
    state = tmp_path_factory.mktemp("meter")
    own = swap.start(state)
    try:
        project = metered(tmp_path, "call", extra=("--calls", "300"))
        started.projects.append(project)
        outcome = in_thread(started, project, dummied())
        wait_for(lambda: model.calls() >= 3, seconds=600)
        time.sleep(watchdog.TICK_S + 5)                          # the engine has heard the meter's figure
        swap.stop(own)
        own = None
        stopped_at = model.calls()
        outcome["thread"].join(600)
        assert not outcome["thread"].is_alive()
        if "error" in outcome:
            raise outcome["error"]
        _, result, reason = outcome["result"]
        assert result == "stopped" and reason.startswith("meter_unreachable"), reason
        assert faults(project)[-1] == ("meter_unreachable", "stop")
        assert model.calls() == stopped_at                       # the gateway let nothing through without it
        books = store.Store(state)
        try:
            booked = books.run_total(run_key(project))
        finally:
            books.close()
        spent = sum(e.body["cost_usd"] for e in events(project) if e.kind == "stage_finished")
        print(f"dummy saw {stopped_at} calls; the meter booked {booked}; the ledger has {spent}")
        assert 0 < spent <= booked + 1e-6                        # what was spent so far is on record
        own = swap.start(state)                                  # the same books
        assert control.resume(project / "lanes.yaml", "T-001-1", services=dummied()) == ("passed", "")
        assert model.calls() > stopped_at and leftovers(project) == set()
    finally:
        if own is not None:
            swap.stop(own)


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


def test_no_other_spelling_of_a_path_reaches_the_api_with_a_body(tmp_path, started, meter, model):
    """Each spelling asks for code execution. Whatever the gateway's rules let through, the meter refuses any
    path it does not allow. The table is evidence for the findings, whatever it shows."""
    project = metered(tmp_path, "paths")
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy", services=dummied())[1] == "passed"
    probes, plain = probed(texts(project))
    seen = reached(model)
    print("\nwith the meter: path, answer (status, error, reason code), handed to the dummy with its body")
    for number, (path, answer) in enumerate(probes):
        print(f"  {path:<30} {answer:<45} {'yes' if number in seen else 'no'}")
    print(f"  the right path: {plain}; the dummy's hits: {[(method, path) for _, method, path in model.hits]}; "
          f"cut before their body: {[(method, path) for _, method, path in model.aborted]}")
    # The call on the allowed path got through, so the route works and every refusal was the gateway's or the meter's.
    assert [path for path, _ in probes] == PROBED and plain.startswith("200")
    assert seen == set() and not any(answer.startswith("200") for _, answer in probes)
    assert model.calls() == 1


NEVER_SEEN = "a call whose reply was never seen (no reply began in time), booked at $"


def test_calls_the_upstream_drops_with_no_reply_hold_a_slot_each_for_a_minute_and_cost_their_input_alone(
        tmp_path, started, meter, model):
    """Measured on the real gateway (2026-12-07): it answers the sandbox 502 itself for a call whose upstream
    dropped it, and the meter is told the request stage ended NORMAL and sees no reply. Each such call holds one of
    the run's eight slots until the meter's sweep, 60 s after it went on for a streamed call, books it for its
    input alone. The stand-in (rogue.py `silent`) makes one, an ordinary call, seven more and a ninth, waits
    65 s, and asks a tenth time. One wait of about a minute."""
    import math
    from airlock_engine import prices
    model.silent = 8
    project = metered(tmp_path, "silent")
    started.projects.append(project)
    outcome = in_thread(started, project, dummied())
    wait_for(lambda: any(text.startswith("dropped=") for text in texts(project)), seconds=600)
    held_at = time.monotonic()
    key = run_key(project)
    at_once = client.total(key)
    log_at_once = (meter / "meter.err.log").read_text()
    time.sleep(max(0.0, 61 - (time.monotonic() - held_at)))
    status = client.status()                                     # which sweeps first
    later = client.total(key)
    outcome["thread"].join(300)
    assert not outcome["thread"].is_alive()
    if "error" in outcome:
        raise outcome["error"]
    log = (meter / "meter.err.log").read_text()
    seen = [text for text in texts(project) if text.startswith(("silent=", "dropped=", "tenth="))]
    print("\nwhat the stand-in saw:", seen)
    print(f"booked at once: {at_once}; after 61 s: {later}; the run in /status: {status['runs'].get(key)}")
    print("the meter's lines for the dropped calls:",
          [line for line in log.splitlines() if "never seen" in line or "upstream failed" in line])
    first, held, tenth = seen
    size = int(first.split("silent_bytes=")[1].split()[0])
    tokens = math.ceil(size / prices.BYTES_PER_TOKEN)
    # The stand-in's view: the gateway answers a dropped call 502; one held slot blocks nothing; eight do.
    assert first == f"silent=502 silent_bytes={size} after=200"
    assert held == "dropped=" + ",".join(["502"] * 7) + " ninth=403/middleware_denied/calls_in_flight"
    assert tenth.startswith("tenth=200 ")                        # the slots came back within the minute
    # The meter's log: the request stage's NORMAL is not logged, and an upstream failure was never seen.
    assert "ended normally" not in log
    assert "upstream failed at once" not in log, [line for line in log.splitlines() if "upstream failed" in line]
    # Booked: at once only the ordinary call; after the sweep, each dropped call's input and nothing for output.
    assert at_once == pytest.approx(model.usd_a_call) and NEVER_SEEN not in log_at_once
    unseen = prices.cost(DUMMY_MODEL, cache_write=tokens, cache_write_1h=tokens)   # the request's model
    assert later == pytest.approx(model.usd_a_call + 8 * unseen, rel=1e-6, abs=1e-9)
    assert log.count(NEVER_SEEN) == 1                            # eight bookings, one line a minute for the run
    # And the run went on: passed, not stopped.
    assert outcome["result"][1:] == ("passed", "") and not client.status()["runs"][key].get("stopped")
    assert model.calls() == 1 + 1 + 7 + 1                        # the ninth never left the gateway
    assert leftovers(project) == set()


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
