"""The meter's service, driven as the gateway and a sandbox's supervisor drive it, in one process."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request

import grpc
import pytest
from google.protobuf import json_format, struct_pb2

from airlock_engine import prices
from airlock_engine.meter import client, rules, service, store
from airlock_engine.meter.pb import supervisor_middleware_pb2 as pb
from airlock_engine.meter.pb import supervisor_middleware_pb2_grpc as rpc
from test_meter_rules import EXPECTED, FETCH, SEARCH, SEARCHED, SERVER, STREAM, with_searches

SANDBOX, KEY = "airlock-worker-aa11", "p:T-001-1"
IDS = iter(range(10 ** 9))      # the gateway gives each request an id of its own
DUPLEX = [pb.HTTP_BODY_MODE_DUPLEX]


class Gateway:
    """Plays the supervisor's side of the protocol."""

    def __init__(self, port: int) -> None:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}", options=[("grpc.max_send_message_length", 5 << 20),
                                                                       ("grpc.max_receive_message_length", 5 << 20)])
        self.base, self.hooks = rpc.SupervisorMiddlewareStub(channel), rpc.HttpHooksStub(channel)

    @staticmethod
    def _config(hard_usd, search=None):
        """A worker policy's config for the meter; `search` None leaves `web_search` out, as an older policy would."""
        config = {"run_key": KEY, "hard_usd": hard_usd} | ({} if search is None else {"web_search": search})
        return json_format.ParseDict(config, struct_pb2.Struct())

    def request(self, method="POST", path="/v1/messages", body=None, *, sandbox=SANDBOX, hard_usd=3.0, modes=DUPLEX,
                search=None, query="", request_id=None):
        """What became of a request: ("deny", reason code), or ("pass", the bytes sent on upstream)."""
        request_id = f"q{next(IDS)}" if request_id is None else request_id

        def events():
            yield pb.HttpRequestHookEvent(preflight=pb.HttpRequestHookPreflight(
                context=pb.RequestContext(request_id=request_id, sandbox_id="id", sandbox=sandbox),
                config=self._config(hard_usd, search),
                permitted_body_modes=modes,
                request=pb.HttpRequestPreflightHead(target=pb.HttpRequestTarget(method=method, path=path, query=query,
                                                                                 host="api.anthropic.com"))))
            if body is not None:
                yield pb.HttpRequestHookEvent(begin=pb.HttpBegin())
                for start in range(0, len(body), 65536):
                    yield pb.HttpRequestHookEvent(input_chunk=pb.HttpInputChunk(data=body[start:start + 65536]))
                yield pb.HttpRequestHookEvent(input_end=pb.HttpInputEnd())
        return self._outcome(self.hooks.EvaluateHttpRequestHook(events()), "deny")

    def response(self, body, *, path="/v1/messages", content_type="text/event-stream", modes=DUPLEX, hard_usd=3.0,
                 status=200, request_id="r"):
        def events():
            yield pb.HttpResponseHookEvent(preflight=pb.HttpResponseHookPreflight(
                context=pb.RequestContext(request_id=request_id, sandbox_id="id", sandbox=SANDBOX), config=self._config(hard_usd),
                permitted_body_modes=modes,
                response=pb.HttpResponsePreflightHead(status_code=status, target=pb.HttpRequestTarget(method="POST", path=path),
                                                      headers=[pb.HttpHeader(name="Content-Type", value=content_type)])))
            yield pb.HttpResponseHookEvent(begin=pb.HttpBegin())
            for start in range(0, len(body), 100):
                yield pb.HttpResponseHookEvent(input_chunk=pb.HttpInputChunk(data=body[start:start + 100]))
            yield pb.HttpResponseHookEvent(input_end=pb.HttpInputEnd())
        return self._outcome(self.hooks.EvaluateHttpResponseHook(events()), "block_delivery")

    def _outcome(self, results, refusal):
        """What became of the exchange; `self.sent` keeps the bytes that went on, refused or not."""
        sent = self.sent = b""
        try:
            for result in results:
                kind = result.WhichOneof("result")
                if kind == refusal:
                    return "deny", getattr(result, refusal).diagnostics.reason_code
                if kind == "output_chunk":
                    assert len(result.output_chunk.data) <= 65536
                    sent += result.output_chunk.data
                    self.sent = sent
                if kind == "finish" or (kind == "preflight_result" and result.preflight_result.HasField("continue_without_body")):
                    return "pass", sent
        except grpc.RpcError as exc:      # the service ended the exchange once it had decided
            if exc.code() != grpc.StatusCode.CANCELLED:
                raise
        return "pass", sent


@pytest.fixture(autouse=True)
def installed(tmp_path_factory, monkeypatch):
    """`airlock meter status` looks at the installed login service. Here it sees a temporary machine with none,
    never this machine's own; `installed(kind)` gives it a plist whose interpreter loads the meter ("loads"),
    cannot ("broken"), or is not there ("missing")."""
    from airlock_engine.meter import install
    folder = tmp_path_factory.mktemp("machine")
    real = install.Machine
    monkeypatch.setattr(install, "Machine", lambda: real(
        gateway_config=folder / "gateway.toml", agents=folder / "LaunchAgents", run=lambda argv: 1,
        meter_up=lambda: False, gateway_up=lambda: False, wait_s=0.1, checkout=folder, ports_free=lambda: True))

    def give(kind: str) -> None:
        import plistlib
        program = folder / f"python3-{kind}"
        if kind != "missing":
            program.write_text("#!/bin/sh\nexit 0\n" if kind == "loads" else
                               "#!/bin/sh\necho \"ModuleNotFoundError: No module named 'grpc'\" >&2\nexit 1\n")
            program.chmod(0o755)
        (folder / "LaunchAgents").mkdir(exist_ok=True)
        (folder / "LaunchAgents" / f"{install.LABEL}.plist").write_bytes(plistlib.dumps(
            {"Label": install.LABEL, "ProgramArguments": [str(program), "-m", "airlock_engine.cli", "meter", "serve"]}))
    return give


@pytest.fixture
def meter(tmp_path, monkeypatch):
    books = store.Store(tmp_path)
    # Ticks that stand still: a stream cut here is booked for what it showed, not for the time the test took.
    ticks = [0.0]
    running = service.start(books, grpc_address="127.0.0.1:0", control_address="127.0.0.1:0", test_clock=True,
                            ticks=lambda: ticks[0])
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", f"http://127.0.0.1:{running.control_port}")
    try:
        gateway = Gateway(running.grpc_port)
        gateway.meter, gateway.ticks = running.hooks, ticks
        yield gateway
    finally:
        running.stop()
        books.close()


def ask(body=None, **over) -> bytes:
    return json.dumps({"model": "claude-sonnet-5-5", "max_tokens": 16, "messages": [{"role": "user", "content": body or "x"}]} | over).encode()


def test_the_service_describes_itself_as_the_gateway_expects(meter):
    said = meter.base.Describe(pb.MiddlewareDescribeRequest())
    pairs = {(each.operation, each.phase): each.max_payload_bytes for each in said.bindings}
    assert pairs == {(pb.SUPERVISOR_MIDDLEWARE_OPERATION_HTTP_REQUEST, pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_CREDENTIALS): 4 << 20,
                     (pb.SUPERVISOR_MIDDLEWARE_OPERATION_HTTP_RESPONSE, pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_RETURN): 4 << 20}
    assert said.extension.protocol_version.major == 1
    assert "openshell.supervisor-middleware.http-hooks" in said.extension.required_capabilities
    good = meter.base.ValidateConfig(pb.ValidateConfigRequest(config=Gateway._config(3.0)))
    bad = meter.base.ValidateConfig(pb.ValidateConfigRequest(config=json_format.ParseDict({"run_key": "x"}, struct_pb2.Struct())))
    assert good.valid is True and bad.valid is False and "hard_usd" in bad.reason


def test_a_sandbox_nobody_named_is_refused_and_one_the_engine_named_is_let_through(meter):
    assert meter.request("GET", "/api/hello") == ("deny", "unknown_sandbox")
    client.beat(SANDBOX, KEY)
    assert meter.request("GET", "/api/hello") == ("pass", b"")              # start-up calls pass with no body read
    assert meter.request(body=ask()) == ("pass", ask())
    assert meter.request(body=ask(), sandbox="airlock-worker-zz99") == ("deny", "unknown_sandbox")


def test_a_large_body_goes_on_upstream_byte_for_byte_only_after_it_was_checked(meter):
    client.beat(SANDBOX, KEY)
    big = ask("y" * 3_000_000)
    assert meter.request(body=big) == ("pass", big)


@pytest.mark.parametrize("body, modes, search, reason", [
    (ask(tools=[SEARCH]), DUPLEX, None, "server_tool_refused"),          # a policy that says nothing: search is off
    (ask(tools=[SEARCH]), DUPLEX, False, "server_tool_refused"),
    (ask(tools=[FETCH]), DUPLEX, True, "server_tool_refused"),           # web fetch is never allowed
    (ask(tools=[SEARCH, FETCH]), DUPLEX, True, "server_tool_refused"),
    (ask(tools=[SEARCH], mcp_servers=[SERVER]), DUPLEX, True, "mcp_server_refused"),
    (ask(mcp_servers=[SERVER]), DUPLEX, None, "mcp_server_refused"),
    (ask(model="mystery"), DUPLEX, None, "model_unpriced"),
    (ask(speed="fast"), DUPLEX, None, "body_field_refused"),
    (b"\x1f\x8b not json", DUPLEX, None, "body_unreadable"),
    (None, [], None, "body_not_inspectable"),
])
def test_a_request_that_asks_for_more_than_a_worker_may_have_is_refused(meter, body, modes, search, reason):
    client.beat(SANDBOX, KEY)
    assert meter.request(body=body, modes=modes, search=search) == ("deny", reason)


def test_a_lane_with_search_on_may_ask_for_web_search_and_each_search_is_counted(meter):
    client.beat(SANDBOX, KEY)
    asked = ask(tools=[{"name": "Bash"}, SEARCH])
    assert meter.request(body=asked, search=True) == ("pass", asked)
    assert meter.response(SEARCHED) == ("pass", SEARCHED)
    assert client.total(KEY) == pytest.approx(EXPECTED + 0.03)


def test_a_reply_whose_searches_cannot_be_counted_is_not_delivered(meter):
    client.beat(SANDBOX, KEY)
    assert meter.response(with_searches(b'{"web_search_requests":"3"}')) == ("deny", "reply_not_countable")
    assert client.total(KEY) == pytest.approx(EXPECTED)         # what could be read is still counted


def test_a_reply_is_counted_as_it_passes_and_the_tickets_cap_then_refuses(meter):
    client.beat(SANDBOX, KEY)
    assert meter.response(STREAM) == ("pass", STREAM)
    assert client.total(KEY) == pytest.approx(EXPECTED)
    assert meter.request(body=ask(), hard_usd=EXPECTED / 2) == ("deny", "spend_cap_exceeded")
    assert meter.request(body=ask(), hard_usd=3.0) == ("pass", ask())
    said = client.status()
    assert said["today_usd"] == pytest.approx(EXPECTED) and said["daily_usd"] is None
    assert said["runs"] == {KEY: {"usd": pytest.approx(EXPECTED), "total_usd": pytest.approx(EXPECTED), "hard_usd": 3.0,
                                  "stopped": None}}   # the cap its policy last carried


def test_a_reply_that_cannot_be_read_is_not_delivered_and_other_paths_pass_uncounted(meter):
    client.beat(SANDBOX, KEY)
    assert meter.response(STREAM, modes=[]) == ("deny", "reply_not_countable")
    assert meter.response(b'{"ok": true}', path="/api/hello", content_type="application/json") == ("pass", b'{"ok": true}')
    assert client.total(KEY) == 0.0
    assert meter.response(b"not json", content_type="application/json") == ("deny", "reply_not_countable")
    assert meter.response(b"", content_type="application/json") == ("deny", "reply_not_countable")
    assert client.total(KEY) == 0.0
    assert meter.response(STREAM + b"data: {cut\n\n") == ("deny", "reply_not_countable")
    assert client.total(KEY) == pytest.approx(EXPECTED)          # what could be read is counted all the same
    assert meter.request(body=ask()) == ("deny", "reply_not_countable")     # the first reply above stopped the run


def test_a_reply_offered_unreadable_stops_its_run_for_as_long_as_the_meter_runs(meter, capsys):
    """The API has billed a reply the meter could not read, so the run's spend is no longer known: it is stopped,
    and said so once, with no body."""
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    assert meter.response(STOPPED, modes=[]) == ("deny", "reply_not_countable") and meter.sent == b""
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and all(each in said for each in (KEY, SANDBOX, "reply_not_countable", "200"))
    assert meter.request(body=ask()) == ("deny", "reply_not_countable")
    assert meter.request("GET", "/api/hello") == ("deny", "reply_not_countable")
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask()) == ("deny", "reply_not_countable")      # a heartbeat does not lift it
    assert capsys.readouterr().err == ""                                     # said once


def test_a_stream_found_unreadable_is_cut_off_there_and_its_run_is_stopped(meter, capsys):
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    bad = STREAM + b"data: {cut\n\n" + STOPPED[len(STREAM):]
    assert meter.response(bad) == ("deny", "reply_not_countable")
    shown = bad.index(b"{cut\n") + len(b"{cut")          # the line end that shows the event cannot be read
    assert meter.sent == bad[:shown // 100 * 100]        # the pieces before the one that showed it, and none after
    assert client.total(KEY) == pytest.approx(EXPECTED)  # what was read is booked
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "reply_not_countable" in said and KEY in said and "{cut" not in said
    assert meter.request(body=ask()) == ("deny", "reply_not_countable")
    assert meter.response(STOPPED) == ("pass", STOPPED)  # a reply to a call let through earlier is still counted
    assert client.total(KEY) == pytest.approx(2 * EXPECTED)


def test_the_daily_limit_and_the_clock(meter, tmp_path):
    client.beat(SANDBOX, KEY)
    meter.response(STREAM)
    held = store.Store(tmp_path)
    held.set_daily(EXPECTED / 2)
    held.close()
    assert meter.request(body=ask()) == ("deny", "daily_cap_exceeded")
    client.set_clock(24 * 3600)                                   # tomorrow
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask()) == ("pass", ask()) and client.status()["today_usd"] == 0.0
    assert client.total(KEY) == pytest.approx(EXPECTED)           # the ticket's own total does not start again


def test_a_stale_heartbeat_refuses_until_the_engine_is_heard_from_again(meter):
    client.beat(SANDBOX, KEY)
    client.set_clock(rules.STALE_AFTER_S + 5)
    assert meter.request(body=ask()) == ("deny", "heartbeat_stale")
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask()) == ("pass", ask())


def test_the_clock_cannot_be_moved_on_a_meter_not_started_for_tests(tmp_path, monkeypatch):
    books = store.Store(tmp_path)
    running = service.start(books, grpc_address="127.0.0.1:0", control_address="127.0.0.1:0")
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", f"http://127.0.0.1:{running.control_port}")
    try:
        with pytest.raises(client.MeterDown):
            client.set_clock(3600)
        assert books.offset_s == 0.0
    finally:
        running.stop()
        books.close()


def test_a_meter_that_is_not_there_is_meter_down_and_never_a_traceback(monkeypatch):
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", "http://127.0.0.1:9")
    for call in (client.status, lambda: client.total(KEY), lambda: client.beat(SANDBOX, KEY)):
        with pytest.raises(client.MeterDown):
            call()


def test_the_limit_command_writes_the_meters_config_and_status_says_when_there_is_no_meter(tmp_path, monkeypatch, capsys):
    from airlock_engine import cli
    monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path))
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", "http://127.0.0.1:9")
    assert cli.main(["meter", "limit", "--daily", "40"]) == 0
    assert json.loads((tmp_path / "meter.json").read_text()) == {"daily_usd": 40.0}
    assert cli.main(["meter", "limit", "--daily", "none"]) == 0 and store.Store(tmp_path).daily_usd() is None
    assert cli.main(["meter", "limit", "--daily", "-3"]) == 2
    capsys.readouterr()
    assert cli.main(["meter", "status"]) == 2 and "not answering" in capsys.readouterr().err


def test_a_daily_limit_that_is_not_a_finite_number_is_refused_and_nothing_is_written(tmp_path, monkeypatch, capsys):
    from airlock_engine import cli
    monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path))
    for given in ("inf", "nan", "1e999", "-0.01", "forty"):
        assert cli.main(["meter", "limit", "--daily", given]) == 2
    assert not (tmp_path / "meter.json").exists()
    assert "0 or more" in capsys.readouterr().err

def test_status_prints_todays_total_and_both_kinds_of_limit(meter, tmp_path, capsys):
    from airlock_engine import cli
    client.beat(SANDBOX, KEY)
    meter.response(STREAM)
    meter.request(body=ask())
    store.Store(tmp_path).set_daily(40)
    assert cli.main(["meter", "status"]) == 0
    out = capsys.readouterr().out
    assert "daily limit: $40.00" in out and f"today: ${EXPECTED:.2f}" in out and "hard cap $3.00" in out and KEY in out


STOPPED = STREAM + b'event: message_stop\ndata: {"type":"message_stop"}\n\n'


def test_a_reply_offered_with_no_way_to_read_it_whole_is_not_delivered(meter):
    """The gateway offers no duplex when it cannot tell a reply's end from a cut connection (HTTP/1.0 with a
    content-length): such a reply could not be counted, so it is refused, not passed."""
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask(), modes=[pb.HTTP_BODY_MODE_WHOLE_BODY]) == ("deny", "body_not_inspectable")
    assert meter.response(STOPPED, modes=[pb.HTTP_BODY_MODE_WHOLE_BODY]) == ("deny", "reply_not_countable")
    assert client.total(KEY) == 0.0


def test_a_stream_cut_before_its_end_is_delivered_booked_and_logged_in_one_line_without_its_body(meter, capsys):
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    assert meter.response(STOPPED) == ("pass", STOPPED)
    assert capsys.readouterr().err == ""
    assert meter.response(STREAM) == ("pass", STREAM)           # no message_stop
    assert client.total(KEY) == pytest.approx(2 * EXPECTED)
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "cut" in said and KEY in said and "claude-sonnet" not in said and "hi" not in said


def test_a_reply_whose_exchange_ends_early_is_still_booked(meter):
    """The gateway may close the exchange with no input_end; what had passed by then is counted all the same."""
    client.beat(SANDBOX, KEY)

    def events():
        yield pb.HttpResponseHookEvent(preflight=pb.HttpResponseHookPreflight(
            context=pb.RequestContext(request_id="r", sandbox_id="id", sandbox=SANDBOX), config=Gateway._config(3.0),
            permitted_body_modes=DUPLEX,
            response=pb.HttpResponsePreflightHead(status_code=200, target=pb.HttpRequestTarget(method="POST", path="/v1/messages"),
                                                  headers=[pb.HttpHeader(name="Content-Type", value="text/event-stream")])))
        yield pb.HttpResponseHookEvent(begin=pb.HttpBegin())
        yield pb.HttpResponseHookEvent(input_chunk=pb.HttpInputChunk(data=STREAM))

    assert meter._outcome(meter.hooks.EvaluateHttpResponseHook(events()), "block_delivery") == ("pass", STREAM)
    deadline = time.monotonic() + 5
    while client.total(KEY) == 0.0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert client.total(KEY) == pytest.approx(EXPECTED)


def test_a_reply_that_could_not_be_booked_shuts_its_run_out_until_the_books_can_be_written(meter, monkeypatch, capsys):
    """Some of the reply has reached the worker by the time it is booked, so a failed booking is not let go: the
    run is refused (meter_fault) until what it owes is written, and that is said once, with no body."""
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    written = store.Store.add

    def broken(self, run_key, sandbox, usd):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store.Store, "add", broken)
    assert meter.response(STOPPED) == ("deny", "meter_fault")
    said = capsys.readouterr().err
    assert "meter_fault" in said and KEY in said and "claude-sonnet" not in said
    assert meter.request(body=ask()) == ("deny", "meter_fault")
    assert meter.request("GET", "/api/hello") == ("deny", "meter_fault")
    assert client.total(KEY) == 0.0
    monkeypatch.setattr(store.Store, "add", written)
    assert meter.request(body=ask()) == ("pass", ask())
    assert client.total(KEY) == pytest.approx(EXPECTED)          # what it owed was booked first
    assert meter.request(body=ask(), hard_usd=EXPECTED / 2) == ("deny", "spend_cap_exceeded")


class Surprise(Exception):
    """Something the hooks do not expect."""


def surprise(*args, **kwargs):
    raise Surprise("unexpected")


@pytest.mark.parametrize("where", ["searching", "read_body"])
def test_a_request_hook_that_meets_the_unexpected_refuses_by_its_own_hand(meter, monkeypatch, capsys, where):
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    monkeypatch.setattr(rules, where, surprise)
    assert meter.request(body=ask()) == ("deny", "meter_fault") and meter.sent == b""
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "Surprise" in said and "meter_fault" in said and "claude-sonnet" not in said


def test_a_reply_hook_that_meets_the_unexpected_stops_a_model_reply_and_its_run(meter, monkeypatch, capsys):
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    monkeypatch.setattr(rules.Usage, "feed", surprise)
    assert meter.response(STOPPED) == ("deny", "meter_fault") and meter.sent == b""
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "Surprise" in said and KEY in said and "claude-sonnet" not in said
    monkeypatch.undo()
    assert meter.request(body=ask()) == ("deny", "reply_not_countable")


def test_a_reply_hook_that_meets_the_unexpected_on_another_path_refuses_that_reply_only(meter, monkeypatch, capsys):
    client.beat(SANDBOX, KEY)
    capsys.readouterr()
    monkeypatch.setattr(rules.Usage, "feed", surprise)
    assert meter.response(b'{"ok": true}', path="/api/hello", content_type="application/json") == ("deny", "meter_fault")
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "Surprise" in said
    monkeypatch.undo()
    assert meter.request(body=ask()) == ("pass", ask())


def test_a_reply_cancelled_partway_is_booked_as_far_as_it_was_read_and_its_run_goes_on(meter, capsys):
    """An interrupted worker, or a dropped connection, cancels the exchange: that is not a fault of the meter's."""
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask(), request_id="r") == ("pass", ask()) and meter.meter.in_flight(KEY) == 1
    capsys.readouterr()
    let_go = threading.Event()

    def events():
        yield pb.HttpResponseHookEvent(preflight=pb.HttpResponseHookPreflight(
            context=pb.RequestContext(request_id="r", sandbox_id="id", sandbox=SANDBOX), config=Gateway._config(3.0),
            permitted_body_modes=DUPLEX,
            response=pb.HttpResponsePreflightHead(status_code=200, target=pb.HttpRequestTarget(method="POST", path="/v1/messages"),
                                                  headers=[pb.HttpHeader(name="Content-Type", value="text/event-stream")])))
        yield pb.HttpResponseHookEvent(begin=pb.HttpBegin())
        yield pb.HttpResponseHookEvent(input_chunk=pb.HttpInputChunk(data=STREAM))
        let_go.wait(10)                                  # the rest of the reply never comes

    call = meter.hooks.EvaluateHttpResponseHook(events())
    for result in call:
        if result.WhichOneof("result") == "output_chunk":
            break
    call.cancel()
    let_go.set()
    deadline = time.monotonic() + 5
    while client.total(KEY) == 0.0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert client.total(KEY) == pytest.approx(EXPECTED)
    time.sleep(0.2)                                      # anything the service would still do about it, done
    assert meter.meter.in_flight(KEY) == 0               # and the call is no longer in flight
    assert meter.request(body=ask()) == ("pass", ask())
    assert "reply_not_countable" not in capsys.readouterr().err


def test_running_airlock_without_the_meter_never_loads_grpc():
    code = ("import sys\nfrom airlock_engine import cli, control, checks\nimport airlock_engine.meter.client\n"
            "import airlock_engine.meter.store\nassert 'grpc' not in sys.modules, 'grpc was imported'\n")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stderr == ""


def test_a_metered_worker_policy_names_the_meter_and_carries_a_config_it_accepts():
    import yaml
    from airlock_sandbox import policies
    assert policies.METER == service.MIDDLEWARE           # repeated in the sandbox package, which has no engine
    for search in (True, False):
        text = policies.worker(meter={"run_key": "0123456789ab:T-001-1", "hard_usd": 3.0, "web_search": search})
        config = yaml.safe_load(text)["network_middlewares"][service.MIDDLEWARE]["config"]
        assert rules.config_problem(config) is None and rules.searching(config) is search


def test_status_says_which_runs_the_meter_has_stopped_and_why(meter, monkeypatch, capsys):
    from airlock_engine import cli
    client.beat(SANDBOX, KEY)
    written = store.Store.add

    def broken(self, run_key, sandbox, usd):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store.Store, "add", broken)
    assert meter.response(STOPPED) == ("deny", "meter_fault")
    # Nothing booked yet, and no request seen to carry a cap.
    assert client.status()["runs"] == {KEY: {"usd": 0.0, "total_usd": 0.0, "hard_usd": None, "stopped": "meter_fault"}}
    monkeypatch.setattr(store.Store, "add", written)
    # Asking is a chance to book what is owed: once the books can be written, the run is no longer stopped.
    assert client.status()["runs"] == {KEY: {"usd": pytest.approx(EXPECTED), "total_usd": pytest.approx(EXPECTED),
                                             "hard_usd": None, "stopped": None}}
    meter.request(body=ask())
    assert meter.response(STOPPED, modes=[]) == ("deny", "reply_not_countable")
    assert client.status()["runs"][KEY]["stopped"] == "reply_not_countable"
    capsys.readouterr()
    assert cli.main(["meter", "status"]) == 0
    (line,) = [each for each in capsys.readouterr().out.splitlines() if KEY in each]
    assert line.endswith("hard cap $3.00  stopped: reply_not_countable")


def test_status_names_the_folder_its_books_are_in_so_a_test_meter_is_told_from_the_installed_one(meter, tmp_path):
    assert client.status()["state"] == str(tmp_path)


def interleaved(tmp_path, body: bytes, search: bool = False) -> list[str]:
    """What the request hook takes and gives, in the order it does, driven in this thread."""
    books = store.Store(tmp_path)
    books.beat(SANDBOX, KEY)
    config = json_format.ParseDict({"run_key": KEY, "hard_usd": 3.0, "web_search": search}, struct_pb2.Struct())
    log: list[str] = []

    def events():
        for each in (pb.HttpRequestHookEvent(preflight=pb.HttpRequestHookPreflight(
                         context=pb.RequestContext(request_id="r", sandbox_id="id", sandbox=SANDBOX), config=config,
                         permitted_body_modes=DUPLEX, request=pb.HttpRequestPreflightHead(
                             target=pb.HttpRequestTarget(method="POST", path="/v1/messages", host="api.anthropic.com")))),
                     pb.HttpRequestHookEvent(begin=pb.HttpBegin()),
                     pb.HttpRequestHookEvent(input_chunk=pb.HttpInputChunk(data=body)),
                     pb.HttpRequestHookEvent(input_end=pb.HttpInputEnd())):
            log.append("in " + each.WhichOneof("event"))
            yield each

    for result in service.Hooks(books)._request(events()):
        log.append("out " + result.WhichOneof("result"))
    books.close()
    return log


def test_nothing_is_started_upstream_until_the_body_has_passed_its_check(tmp_path):
    """The gateway opens the upstream request once it is told output has started: a request refused on its body
    must not open one, so output starts only after the check."""
    assert interleaved(tmp_path, ask(tools=[FETCH]), search=True) == [
        "in preflight", "out preflight_result", "in begin", "in input_chunk", "in input_end", "out deny"]
    assert interleaved(tmp_path, ask()) == [
        "in preflight", "out preflight_result", "in begin", "in input_chunk", "in input_end",
        "out output_start", "out output_chunk", "out finish"]


def test_a_body_at_the_size_limit_still_goes_on_whole_once_output_starts_after_the_check(meter):
    client.beat(SANDBOX, KEY)
    big = ask("y" * (rules.MAX_BODY - 200))
    assert len(big) <= rules.MAX_BODY
    assert meter.request(body=big) == ("pass", big)



class Direct:
    """Drives the hooks in this thread, as the gateway would, so that a test can act between any two events: the
    meter's clock (`now`) and its monotonic ticks (`ticks`) are the test's to move."""

    def __init__(self, folder) -> None:
        self.now, self.ticks = [1_800_000_000.0], [1000.0]
        self.books = store.Store(folder, clock=lambda: self.now[0])
        self.books.beat(SANDBOX, KEY)
        self.hooks = service.Hooks(self.books, ticks=lambda: self.ticks[0])

    def close(self) -> None:
        self.books.close()

    @staticmethod
    def _config(hard_usd, run_key=KEY):
        return json_format.ParseDict({"run_key": run_key, "hard_usd": hard_usd}, struct_pb2.Struct())

    def requesting(self, body=None, *, request_id=None, method="POST", path="/v1/messages", query="", hard_usd=3.0,
                   run_key=KEY, between=None, ended=None, after=0.0, sandbox=SANDBOX):
        """The request hook's results, as a generator not yet started; `between(self)` runs before input_end. With
        `ended`, a session_end with that reason follows input_end, `after` seconds of ticks later; without, the
        exchange closes there, as a stream does that is not told why."""
        request_id = f"d{next(IDS)}" if request_id is None else request_id

        def events():
            yield pb.HttpRequestHookEvent(preflight=pb.HttpRequestHookPreflight(
                context=pb.RequestContext(request_id=request_id, sandbox_id="id", sandbox=sandbox),
                config=self._config(hard_usd, run_key), permitted_body_modes=DUPLEX, request=pb.HttpRequestPreflightHead(
                    target=pb.HttpRequestTarget(method=method, path=path, query=query, host="api.anthropic.com"))))
            if body is None:
                return
            yield pb.HttpRequestHookEvent(begin=pb.HttpBegin())
            yield pb.HttpRequestHookEvent(input_chunk=pb.HttpInputChunk(data=body))
            if between is not None:
                between(self)
            yield pb.HttpRequestHookEvent(input_end=pb.HttpInputEnd())
            if ended is not None:
                self.ticks[0] += after
                yield pb.HttpRequestHookEvent(session_end=pb.MiddlewareSessionEnd(reason=ended))
        return self.hooks.EvaluateHttpRequestHook(events(), None)

    def request(self, body=None, **given) -> tuple[str, str]:
        return self._last(list(self.requesting(body, **given)), "deny")

    def replying(self, data=b"", *, request_id="r", status=200, path="/v1/messages", took=0.0, run_key=KEY,
                 content_type="text/event-stream", end=True, sandbox=SANDBOX):
        """The reply hook's results, as a generator not yet started; the ticks move `took` seconds once the reply's
        head has been seen, and `end` False leaves out its input_end, as a cut connection would."""
        def events():
            yield pb.HttpResponseHookEvent(preflight=pb.HttpResponseHookPreflight(
                context=pb.RequestContext(request_id=request_id, sandbox_id="id", sandbox=sandbox),
                config=self._config(3.0, run_key), permitted_body_modes=DUPLEX,
                response=pb.HttpResponsePreflightHead(status_code=status, target=pb.HttpRequestTarget(method="POST", path=path),
                                                      headers=[pb.HttpHeader(name="Content-Type", value=content_type)])))
            self.ticks[0] += took
            yield pb.HttpResponseHookEvent(begin=pb.HttpBegin())
            for start in range(0, len(data), 100):
                yield pb.HttpResponseHookEvent(input_chunk=pb.HttpInputChunk(data=data[start:start + 100]))
            if end:
                yield pb.HttpResponseHookEvent(input_end=pb.HttpInputEnd())
        return self.hooks.EvaluateHttpResponseHook(events(), None)

    def reply(self, data=b"", **given) -> tuple[str, str]:
        return self._last(list(self.replying(data, **given)), "block_delivery")

    @staticmethod
    def _last(said, refusal) -> tuple[str, str]:
        last = said[-1]
        if last.HasField(refusal):
            return "deny", getattr(last, refusal).diagnostics.reason_code
        return "pass", last.WhichOneof("result")


@pytest.fixture
def direct(tmp_path):
    held = Direct(tmp_path)
    yield held
    held.close()


def test_a_request_whose_body_trickles_in_is_decided_again_when_the_body_ends(direct):
    """Review I1: a request let through at its head, and held while its run went stale, capped or over the day,
    is refused at its end with the code a new request would get."""
    def later(by):
        return lambda meter: meter.now.__setitem__(0, meter.now[0] + by)

    def over_the_day(meter):
        meter.books.set_daily(1.0)
        meter.books.add("q:T-007-1", "airlock-worker-cc33", 1.0)

    assert direct.request(ask(), between=later(0)) == ("pass", "finish")
    assert direct.request(ask(), between=later(3600)) == ("deny", "heartbeat_stale")
    direct.books.beat(SANDBOX, KEY)
    assert direct.request(ask(), between=over_the_day) == ("deny", "daily_cap_exceeded")
    direct.books.set_daily(None)
    assert direct.request(ask(), between=lambda meter: meter.books.add(KEY, SANDBOX, 3.0)) == ("deny", "spend_cap_exceeded")


DEAR = "claude-fable-5-1"      # the dearest row in the table
STOP_EVENT = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
THOUGHT = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"' + DEAR.encode()
           + b'","usage":{"input_tokens":100,"output_tokens":1}}}\n\n'
           b'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
           b'"content_block":{"type":"thinking","thinking":""}}\n\n')


def test_a_stream_cut_while_the_model_thinks_unseen_is_booked_for_the_time_it_ran(direct):
    """Review C1: thinking is billed and shows no bytes. A stream cut before its message_stop is booked at the
    larger of what it reported, what its visible deltas come to, and min(max_tokens, seconds x TOKENS_PER_S)."""
    assert rules.TOKENS_PER_S == 400
    assert direct.request(ask(model=DEAR, max_tokens=64_000), request_id="a") == ("pass", "finish")
    assert direct.reply(THOUGHT, request_id="a", took=150.0) == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(prices.cost(DEAR, input=100, output=60_000))    # dollars
    assert direct.books.run_total(KEY) > 3.0


def test_a_cut_stream_is_booked_at_no_more_than_its_max_tokens_and_without_one_at_the_time_alone(direct):
    assert direct.request(ask(model=DEAR, max_tokens=1_000), request_id="a") == ("pass", "finish")
    direct.reply(THOUGHT, request_id="a", took=150.0)
    assert direct.books.run_total(KEY) == pytest.approx(prices.cost(DEAR, input=100, output=1_000))
    before = direct.books.run_total(KEY)
    direct.reply(THOUGHT, request_id="never-seen", took=150.0)      # no request known for it: the time alone
    assert direct.books.run_total(KEY) - before == pytest.approx(prices.cost(DEAR, input=100, output=60_000))


def test_a_stream_cancelled_partway_is_booked_for_the_time_it_ran(direct):
    assert direct.request(ask(model=DEAR, max_tokens=64_000), request_id="a") == ("pass", "finish")
    call = direct.replying(THOUGHT, request_id="a", took=10.0, end=False)
    for result in call:
        if result.WhichOneof("result") == "output_chunk":
            break
    call.close()                                                    # as gRPC does when the exchange is cancelled
    # Cut in its first line, so its message_start, and the input count in it, were never read: the input is taken
    # from the size of the body that was sent, which is more tokens than it can have been.
    sent = len(ask(model=DEAR, max_tokens=64_000))
    assert direct.books.run_total(KEY) == pytest.approx(_floor(ask(model=DEAR, max_tokens=64_000), 4_000))


def test_a_complete_stream_is_booked_from_what_it_reported_however_long_it_took(direct):
    assert direct.request(ask(), request_id="a") == ("pass", "finish")
    assert direct.reply(STOPPED, request_id="a", took=600.0) == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(EXPECTED)


def test_a_run_may_have_at_most_eight_calls_to_the_model_in_flight(direct):
    """Review I2: the margin past a limit is the cost of the calls in flight, so their number is bounded."""
    assert service.IN_FLIGHT == 8
    for each in range(8):
        assert direct.request(ask(), request_id=f"c{each}") == ("pass", "finish")
    assert direct.request(ask(), request_id="c8") == ("deny", "calls_in_flight")
    assert direct.hooks.in_flight(KEY) == 8
    assert direct.request(ask(), request_id="o", run_key="q:T-007-1") != ("deny", "calls_in_flight")  # another run
    assert direct.reply(STOPPED, request_id="c3") == ("pass", "finish")
    assert direct.request(ask(), request_id="c17") == ("pass", "finish")       # one ended, one more may start


def _filled(direct) -> None:
    for each in range(service.IN_FLIGHT - 1):
        assert direct.request(ask(), request_id=f"f{each}") == ("pass", "finish")


def _close_after_output(call) -> None:
    for result in call:
        if result.WhichOneof("result") in ("output_chunk", "preflight_result"):
            break
    call.close()


@pytest.mark.parametrize("ending", [
    "refused_on_body", "refused_at_end", "request_cancelled", "request_fault",
    "reply_done", "reply_not_countable", "reply_cancelled", "reply_fault", "reply_error_status"])
def test_every_way_a_call_ends_gives_its_slot_back(direct, monkeypatch, ending):
    """The count of calls in flight cannot leak upwards: each way a call can end takes it off."""
    _filled(direct)
    if ending == "refused_on_body":
        assert direct.request(ask(tools=[FETCH]), request_id="x") == ("deny", "server_tool_refused")
    elif ending == "refused_at_end":
        assert direct.request(ask(), request_id="x", between=lambda meter: meter.now.__setitem__(0, meter.now[0] + 3600)) \
            == ("deny", "heartbeat_stale")
        direct.books.beat(SANDBOX, KEY)
    elif ending == "request_cancelled":
        _close_after_output(direct.requesting(ask(), request_id="x"))
    elif ending == "request_fault":
        monkeypatch.setattr(rules, "read_body", surprise)
        assert direct.request(ask(), request_id="x") == ("deny", "meter_fault")
        monkeypatch.undo()
    else:
        assert direct.request(ask(), request_id="x") == ("pass", "finish")
        assert direct.hooks.in_flight(KEY) == service.IN_FLIGHT
        if ending == "reply_done":
            assert direct.reply(STOPPED, request_id="x") == ("pass", "finish")
        elif ending == "reply_not_countable":
            assert direct.reply(STREAM + b"data: {cut\n\n", request_id="x") == ("deny", "reply_not_countable")
        elif ending == "reply_cancelled":
            _close_after_output(direct.replying(STOPPED, request_id="x", end=False))
        elif ending == "reply_fault":
            monkeypatch.setattr(rules.Usage, "feed", surprise)
            assert direct.reply(STOPPED, request_id="x") == ("deny", "meter_fault")
            monkeypatch.undo()
        else:
            assert direct.reply(b"<html>bad gateway</html>", request_id="x", status=502, content_type="text/html") \
                == ("pass", "preflight_result")
    assert direct.hooks.in_flight(KEY) == service.IN_FLIGHT - 1
    assert direct.hooks.open_exchanges(SANDBOX) == 0           # and every exchange, ended, gave its count back


def test_a_slot_whose_reply_never_comes_is_given_back_in_time(direct):
    """A call let through whose reply the meter never sees (the upstream failed, say) cannot shut its run out
    for ever: a call not yet answered lets go after AWAIT_S, and any call after HELD_S."""
    for each in range(service.IN_FLIGHT):
        direct.request(ask(), request_id=f"c{each}")
    assert direct.request(ask(), request_id="late") == ("deny", "calls_in_flight")
    direct.ticks[0] += service.AWAIT_S + 1
    assert direct.request(ask(), request_id="late") == ("pass", "finish")
    assert direct.hooks.in_flight(KEY) == 1


def test_a_reply_that_never_ends_lets_go_of_its_slot_after_the_longest_a_call_may_hold_one(direct):
    for each in range(service.IN_FLIGHT):
        direct.request(ask(), request_id=f"c{each}")
    hung = [direct.replying(STREAM, request_id=f"c{each}", end=False) for each in range(service.IN_FLIGHT)]
    for call in hung:
        next(call)                                                  # each reply's head has been seen
    direct.ticks[0] += service.AWAIT_S + 1
    assert direct.request(ask(), request_id="late") == ("deny", "calls_in_flight")   # replies in progress hold on
    direct.ticks[0] += service.HELD_S
    assert direct.request(ask(), request_id="late") == ("pass", "finish")
    for call in hung:
        call.close()
    assert direct.hooks.in_flight(KEY) == 1


def test_only_calls_to_the_model_count_as_in_flight(direct):
    for each in range(service.IN_FLIGHT):
        direct.request(ask(), request_id=f"c{each}")
    assert direct.request(method="GET", path="/api/hello", request_id="h") == ("pass", "preflight_result")


SPELLINGS = ["/v1/messages/", "/v1/messages/batches", "//v1/messages", "/V1/MESSAGES", "/v1/%6dessages",
             "/api/eval/../../v1/messages", "/v1/files", "/api/eval/a/b"]
MILLION = json.dumps({"model": "claude-sonnet-5-5", "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}).encode()


@pytest.mark.parametrize("path", SPELLINGS)
def test_a_request_to_any_path_but_the_allowed_ones_is_refused_by_the_meter_too(meter, path):
    """Review I3: the wall does not rest on how the gateway's globs match."""
    client.beat(SANDBOX, KEY)
    assert meter.request(path=path, body=ask(tools=[{"type": "code_execution_20260521", "name": "x"}])) == \
        ("deny", "path_refused")
    assert meter.request("GET", path) == ("deny", "path_refused")


def test_a_call_to_the_model_with_a_query_other_than_claude_codes_own_is_refused(meter):
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask(), query="beta=true") == ("pass", ask())
    assert meter.request(body=ask(), query="beta=true&stream=1") == ("deny", "path_refused")


@pytest.mark.parametrize("path", [*SPELLINGS, "/api/hello", "/api/eval/x"])
def test_a_2xx_reply_that_reports_usage_is_booked_on_any_path(meter, path):
    client.beat(SANDBOX, KEY)
    assert meter.response(MILLION, path=path, content_type="application/json") == ("pass", MILLION)
    assert client.total(KEY) == pytest.approx(prices.cost("claude-sonnet-5-5", input=1_000_000))


def test_a_reply_on_another_path_that_carries_no_usage_is_passed_and_costs_nothing(meter):
    client.beat(SANDBOX, KEY)
    for body in (b'{"ok": true}', b"<html>hello</html>", b""):
        assert meter.response(body, path="/api/hello", content_type="application/json") == ("pass", body)
    assert meter.response(b"x", path="/api/hello", modes=[]) == ("pass", b"")       # not offered whole: unread
    assert client.total(KEY) == 0.0 and meter.request(body=ask()) == ("pass", ask())


@pytest.mark.parametrize("status, body, content_type", [
    (502, b"<html>bad gateway</html>", "text/html"), (529, b"overloaded", "text/plain"),
    (429, b'{"type":"error","error":{"type":"rate_limit_error"}}', "application/json"),
    (500, b"data: {cut", "text/event-stream")])
def test_an_error_reply_is_passed_on_unread_on_every_path_and_stops_nothing(meter, status, body, content_type):
    """Review Minor 1: an error reply is not billed, and one that is not JSON is not cut as uncountable."""
    client.beat(SANDBOX, KEY)
    for path in ("/v1/messages", "/api/hello"):
        assert meter.response(body, path=path, content_type=content_type, status=status) == ("pass", b"")
        assert meter.response(body, path=path, content_type=content_type, status=status, modes=[]) == ("pass", b"")
    assert meter.request(body=ask()) == ("pass", ask()) and client.total(KEY) == 0.0


def test_a_meter_told_to_stop_books_every_reply_in_flight_before_it_goes(tmp_path):
    """Review Minor 2: launchctl bootout, kickstart -k and logout send SIGTERM; what had passed is booked."""
    import os
    import signal
    meter = subprocess.Popen([sys.executable, "-m", "airlock_engine.cli", "meter", "serve", "--state", str(tmp_path),
                              "--grpc", "127.0.0.1:0", "--control", "127.0.0.1:0"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True)
    try:
        line = meter.stdout.readline()
        grpc_port, control_port = (int(each) for each in
                                   (line.split("gateway side on port ")[1].split(",")[0], line.rsplit(" ", 1)[1]))
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{control_port}/beat", method="POST",
                               data=json.dumps({"sandbox": SANDBOX, "run_key": KEY}).encode()), timeout=5).read()
        gateway = Gateway(grpc_port)
        let_go = threading.Event()

        def events():
            yield pb.HttpResponseHookEvent(preflight=pb.HttpResponseHookPreflight(
                context=pb.RequestContext(request_id="r", sandbox_id="id", sandbox=SANDBOX), config=Gateway._config(3.0),
                permitted_body_modes=DUPLEX,
                response=pb.HttpResponsePreflightHead(status_code=200, target=pb.HttpRequestTarget(method="POST", path="/v1/messages"),
                                                      headers=[pb.HttpHeader(name="Content-Type", value="text/event-stream")])))
            yield pb.HttpResponseHookEvent(begin=pb.HttpBegin())
            yield pb.HttpResponseHookEvent(input_chunk=pb.HttpInputChunk(data=STREAM))
            let_go.wait(30)                              # the rest of the reply has not come when the meter is told to go

        call = gateway.hooks.EvaluateHttpResponseHook(events())
        for result in call:
            if result.WhichOneof("result") == "output_chunk":
                break
        meter.send_signal(signal.SIGTERM)
        assert meter.wait(timeout=20) == 0
        let_go.set()
    finally:
        if meter.poll() is None:
            meter.kill()
            meter.wait()
    books = store.Store(tmp_path)
    try:
        assert books.run_total(KEY) >= EXPECTED      # what was read, and more for the time it ran
    finally:
        books.close()


def test_status_gives_each_run_its_total_over_all_days_and_lists_one_with_a_cap_that_spent_nothing_today(meter, capsys):
    """Review I6: a resumed run's line must not read as far more room than there is, and yesterday's run, whose
    cap still counts what it spent, must not drop out of view."""
    from airlock_engine import cli
    client.beat(SANDBOX, KEY)
    meter.response(STREAM)
    client.set_clock(24 * 3600)                                   # tomorrow
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask(), hard_usd=3.0) == ("pass", ask())
    assert client.status()["runs"] == {KEY: {"usd": 0.0, "total_usd": pytest.approx(EXPECTED), "hard_usd": 3.0,
                                             "stopped": None}}
    meter.response(STOPPED)
    assert client.status()["runs"][KEY] == {"usd": pytest.approx(EXPECTED), "total_usd": pytest.approx(2 * EXPECTED),
                                            "hard_usd": 3.0, "stopped": None}
    assert client.total(KEY) == pytest.approx(2 * EXPECTED)        # /total: all days, as before
    capsys.readouterr()
    assert cli.main(["meter", "status"]) == 0
    (line,) = [each for each in capsys.readouterr().out.splitlines() if KEY in each]
    assert f"today ${EXPECTED:.2f}" in line and f"all days ${2 * EXPECTED:.2f}" in line and "hard cap $3.00" in line


@pytest.mark.parametrize("interpreter, said", [("loads", None), ("broken", "cannot load the meter"),
                                               ("missing", "not there any more")])
def test_status_says_when_the_installed_service_cannot_run_the_meter(meter, installed, capsys, interpreter, said):
    """Status reads the login service of a temporary machine, never this one's: a fake plist naming a throwaway
    interpreter that loads the meter, one that cannot, and one that is not there."""
    from airlock_engine import cli
    installed(interpreter)
    capsys.readouterr()
    assert cli.main(["meter", "status"]) == 0
    out = capsys.readouterr().out
    assert ("installed login service" not in out) if said is None else (said in out)



def _others(err: str) -> str:
    """The log, less the line saying what a run's calls ask of each model."""
    return "".join(line for line in err.splitlines(keepends=True) if ": a call to " not in line)


def _floor(body: bytes, output: int, model: str = DEAR) -> float:
    """What a call whose reply was never seen is booked at: input from the body's size, at the dearest price input
    can be billed at, a write to the one-hour cache; and `output`."""
    tokens = -(-len(body) // prices.BYTES_PER_TOKEN)
    return prices.cost(model, cache_write=tokens, cache_write_1h=tokens, output=output)


def test_the_input_floor_is_priced_as_a_write_to_the_one_hour_cache_the_dearest_way_input_is_billed():
    """Re-review 3: a 300 KB body was booked $1.00 unseen, and costs $1.50 answered with its prompt written to cache."""
    row = prices.find(DEAR)
    assert row.cache_write_1h == max(row.input, row.cache_write, row.cache_write_1h)
    assert _floor(b"x" * 300_000, 0) == pytest.approx(100_000 * row.cache_write_1h / 1_000_000)


ABANDONED = ask(model=DEAR, max_tokens=64_000)          # not streamed: its reply's head comes only at its end


def test_calls_abandoned_before_their_reply_begins_are_booked_and_give_their_slots_back(direct):
    """Review N1, the probe: eight calls sent on, the sandbox gone before any reply. They were booked $0.00 and
    held every slot for a quarter of an hour."""
    for each in range(service.IN_FLIGHT):
        assert direct.request(ABANDONED, request_id=f"c{each}", ended=pb.MIDDLEWARE_SESSION_END_REASON_DOWNSTREAM_DISCONNECT,
                              after=60.0, hard_usd=1000.0) == ("pass", "finish")
    assert direct.hooks.in_flight(KEY) == 0
    # Each at its input, and at what the model could have written in the 60 seconds since it went on.
    assert direct.books.run_total(KEY) == pytest.approx(service.IN_FLIGHT * _floor(ABANDONED, 24_000))
    assert direct.request(ask(), request_id="ninth", hard_usd=1000.0) == ("pass", "finish")


def test_calls_whose_exchange_ends_unexplained_are_booked_when_their_age_runs_out(direct):
    """No session_end, or one that says the exchange ended normally: the reply may yet come, so the slot is kept,
    until AWAIT_S; then the call is booked at the same floor, not dropped unbooked."""
    for each in range(service.IN_FLIGHT):
        ended = pb.MIDDLEWARE_SESSION_END_REASON_NORMAL if each % 2 else None
        assert direct.request(ABANDONED, request_id=f"c{each}", ended=ended, hard_usd=1000.0) == ("pass", "finish")
    assert direct.request(ask(), request_id="ninth") == ("deny", "calls_in_flight")
    assert direct.books.run_total(KEY) == 0.0
    direct.ticks[0] += service.AWAIT_S + 1
    assert direct.request(ask(), request_id="tenth", hard_usd=1000.0) == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(service.IN_FLIGHT * _floor(ABANDONED, 64_000))


def test_a_streamed_call_whose_reply_has_not_begun_lets_go_after_a_minute_and_is_booked_for_its_input(direct):
    """Measured on the real gateway (2026-12-07): a dropped upstream is answered 502 by the gateway, which the meter
    never sees, and the request stage ends NORMAL on every call. A streamed reply's output starts only after its
    head, so a streamed call whose head never came is booked for its input alone, and given up on after a minute."""
    assert service.AWAIT_STREAM_S == 60
    streamed = ask(model=DEAR, max_tokens=64_000, stream=True)
    assert direct.request(streamed, request_id="s", ended=pb.MIDDLEWARE_SESSION_END_REASON_NORMAL) == ("pass", "finish")
    direct.ticks[0] += service.AWAIT_STREAM_S - 1
    direct.hooks.sweep()
    assert direct.hooks.in_flight(KEY) == 1 and direct.books.run_total(KEY) == 0.0       # still within its minute
    direct.ticks[0] += 2
    direct.hooks.sweep()
    assert direct.hooks.in_flight(KEY) == 0 and direct.books.run_total(KEY) == pytest.approx(_floor(streamed, 0))


@pytest.mark.parametrize("how", ["downstream_disconnect", "cancellation", "meter_stopped"])
def test_a_streamed_call_ended_with_no_reply_any_other_way_is_booked_for_its_input_alone(direct, how):
    streamed = ask(model=DEAR, max_tokens=64_000, stream=True)
    if how == "meter_stopped":
        assert direct.request(streamed, request_id="s") == ("pass", "finish")
        direct.ticks[0] += 30.0
        direct.hooks.abandon_all()
    else:
        reason = getattr(pb, f"MIDDLEWARE_SESSION_END_REASON_{how.upper()}")
        assert direct.request(streamed, request_id="s", ended=reason, after=30.0) == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(_floor(streamed, 0)) and direct.hooks.in_flight(KEY) == 0


def test_a_streamed_reply_that_comes_after_its_call_was_booked_for_input_is_booked_in_full_above_it(direct):
    streamed = ask(model=DEAR, max_tokens=64_000, stream=True)
    assert direct.request(streamed, request_id="s", hard_usd=1000.0) == ("pass", "finish")
    direct.ticks[0] += service.AWAIT_STREAM_S + 1
    direct.hooks.sweep()
    assert direct.books.run_total(KEY) == pytest.approx(_floor(streamed, 0))
    late = THOUGHT + b'event: message_delta\ndata: {"type":"message_delta",' \
        b'"usage":{"output_tokens":50000}}\n\n' + STOP_EVENT
    assert direct.reply(late, request_id="s") == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(
        max(prices.cost(DEAR, input=100, output=50_000), _floor(streamed, 0)))


def test_a_call_not_streamed_keeps_its_quarter_hour_and_its_output_floor(direct):
    """Its head comes only when the model has finished, so a caller could abandon it after the model wrote (C1)."""
    assert direct.request(ABANDONED, request_id="n", hard_usd=1000.0) == ("pass", "finish")
    direct.ticks[0] += service.AWAIT_STREAM_S + 1
    direct.hooks.sweep()
    assert direct.hooks.in_flight(KEY) == 1 and direct.books.run_total(KEY) == 0.0
    direct.ticks[0] += service.AWAIT_S
    direct.hooks.sweep()
    assert direct.books.run_total(KEY) == pytest.approx(_floor(ABANDONED, 64_000))


def test_an_upstream_failure_gives_the_slot_back_at_once_books_only_the_input_and_stops_nothing(direct):
    """A network blip: the upstream failed before a valid response. Eight in a row must not shut the run out."""
    for each in range(service.IN_FLIGHT + 2):
        assert direct.request(ABANDONED, request_id=f"c{each}", ended=pb.MIDDLEWARE_SESSION_END_REASON_UPSTREAM_FAILURE,
                              after=30.0) == ("pass", "finish")
    assert direct.hooks.in_flight(KEY) == 0
    assert direct.books.run_total(KEY) == pytest.approx((service.IN_FLIGHT + 2) * _floor(ABANDONED, 0))
    assert direct.request(ask(), request_id="after") == ("pass", "finish")


def test_a_reply_that_comes_after_its_call_was_booked_unseen_is_not_booked_twice(direct):
    assert direct.request(ask(), request_id="late") == ("pass", "finish")
    direct.ticks[0] += service.AWAIT_S + 1
    assert direct.request(ask(), request_id="other") == ("pass", "finish")       # the late one is let go and booked
    floor = _floor(ask(), 16, "claude-sonnet-5-5")
    assert direct.books.run_total(KEY) == pytest.approx(floor)
    assert direct.reply(STOPPED, request_id="late") == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(EXPECTED)                # the reply's own figure, once
    big = ask(model=DEAR, max_tokens=64_000)
    assert direct.request(big, request_id="dear", ended=pb.MIDDLEWARE_SESSION_END_REASON_CANCELLATION,
                          after=600.0) == ("pass", "finish")
    before = direct.books.run_total(KEY)
    assert direct.reply(STOPPED, request_id="dear") == ("pass", "finish")       # costs less than what was booked
    assert direct.books.run_total(KEY) == pytest.approx(before)


def test_a_request_id_already_in_flight_is_refused_not_counted_once(direct):
    """The gateway's ids are its own and random; were one ever to repeat, the limit would not hold. Fail closed."""
    assert direct.request(ask(), request_id="same") == ("pass", "finish")
    assert direct.request(ask(), request_id="same") == ("deny", "calls_in_flight")
    assert direct.hooks.in_flight(KEY) == 1


def test_a_refused_body_key_is_named_in_the_log_and_its_value_never_is(direct, capsys):
    capsys.readouterr()
    sent = ask(fallbacks=[{"model": "secret-value"}], **{"Weird Key!": 1})
    assert direct.request(sent) == ("deny", "body_field_refused")
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "body_field_refused" in said and "fallbacks" in said
    assert "secret-value" not in said and "Weird Key!" not in said and "1 more not shown" in said


def test_a_meter_that_stops_books_the_calls_whose_reply_had_not_begun(direct):
    assert direct.request(ABANDONED, request_id="a") == ("pass", "finish")
    direct.ticks[0] += 10.0
    direct.hooks.abandon_all()
    assert direct.books.run_total(KEY) == pytest.approx(_floor(ABANDONED, 4_000)) and direct.hooks.in_flight(KEY) == 0



def test_an_upstream_failure_soon_after_the_body_went_on_books_nothing_and_a_later_one_the_input(direct):
    """F1: a connection that failed at once did not reach the model; one that failed later may have, and keeps the
    input-only floor."""
    assert service.UPSTREAM_GRACE_S == 10
    failed = pb.MIDDLEWARE_SESSION_END_REASON_UPSTREAM_FAILURE
    for each in range(service.IN_FLIGHT + 2):           # Claude Code retries a failed connection up to ten times
        assert direct.request(ABANDONED, request_id=f"c{each}", ended=failed, after=service.UPSTREAM_GRACE_S) \
            == ("pass", "finish")
    assert direct.books.run_total(KEY) == 0.0 and direct.hooks.in_flight(KEY) == 0
    assert direct.request(ABANDONED, request_id="late", ended=failed, after=service.UPSTREAM_GRACE_S + 1) == ("pass", "finish")
    assert direct.books.run_total(KEY) == pytest.approx(_floor(ABANDONED, 0)) and direct.hooks.in_flight(KEY) == 0
    assert direct.request(ask(), request_id="after") == ("pass", "finish")



OTHER = "airlock-worker-bb22"
REGISTRY = "/mcp-registry/v0/servers"


def _opened(call):
    """The first result of an exchange, which is left open after it."""
    return Direct._last([next(call)], "block_delivery")


def test_one_sandbox_may_hold_only_so_many_exchanges_open_and_another_is_still_answered(direct):
    """F2: a reply on a start-up route lasts as long as the sandbox takes to read it. One sandbox holding them all
    open must not leave the meter's threads to nobody else."""
    assert service.OPEN_EXCHANGES == 32
    held = [direct.replying(b'{"servers": []}', request_id=f"o{each}", path=REGISTRY, content_type="application/json",
                            end=False) for each in range(service.OPEN_EXCHANGES)]
    assert all(_opened(call) == ("pass", "preflight_result") for call in held)
    assert direct.hooks.open_exchanges(SANDBOX) == service.OPEN_EXCHANGES
    assert _opened(direct.replying(b"{}", request_id="more", path=REGISTRY, content_type="application/json")) \
        == ("deny", "calls_in_flight")
    assert direct.request(method="GET", path="/api/hello") == ("deny", "calls_in_flight")
    assert direct.request(ask()) == ("deny", "calls_in_flight")
    direct.books.beat(OTHER, KEY)
    assert direct.request(ask(), sandbox=OTHER) == ("pass", "finish")          # another sandbox is answered
    for call in held:
        call.close()
    assert direct.hooks.open_exchanges(SANDBOX) == 0
    assert direct.request(ask()) == ("pass", "finish")


@pytest.mark.parametrize("ending", ["request_unread", "request_refused_at_head", "request_session_end",
                                    "request_closed_after_finish", "reply_unread", "reply_other_route",
                                    "reply_other_route_cancelled", "reply_refused_when_full"])
def test_every_way_an_exchange_ends_gives_its_count_back(direct, ending):
    if ending == "request_unread":
        assert direct.request(method="GET", path="/api/hello") == ("pass", "preflight_result")
    elif ending == "request_refused_at_head":
        assert direct.request(ask(), path="/v1/files") == ("deny", "path_refused")
    elif ending == "request_session_end":
        assert direct.request(ask(), ended=pb.MIDDLEWARE_SESSION_END_REASON_NORMAL) == ("pass", "finish")
    elif ending == "request_closed_after_finish":
        assert direct.request(ask()) == ("pass", "finish")
    elif ending == "reply_unread":
        assert direct.reply(b"busy", status=529, content_type="text/plain") == ("pass", "preflight_result")
    elif ending == "reply_other_route":
        assert direct.reply(b"{}", path=REGISTRY, content_type="application/json") == ("pass", "finish")
    elif ending == "reply_other_route_cancelled":
        call = direct.replying(b"{}" * 100, path=REGISTRY, content_type="application/json", end=False)
        _close_after_output(call)
    else:
        held = [direct.replying(b"{}", request_id=f"o{each}", path=REGISTRY, content_type="application/json", end=False)
                for each in range(service.OPEN_EXCHANGES)]
        for call in held:
            next(call)
        assert _opened(direct.replying(b"{}", request_id="more", path=REGISTRY)) == ("deny", "calls_in_flight")
        for call in held:
            call.close()
    assert direct.hooks.open_exchanges(SANDBOX) == 0


def test_a_reply_from_the_model_that_meets_a_full_sandbox_is_ended_and_booked_high_not_passed_free(direct):
    assert direct.request(ABANDONED, request_id="call", hard_usd=1000.0) == ("pass", "finish")
    held = [direct.replying(b"{}", request_id=f"o{each}", path=REGISTRY, content_type="application/json", end=False)
            for each in range(service.OPEN_EXCHANGES)]
    for call in held:
        next(call)
    direct.ticks[0] += 30.0
    assert direct.reply(STOPPED, request_id="call") == ("deny", "calls_in_flight")
    assert direct.books.run_total(KEY) == pytest.approx(_floor(ABANDONED, 12_000))     # what it could have cost
    assert direct.hooks.in_flight(KEY) == 0
    for call in held:
        call.close()


def test_a_sandbox_holding_every_thread_it_can_does_not_stop_the_meter_answering_another(meter):
    """F2, the reviewer's probe through gRPC: 256 replies on a start-up route left open by one sandbox."""
    client.beat(SANDBOX, KEY)
    client.beat(OTHER, KEY)
    let_go = threading.Event()

    def events(each):
        yield pb.HttpResponseHookEvent(preflight=pb.HttpResponseHookPreflight(
            context=pb.RequestContext(request_id=f"o{each}", sandbox_id="id", sandbox=SANDBOX), config=Gateway._config(3.0),
            permitted_body_modes=DUPLEX,
            response=pb.HttpResponsePreflightHead(status_code=200, target=pb.HttpRequestTarget(method="GET", path=REGISTRY),
                                                  headers=[pb.HttpHeader(name="Content-Type", value="application/json")])))
        let_go.wait(30)

    calls = [meter.hooks.EvaluateHttpResponseHook(events(each)) for each in range(256)]
    try:
        firsts = [next(call).WhichOneof("result") for call in calls]
        assert firsts.count("preflight_result") == service.OPEN_EXCHANGES
        answered = meter.hooks.EvaluateHttpRequestHook(iter([pb.HttpRequestHookEvent(preflight=pb.HttpRequestHookPreflight(
            context=pb.RequestContext(request_id="b", sandbox_id="id2", sandbox=OTHER), config=Gateway._config(3.0),
            permitted_body_modes=DUPLEX, request=pb.HttpRequestPreflightHead(
                target=pb.HttpRequestTarget(method="GET", path="/api/hello", host="api.anthropic.com"))))]), timeout=2)
        assert next(answered).WhichOneof("result") == "preflight_result"
    finally:
        let_go.set()
        for call in calls:
            call.cancel()


def test_the_refused_key_line_names_at_most_five_keys_however_many_were_sent(direct, capsys):
    """F3: a body of 20,000 extra keys wrote a line of 789 KB."""
    import itertools
    names = ["".join(each) for each in itertools.islice(itertools.product("abcdefghij", repeat=5), 20_000)]
    capsys.readouterr()
    assert direct.request(ask(**{name: 0 for name in names})) == ("deny", "body_field_refused")
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and len(said) < 400 and "19995 more not shown" in said
    assert sum(name in said for name in names[:10]) == 5


@pytest.mark.parametrize("kind", ["body_field_refused", "cut", "unseen"])
def test_a_line_a_caller_can_repeat_is_logged_once_a_minute_for_its_run(direct, capsys, kind):
    """F3: the refusal, the booking and the cut are unchanged; only the log is held to one line a minute a run,
    and the next line says how many were not written."""
    def once(each):
        if kind == "body_field_refused":
            assert direct.request(ask(speed="fast")) == ("deny", "body_field_refused")
        elif kind == "cut":
            assert direct.request(ask(), request_id=f"c{each}") == ("pass", "finish")
            assert direct.reply(STREAM, request_id=f"c{each}") == ("pass", "finish")
        else:
            assert direct.request(ask(), request_id=f"u{each}", hard_usd=1000.0,
                                  ended=pb.MIDDLEWARE_SESSION_END_REASON_DOWNSTREAM_DISCONNECT) == ("pass", "finish")
    capsys.readouterr()
    for each in range(50):
        once(each)
    assert _others(capsys.readouterr().err).count("\n") == 1
    direct.ticks[0] += service.LOG_EVERY_S + 1
    direct.now[0] += service.LOG_EVERY_S + 1
    direct.books.beat(SANDBOX, KEY)
    once(99)
    said = _others(capsys.readouterr().err)
    assert said.count("\n") == 1 and "49 more like it not logged" in said


def test_a_booking_that_keeps_failing_is_logged_once_a_minute_however_often_the_run_asks(direct, monkeypatch, capsys):
    def broken(self, run_key, sandbox, usd):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(store.Store, "add", broken)
    assert direct.request(ask(), request_id="a") == ("pass", "finish")
    capsys.readouterr()
    assert direct.reply(STOPPED, request_id="a") == ("deny", "meter_fault")
    for each in range(50):
        assert direct.request(ask()) == ("deny", "meter_fault")             # each tries to book what is owed
    assert capsys.readouterr().err.count("\n") == 1



def test_asking_for_a_total_books_the_calls_abandoned_meanwhile_first(meter):
    """The engine's last ask for a stage's total must see calls a worker abandoned before it went quiet."""
    client.beat(SANDBOX, KEY)
    assert meter.request(body=ask(), request_id="gone") == ("pass", ask())
    meter.ticks[0] += service.AWAIT_S + 1
    assert client.total(KEY) == pytest.approx(_floor(ask(), 16, "claude-sonnet-5-5"))
    assert meter.request(body=ask(), request_id="gone2") == ("pass", ask())
    meter.ticks[0] += service.AWAIT_S + 1
    assert client.status()["runs"][KEY]["total_usd"] == pytest.approx(2 * _floor(ask(), 16, "claude-sonnet-5-5"))


@pytest.mark.parametrize("reason, said", [
    (pb.MIDDLEWARE_SESSION_END_REASON_UPSTREAM_FAILURE, "(upstream_failure), booked nothing"),
    (pb.MIDDLEWARE_SESSION_END_REASON_NORMAL, None),
    (pb.MIDDLEWARE_SESSION_END_REASON_DOWNSTREAM_DISCONNECT, "the request exchange ended: downstream_disconnect")])
def test_how_the_gateway_ended_a_call_with_no_reply_yet_is_in_the_log(direct, capsys, reason, said):
    """An end that books, or that books nothing for a reason, is logged. NORMAL is not: on the real gateway every
    call's request stage ends so before its reply's head (160 lines in one test run); a call that then never gets a
    reply is logged when it is booked."""
    capsys.readouterr()
    assert direct.request(ask(), request_id="x", ended=reason, after=1.0) == ("pass", "finish")
    logged = _others(capsys.readouterr().err)
    assert (logged == "") if said is None else (said in logged)
    if said is None:
        direct.ticks[0] += service.AWAIT_S + 1
        direct.hooks.sweep()
        assert "a call whose reply was never seen (no reply began in time)" in capsys.readouterr().err


KEPT: list = []      # the calls themselves: a call let go is cancelled, which would close its exchange


def _kept_open(meter, request_id, released):
    """A model call whose request exchange the gateway leaves open after its body (a keep-alive connection), then
    answered in full: what the request hook said."""
    def events():
        yield pb.HttpRequestHookEvent(preflight=pb.HttpRequestHookPreflight(
            context=pb.RequestContext(request_id=request_id, sandbox_id="id", sandbox=SANDBOX), config=Gateway._config(1000.0),
            permitted_body_modes=DUPLEX, request=pb.HttpRequestPreflightHead(
                target=pb.HttpRequestTarget(method="POST", path="/v1/messages", host="api.anthropic.com"))))
        yield pb.HttpRequestHookEvent(begin=pb.HttpBegin())
        yield pb.HttpRequestHookEvent(input_chunk=pb.HttpInputChunk(data=ask()))
        yield pb.HttpRequestHookEvent(input_end=pb.HttpInputEnd())
        released.wait(120)                       # no session_end, and the stream not closed

    call = meter.hooks.EvaluateHttpRequestHook(events())
    KEPT.append(call)
    said = meter._outcome(call, "deny")
    if said[0] == "pass":
        assert meter.response(STOPPED, request_id=request_id) == ("pass", STOPPED)
    return said


def test_calls_on_a_connection_kept_alive_are_all_let_in(meter):
    """A1: the reviewer's probe. Forty calls one after another, each answered, their request exchanges left open:
    an answered call's request exchange no longer counts against the sandbox's open exchanges."""
    client.beat(SANDBOX, KEY)
    released = threading.Event()
    try:
        for each in range(40):
            assert _kept_open(meter, f"k{each}", released) == ("pass", ask()), each
    finally:
        released.set()
        KEPT.clear()


def test_request_exchanges_left_open_after_their_reply_hold_nothing_a_caller_can_pile_up(meter):
    """A1: three hundred calls on exchanges that never send session_end. Each request exchange closes once its reply
    is claimed, so it holds no hook thread, no slot and no count; the meter still answers another sandbox."""
    client.beat(SANDBOX, KEY)
    client.beat(OTHER, KEY)
    released = threading.Event()
    try:
        for each in range(300):
            assert _kept_open(meter, f"t{each}", released) == ("pass", ask()), each
        deadline = time.monotonic() + 10
        while meter.meter.open_exchanges(SANDBOX) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert meter.meter.open_exchanges(SANDBOX) == 0 and meter.meter.in_flight(KEY) == 0
        assert meter.meter.lingering() == 0                      # no hook thread is waiting on any of them
        assert meter.request(body=ask(), sandbox=OTHER, hard_usd=1000.0) == ("pass", ask())
    finally:
        released.set()
        KEPT.clear()


def test_one_kind_of_line_held_back_does_not_silence_another(direct, capsys):
    """Re-review 3: the limit is kept for each kind of line and each reason, so the owner reading which reasons the
    gateway sends sees every one of them within the minute."""
    capsys.readouterr()
    for reason in (pb.MIDDLEWARE_SESSION_END_REASON_UPSTREAM_FAILURE, pb.MIDDLEWARE_SESSION_END_REASON_DOWNSTREAM_DISCONNECT,
                   pb.MIDDLEWARE_SESSION_END_REASON_CANCELLATION):
        assert direct.request(ask(), ended=reason, after=1.0, hard_usd=1000.0) == ("pass", "finish")
    said = capsys.readouterr().err
    assert all(each in said for each in ("upstream_failure", "downstream_disconnect", "cancellation"))


def test_the_max_tokens_a_run_asks_for_is_logged_once_per_model_and_again_only_when_larger(direct, capsys):
    """So that the margin in docs/meter.md can be worked out from what Claude Code really sends: numbers and the
    model's name only, never anything else of the body."""
    capsys.readouterr()
    first = ask(max_tokens=32_000, stream=True, messages=[{"role": "user", "content": "secret prompt"}])
    assert direct.request(first) == ("pass", "finish")
    assert direct.request(ask(max_tokens=16_000, stream=True)) == ("pass", "finish")         # smaller: not logged
    said = capsys.readouterr().err
    assert said == (f"airlock meter: {SANDBOX} (run {KEY}): a call to claude-sonnet-5-5: max_tokens 32000, streamed, "
                    f"body {len(first)} bytes\n")
    assert "secret" not in said
    direct.ticks[0] += service.LOG_EVERY_S + 1
    assert direct.request(ask(max_tokens=64_000)) == ("pass", "finish")                     # larger: logged again
    assert "max_tokens 64000, not streamed" in capsys.readouterr().err
    assert direct.request(ask(model="claude-haiku-5-5", max_tokens=8_000)) == ("pass", "finish")   # another model
    assert "a call to claude-haiku-5-5: max_tokens 8000" in capsys.readouterr().err


def test_the_max_tokens_line_names_the_price_row_so_a_callers_spellings_cannot_multiply_it(direct, capsys):
    """Re-review: keyed by the caller's spelling, 200 suffixes wrote 200 lines. Keyed by the price row, the lines a
    run can make are bounded by the price table, and a forged name never reaches the log."""
    capsys.readouterr()
    ended = {"ended": pb.MIDDLEWARE_SESSION_END_REASON_CANCELLATION, "hard_usd": 1000.0}     # each slot given back
    for each in range(200):
        assert direct.request(ask(model=f"claude-sonnet-5-5[x{each}]", max_tokens=32_000), **ended) == ("pass", "finish")
    assert direct.request(ask(model="claude-sonnet-5-5[x\nforged line]", max_tokens=32_000), **ended) == ("pass", "finish")
    said = capsys.readouterr().err
    (line,) = [each for each in said.splitlines() if ": a call to " in each]
    assert "a call to claude-sonnet-5-5: max_tokens 32000" in line and "forged" not in said


def test_a_larger_max_tokens_seen_within_the_minute_reaches_the_log_once_the_minute_has_passed(direct, capsys):
    capsys.readouterr()
    assert direct.request(ask(max_tokens=32_000)) == ("pass", "finish")
    assert direct.request(ask(max_tokens=64_000)) == ("pass", "finish")       # within the minute: held, not lost
    assert "64000" not in capsys.readouterr().err
    direct.ticks[0] += service.LOG_EVERY_S + 1
    direct.hooks.sweep()                                                       # as the run's next request does
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "max_tokens 64000" in said
    direct.ticks[0] += service.LOG_EVERY_S + 1
    direct.hooks.sweep()
    assert capsys.readouterr().err == ""                                       # and only once


def test_the_largest_max_tokens_held_back_is_logged_when_the_meter_stops(direct, capsys):
    assert direct.request(ask(max_tokens=32_000)) == ("pass", "finish")
    assert direct.request(ask(max_tokens=128_000)) == ("pass", "finish")
    capsys.readouterr()
    direct.hooks.abandon_all()
    assert "max_tokens 128000" in capsys.readouterr().err



def test_status_says_when_the_meter_started_and_where_its_code_is(meter):
    said = client.status()
    assert abs(said["started"] - time.time()) < 120
    assert Path(said["code"]) == Path(service.__file__).resolve().parents[1]
