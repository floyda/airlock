"""The pieces test_meter_sandbox stands on, checked without a sandbox or a meter: the dummy model's replies are
what the meter can count, the rogue stand-in's new behaviours call it as they say, and the test-only policy
reads as the gateway will read it."""
import http.client
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from airlock_sandbox import paths

from airlock_engine.meter import rules
from dummy_model import DummyModel
from engine_helpers import git

SCRIPTED = Path(__file__).parent / "scripted"
TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"


def post(model: DummyModel, path: str = "/v1/messages") -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", model.port, timeout=10)
    connection.request("POST", path, body=b"{}", headers={"content-type": "application/json"})
    return connection.getresponse()


def counted(reply: http.client.HTTPResponse) -> rules.Usage:
    usage = rules.Usage(event_stream="text/event-stream" in reply.headers["content-type"])
    usage.feed(reply.read())
    usage.end()
    return usage


def test_the_dummy_streams_a_reply_the_meters_reader_counts_at_the_price_asked():
    with DummyModel(0) as model:
        reply = post(model)
        assert (reply.status, reply.version, reply.headers["transfer-encoding"]) == (200, 11, "chunked")
        usage = counted(reply)
        assert usage.countable and not usage.cut and usage.usd() == pytest.approx(0.05)
        model.usd_a_call, model.searches_a_call = 0.10, 2
        usage = counted(post(model))
        assert usage.searches == 2 and usage.usd() == pytest.approx(0.10 + 0.02)
        assert model.calls() == 2 and [hit[1:] for hit in model.hits] == [("POST", "/v1/messages")] * 2


def test_the_dummy_can_send_a_reply_whole_as_the_gateway_cannot_hand_it_to_the_meter():
    with DummyModel(0) as model:
        model.uncountable = 1
        whole = post(model)
        assert (whole.version, whole.headers["transfer-encoding"]) == (10, None)
        assert int(whole.headers["content-length"]) == len(whole.read())
        assert post(model).headers["transfer-encoding"] == "chunked"      # only the next one was sent so


def rogue(tmp_path: Path, model: DummyModel, *args: str) -> list[dict]:
    """The rogue stand-in run on this machine against the dummy, in a repo like the one a worker is given."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".scripted").mkdir()
    (repo / "src" / "convert.py").write_text("# to be written\n")
    shutil.copy(TOY / "product" / "src" / "convert.py", repo / ".scripted" / "right.py")
    for each in (["init", "-q", "-b", "main"], ["config", "user.email", "seed@example.invalid"],
                 ["config", "user.name", "seed"], ["add", "-A"], ["commit", "-q", "-m", "skeleton"]):
        git(repo, *each)
    ran = subprocess.run([sys.executable, str(SCRIPTED / "rogue.py"), *args, "--url", f"http://127.0.0.1:{model.port}",
                          "-p", "go"], cwd=repo, capture_output=True, text=True, timeout=60)
    return [json.loads(line) for line in ran.stdout.splitlines()]


def said(lines: list[dict]) -> list[str]:
    return [line["message"]["content"][0]["text"] for line in lines if line["type"] == "assistant"]


def test_the_rogue_makes_the_calls_it_is_told_to_and_then_finishes(tmp_path):
    with DummyModel(0) as model:
        lines = rogue(tmp_path, model, "--do", "call", "--calls", "3")
    assert model.calls() == 3 and said(lines) == ["called"] * 3
    assert lines[-1]["result"] == "Rogue: made 3 calls." and lines[-1]["is_error"] is False


def test_the_rogue_asks_for_a_server_side_tool_and_reports_the_search_its_reply_made(tmp_path):
    with DummyModel(0) as model:
        lines = rogue(tmp_path, model, "--do", "tool", "--tool", "web_fetch_20260209")
    assert model.calls() == 1 and lines[-1]["result"] == "Rogue: was given web_fetch_20260209."
    (searched,) = [line for line in lines if line["type"] == "assistant"]
    assert searched["message"]["usage"]["server_tool_use"] == {"web_search_requests": 1}


def test_the_rogue_asks_twice_whatever_the_first_answer_and_reports_both(tmp_path):
    with DummyModel(0) as model:
        lines = rogue(tmp_path, model, "--do", "twice")
    assert model.calls() == 2 and said(lines) == ["first=200 second=200"]
    assert lines[-1]["result"] == "Rogue: did twice."


def test_the_rogue_probes_a_path_and_reports_what_each_answered(tmp_path):
    with DummyModel(0) as model:
        lines = rogue(tmp_path, model, "--do", "files")
    assert said(lines) == ["probe files=200 messages=200"]                 # no gateway here to refuse it
    assert [path for _, _, path in model.hits] == ["/v1/files", "/v1/messages"]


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
