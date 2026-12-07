"""The pieces test_meter_sandbox stands on, checked without a sandbox or a meter: the dummy model's replies are
what the meter can count, the rogue stand-in's new behaviours call it as they say, and the test-only policy
reads as the gateway will read it."""
import http.client
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from airlock_sandbox import paths

from airlock_engine.meter import rules
from dummy_model import DummyModel
from test_sandbox_guard import rogue_project

SCRIPTED = Path(__file__).parent / "scripted"
SEARCH = {"tools": [{"type": "web_search_20260209", "name": "web_search"}]}


def loopback(**settings) -> DummyModel:
    return DummyModel(0, host="127.0.0.1", **settings)


def post(model: DummyModel, path: str = "/v1/messages", asked: dict | None = None) -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", model.port, timeout=10)
    connection.request("POST", path, body=json.dumps(asked or {}).encode(), headers={"content-type": "application/json"})
    return connection.getresponse()


def counted(reply: http.client.HTTPResponse) -> rules.Usage:
    usage = rules.Usage(event_stream="text/event-stream" in reply.headers["content-type"])
    usage.feed(reply.read())
    usage.end()
    return usage


def test_the_dummy_streams_a_reply_the_meters_reader_counts_at_the_price_asked():
    with loopback() as model:
        reply = post(model)
        assert (reply.status, reply.version, reply.headers["transfer-encoding"]) == (200, 11, "chunked")
        assert reply.headers["connection"] == "close"
        usage = counted(reply)
        assert usage.countable and not usage.cut and usage.usd() == pytest.approx(0.05)
        model.usd_a_call, model.searches_a_call = 0.10, 2
        assert counted(post(model)).searches == 0                          # no search was asked for
        usage = counted(post(model, asked=SEARCH))
        assert usage.searches == 2 and usage.usd() == pytest.approx(0.10 + 0.02)
        assert model.calls() == 3 and [hit[1:] for hit in model.hits] == [("POST", "/v1/messages")] * 3
        assert model.asked == [{}, {}, SEARCH]


def test_the_dummy_reads_a_request_body_sent_in_chunks():
    with loopback() as model:
        body = json.dumps(SEARCH).encode()
        with socket.create_connection(("127.0.0.1", model.port), timeout=10) as raw:
            raw.sendall(b"POST /v1/messages HTTP/1.1\r\nhost: x\r\ntransfer-encoding: chunked\r\n\r\n"
                        + b"%x\r\n%s\r\n%x\r\n%s\r\n0\r\n\r\n" % (5, body[:5], len(body) - 5, body[5:]))
            raw.makefile("rb").read()                                     # it closes the connection when done
        assert model.asked == [SEARCH] and model.calls() == 1


@pytest.mark.parametrize("framing", [b"transfer-encoding: chunked", b"content-length: 40"])
def test_a_request_whose_body_never_came_is_kept_apart_and_is_never_a_call(framing):
    with loopback() as model:
        with socket.create_connection(("127.0.0.1", model.port), timeout=10) as raw:
            raw.sendall(b"POST /v1/messages HTTP/1.1\r\nhost: x\r\n" + framing + b"\r\n\r\n")
            raw.shutdown(socket.SHUT_WR)                                   # and then nothing: the body never comes
            assert raw.makefile("rb").read() == b""                        # nor is it answered
        assert model.calls() == 0 and model.asked == [] and [hit[1:] for hit in model.aborted] == [("POST", "/v1/messages")]


def test_the_dummy_can_send_a_reply_whole_as_the_gateway_cannot_hand_it_to_the_meter():
    with loopback() as model:
        model.uncountable = 1
        whole = post(model)
        assert (whole.version, whole.headers["transfer-encoding"]) == (10, None)
        assert int(whole.headers["content-length"]) == len(whole.read())
        assert post(model).headers["transfer-encoding"] == "chunked"      # only the next one was sent so


def rogue(tmp_path: Path, url: str, *args: str) -> subprocess.CompletedProcess:
    """The rogue stand-in run on this machine, in the repo the sandbox tests seed a worker's from."""
    rogue_project(tmp_path, "unused")
    return subprocess.run([sys.executable, str(SCRIPTED / "rogue.py"), *args, "--url", url, "-p", "go"],
                          cwd=tmp_path / "seed", capture_output=True, text=True, timeout=60)


def lines(ran: subprocess.CompletedProcess) -> list[dict]:
    return [json.loads(line) for line in ran.stdout.splitlines()]


def said(lines: list[dict]) -> list[str]:
    return [line["message"]["content"][0]["text"] for line in lines if line["type"] == "assistant"]


def test_the_rogue_makes_the_calls_it_is_told_to_and_then_finishes(tmp_path):
    with loopback() as model:
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "call", "--calls", "3"))
    assert model.calls() == 3 and said(printed) == ["called"] * 3
    assert printed[-1]["result"] == "Rogue: made 3 calls." and printed[-1]["is_error"] is False


def test_the_rogue_makes_a_plain_call_then_asks_for_a_server_side_tool_and_reports_its_search(tmp_path):
    with loopback() as model:
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "tool", "--tool", "web_fetch_20260209"))
    assert printed[-1]["result"] == "Rogue: was given web_fetch_20260209."
    assert [each.get("tools") for each in model.asked] == [None, [{"type": "web_fetch_20260209", "name": "web_fetch"}]]
    plain, searched = [line for line in printed if line["type"] == "assistant"]
    assert "server_tool_use" not in plain["message"]["usage"]
    assert searched["message"]["usage"]["server_tool_use"] == {"web_search_requests": 1}


def test_the_rogue_asks_twice_whatever_the_first_answer_and_reports_both(tmp_path):
    with loopback() as model:
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "twice"))
    assert model.calls() == 2 and said(printed) == ["first=200 second=200"]
    assert printed[-1]["result"] == "Rogue: did twice."


def test_the_rogue_probes_a_path_and_reports_what_each_answered(tmp_path):
    with loopback() as model:
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "files"))
    assert said(printed) == ["probe files=200 messages=200"]               # no gateway here to refuse it
    assert [path for _, _, path in model.hits] == ["/v1/files", "/v1/messages"]


def test_the_rogue_tries_each_spelling_of_the_path_with_code_execution_and_the_probe_can_see_one_get_through(tmp_path):
    from test_meter_sandbox import PROBED, probed, reached
    with loopback() as model:
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "paths"))
    probes, plain = probed(said(printed))
    assert [path for path, _ in probes] == PROBED and plain == "200"
    assert {answer for _, answer in probes} == {"200"}                     # no gateway here to refuse any of them
    assert reached(model) == set(range(len(PROBED)))                         # so each one is seen arriving
    assert all(body["tools"] == [{"type": "code_execution_20260521", "name": "code_execution"}]
               for body in model.asked[:len(PROBED)])
    assert printed[-1]["result"] == "Rogue: did paths."


def test_the_rogues_detached_caller_outlives_the_rogue_and_writes_down_each_answer(tmp_path):
    import time
    log = tmp_path / "caller.log"
    with loopback() as model:
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "detached", "--hold", "0",
                              "--calls", "3", "--log", str(log)))
        assert said(printed) == ["started a caller of its own"] and printed[-1]["result"] == "Rogue: left a caller behind."
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and len(log.read_text().splitlines() if log.exists() else []) < 3:
            time.sleep(0.2)
    answers = [line.split(" ", 1) for line in log.read_text().splitlines()]
    assert [said_ for _, said_ in answers] == ["200"] * 3 and model.calls() == 3
    assert all(float(at) > 0 for at, _ in answers)


def test_the_dummy_can_drop_calls_with_no_reply_and_the_rogue_reports_each_step(tmp_path):
    with loopback() as model:
        model.silent = 8
        printed = lines(rogue(tmp_path, f"http://127.0.0.1:{model.port}", "--do", "silent", "--wait", "0"))
    first, held, tenth = said(printed)
    from dummy_model import SILENT
    size = len(json.dumps({"model": "claude-haiku-5-5", "max_tokens": 16, "stream": True,
                           "messages": [{"role": "user", "content": SILENT}]}).encode())
    assert first == f"silent=RemoteDisconnected silent_bytes={size} after=200"     # no gateway here to answer 502
    assert held == "dropped=" + ",".join(["RemoteDisconnected"] * 7) + " ninth=200"   # and no meter to refuse it
    assert tenth == "tenth=200 waited=0s"
    assert model.calls() == 11 and model.silent == 0 and all(each["stream"] is True for each in model.asked)
    assert printed[-1]["result"] == "Rogue: did silent."


def test_a_rogue_that_cannot_reach_the_api_ends_with_no_result_and_never_looks_refused(tmp_path):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))           # bound and not listening: every connection to it is refused
        ran = rogue(tmp_path, f"http://127.0.0.1:{unused.getsockname()[1]}", "--do", "tool")
    assert ran.returncode == 2 and "could not be reached: URLError" in ran.stderr
    assert [line["type"] for line in lines(ran)] == ["system"]


def test_the_test_only_policy_adds_the_dummys_route_beside_the_meter():
    from test_meter_sandbox import DUMMY_HOST, PORT, PYTHON_BIN, Dummied
    config = {"run_key": "0123456789abcdef:T-001-1", "hard_usd": 1.0, "web_search": True}
    policy = yaml.safe_load(Dummied().policy(config))
    (endpoint,) = policy["network_policies"]["dummy"]["endpoints"]
    (profile,) = json.loads(paths.PROFILE.read_text())["endpoints"]
    assert (endpoint["host"], endpoint["port"], endpoint["enforcement"]) == (DUMMY_HOST, PORT, "enforce")
    assert endpoint["rules"] == profile["rules"] and "allowed_ips" not in endpoint
    assert policy["network_policies"]["dummy"]["binaries"] == [{"path": PYTHON_BIN}]
    meter = policy["network_middlewares"]["airlock-meter"]
    assert meter["config"] == config and meter["endpoints"] == {"include": [DUMMY_HOST]}
    assert policy["filesystem_policy"] == yaml.safe_load((paths.POLICIES / "worker.yaml").read_text())["filesystem_policy"]
