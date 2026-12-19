import json

import pytest

from airlock_engine import worker

SID = "aa4d6655-d2b6-47e7-89bf-abb4d2ffe848"


def line(obj: dict) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def assistant(message_id: str, block: dict, *, read=11382, write=5682, error=None) -> bytes:
    obj = {"type": "assistant", "session_id": SID, "message": {
        "id": message_id, "model": "claude-sonnet-5-5", "content": [block],
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": write, "cache_read_input_tokens": read,
                  "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": write},
                  "output_tokens": 16}}}
    if error:
        obj["error"] = error
    return line(obj)


TOOL = {"type": "tool_use", "name": "Bash", "input": {"command": "date"}}
TEXT = {"type": "text", "text": "Done."}
INIT = line({"type": "system", "subtype": "init", "session_id": SID, "model": "claude-sonnet-5-5"})
RESULT = line({"type": "result", "subtype": "success", "is_error": False, "api_error_status": None, "session_id": SID,
               "num_turns": 6, "total_cost_usd": 0.0369, "result": "Done.", "usage": {"output_tokens": 530}})


def read(tmp_path, lines):
    calls: list[dict] = []
    reader = worker.Reader(tmp_path / "trajectory.jsonl", calls.append)
    for each in lines:
        reader.feed(each)
    reader.close()
    return reader, calls


def test_the_command_line_for_a_first_run_and_a_resumed_one():
    assert worker.command("do it", model="m-1", max_turns=7) == [
        "claude", "-p", "do it", "--output-format", "stream-json", "--verbose",
        "--dangerously-skip-permissions", "--max-turns", "7", "--model", "m-1", "--settings", '{"promptCacheTtl":"5m"}',
        *worker.NO_FETCH]
    resumed = worker.command("again", program=["python3", "w.py"], resume=SID)
    assert resumed[:4] == ["python3", "w.py", "-p", "again"] and resumed[resumed.index("--resume") + 1] == SID
    assert "--model" not in resumed and resumed[resumed.index("--max-turns") + 1] == "60"


def test_a_model_call_printed_as_several_lines_is_counted_once(tmp_path):
    lines = [INIT, assistant("msg_1", TOOL), assistant("msg_1", TOOL), assistant("msg_1", TOOL),
             line({"type": "user", "session_id": SID, "message": {"role": "user", "content": []}}),
             assistant("msg_2", TEXT, read=17064, write=297), RESULT]
    reader, calls = read(tmp_path, lines)
    assert reader.calls == 2 and reader.tool_calls == 3 and reader.session_id == SID
    assert calls == [
        {"session": SID, "message": "msg_1", "model": "claude-sonnet-5-5", "input": 2, "cache_read": 11382,
         "cache_write": 5682, "cache_write_1h": 5682, "searches": 0, "output": 16},
        {"session": SID, "message": "msg_2", "model": "claude-sonnet-5-5", "input": 2, "cache_read": 17064,
         "cache_write": 297, "cache_write_1h": 297, "searches": 0, "output": 16},
    ]
    assert reader.result["num_turns"] == 6 and reader.result["total_cost_usd"] == 0.0369


def test_every_line_is_kept_in_the_trajectory_as_it_arrives(tmp_path):
    calls: list[dict] = []
    reader = worker.Reader(tmp_path / "trajectory.jsonl", calls.append)
    reader.feed(INIT)
    assert (tmp_path / "trajectory.jsonl").read_bytes() == INIT   # on disk before the next line comes
    reader.feed(b"warning: not json\n")
    reader.feed(b'{"type": "result", "cut off')
    reader.close()
    assert (tmp_path / "trajectory.jsonl").read_bytes() == INIT + b"warning: not json\n" + b'{"type": "result", "cut off\n'
    assert reader.unreadable == 2 and reader.result is None and reader.session_id == SID


def test_lines_of_the_wrong_shape_do_not_stop_the_reading(tmp_path):
    lines = [b"[1, 2]\n", b'"text"\n', line({"type": "assistant"}), line({"type": "assistant", "message": {"id": 7}}),
             line({"type": "assistant", "message": {"id": "m", "content": "x", "usage": None}}), RESULT]
    reader, calls = read(tmp_path, lines)
    assert reader.unreadable == 2 and reader.calls == 1 and reader.result is not None
    assert calls[0]["input"] == 0 and calls[0]["model"] is None


def test_a_rejected_login_and_a_usage_limit_are_told_from_fields_not_text(tmp_path):
    assert read(tmp_path / "a", [INIT, RESULT])[0].fault() is None
    assert read(tmp_path / "b", [assistant("m", TEXT, error="authentication_failed")])[0].fault() == "login_rejected"
    assert read(tmp_path / "c", [assistant("m", TEXT, error="billing_error")])[0].fault() == "login_rejected"
    assert read(tmp_path / "d", [assistant("m", TEXT, error="rate_limit")])[0].fault() == "usage_limit"
    refused = line({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401,
                    "result": "authentication_failed looks like text and is not read"})
    assert read(tmp_path / "e", [refused])[0].fault() == "login_rejected"
    limited = line({"type": "result", "is_error": True, "api_error_status": 429})
    assert read(tmp_path / "f", [limited])[0].fault() == "usage_limit"
    worded = line({"type": "result", "is_error": True, "api_error_status": None, "result": "401 rate_limit"})
    assert read(tmp_path / "g", [worded])[0].fault() is None


def test_a_line_nested_too_deep_to_parse_is_only_unreadable(tmp_path):
    reader, _ = read(tmp_path, [b"[" * 200_000 + b"\n", INIT, RESULT])
    assert reader.unreadable == 1 and reader.result is not None and reader.session_id == SID


def test_every_assistant_line_is_reported_with_its_size(tmp_path):
    printed: list[tuple] = []
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, lambda model, size: printed.append((model, size)))
    first = json.dumps({"type": "assistant", "message": {"id": "m-1", "model": "claude-sonnet-5-5",
                                                         "content": [{"type": "text", "text": "x" * 50}]}}).encode()
    second = json.dumps({"type": "assistant", "message": {"id": "m-1", "model": "claude-sonnet-5-5",
                                                          "content": [{"type": "text", "text": "y"}]}}).encode()
    for line in (first, second, b'{"type": "system"}', b"not json"):
        reader.feed(line)
    reader.close()
    assert printed == [("claude-sonnet-5-5", len(first)), ("claude-sonnet-5-5", len(second))]


def test_a_call_reports_its_searches_and_each_web_search_call_is_heard(tmp_path):
    calls: list[dict] = []
    heard: list[str] = []
    reader = worker.Reader(tmp_path / "t.jsonl", calls.append, None, lambda: heard.append("search"))
    usage = {"input_tokens": 5, "server_tool_use": {"web_search_requests": 2}}
    blocks = [{"type": "tool_use", "name": "WebSearch", "input": {"query": "q"}},
              {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]
    reader.feed(json.dumps({"type": "assistant", "message": {"id": "m-1", "model": "claude-sonnet-5-5",
                                                             "content": blocks, "usage": usage}}).encode())
    reader.feed(json.dumps({"type": "assistant", "message": {"id": "m-2", "model": "claude-sonnet-5-5", "content": [],
                                                             "usage": {"server_tool_use": "two"}}}).encode())
    reader.close()
    assert [call["searches"] for call in calls] == [2, 0] and heard == ["search"] and reader.tool_calls == 2


def test_an_assistant_line_with_no_message_still_counts_towards_the_spend(tmp_path):
    printed: list[tuple] = []
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, lambda model, size: printed.append((model, size)))
    odd = json.dumps({"type": "assistant", "message": "x" * 40}).encode()
    reader.feed(odd)
    reader.close()
    assert printed == [(None, len(odd))]


def test_web_fetch_is_off_for_every_worker_and_web_search_only_where_the_lane_switches_it_off():
    fresh = worker.command("do it", model="claude-sonnet-5-5")
    resumed = worker.command("do it", resume="s-1", program=["python3", "stand_in.py"], web_search=False)
    assert tuple(fresh[-len(worker.NO_FETCH):]) == worker.NO_FETCH and "WebSearch" not in fresh
    assert tuple(resumed[-len(worker.NO_WEB):]) == worker.NO_WEB
    assert worker.NO_FETCH[1:] == ("WebFetch", *worker.IDLE)
    assert set(worker.NO_WEB[1:]) == {"WebSearch", "WebFetch", *worker.IDLE}
    assert worker.NO_FETCH[0] == worker.NO_WEB[0] and worker.NO_WEB[0].startswith("--")   # Task 1's spelling
    assert resumed[resumed.index("--resume") + 1] == "s-1"          # the flag's values did not swallow anything


def closing(status, text):
    return json.dumps({"type": "result", "is_error": True, "api_error_status": status, "result": text}).encode()


def refusal(error="middleware_denied", **more):
    return "Failed to authenticate. API Error: 403 " + json.dumps({"error": error, "detail": "x", **more})


@pytest.mark.parametrize("line, kind, denied", [
    (closing(403, refusal(reason_code="spend_cap_exceeded")), "over_budget", True),
    (closing(403, refusal(reason_code="daily_cap_exceeded")), "daily_limit", True),
    (closing(403, refusal(reason_code="heartbeat_stale")), "worker_lost", True),
    (closing(403, refusal(reason_code="unknown_sandbox")), "worker_lost", True),
    (closing(403, refusal(reason_code="model_unpriced")), "misconfigured", True),
    (closing(403, refusal(reason_code="bad_config")), "misconfigured", True),
    (closing(403, refusal(reason_code="reply_not_countable")), "meter_fault", True),
    (closing(403, refusal(reason_code="meter_fault")), "meter_fault", True),
    (closing(403, refusal(reason_code="server_tool_refused")), "worker_crashed", True),
    (closing(403, refusal(reason_code="a_code_from_a_later_meter")), "worker_crashed", True),
    (closing(403, refusal()), "worker_crashed", True),
    (closing(403, refusal("middleware_failed", failure_code="middleware_unavailable")), "meter_unreachable", True),
    (closing(403, "Failed to authenticate. API Error: 403 Forbidden"), "login_rejected", False),
    (closing(403, 'API Error: 403 {"error": {"type": "permission_error"}}'), "login_rejected", False),
    (closing(403, "middleware_denied spend_cap_exceeded"), "login_rejected", False),       # words, not the member
    (closing(403, 'API Error: 403 {"error":"middleware_denied","reason_code":'), "login_rejected", False),
    (closing(401, refusal(reason_code="spend_cap_exceeded")), "login_rejected", False),
    (closing(403, None), "login_rejected", False),
])
def test_a_refusal_at_the_gateway_is_told_from_a_rejected_login_by_its_members_not_its_wording(tmp_path, line, kind, denied):
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, gateway=True)
    reader.feed(line)
    reader.close()
    assert (reader.fault(), reader.denied) == (kind, denied)


# A worker that asked for something it may not have: a path, a body field, a tool, more calls at once than
# Claude Code ever makes. Each is named in the table, not left to the default for a code nobody knew.
ASKED_FOR_TOO_MUCH = ["server_tool_refused", "mcp_server_refused", "body_too_large", "body_unreadable",
                      "body_not_inspectable", "path_refused", "body_field_refused", "calls_in_flight"]


@pytest.mark.parametrize("code", ASKED_FOR_TOO_MUCH)
def test_a_refusal_for_asking_too_much_is_named_in_the_table_as_a_crashed_worker_and_keeps_its_code(tmp_path, code):
    assert worker.DENIALS[code] == "worker_crashed"
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, gateway=True)
    reader.feed(closing(403, refusal(reason_code=code)))
    reader.close()
    assert (reader.fault(), reader.denied, reader.reason) == ("worker_crashed", True, code)


def test_a_lane_with_no_meter_reads_a_refusal_shaped_403_as_a_rejected_login(tmp_path):
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None)
    reader.feed(closing(403, refusal(reason_code="spend_cap_exceeded")))
    reader.close()
    assert (reader.fault(), reader.denied, reader.reason) == ("login_rejected", False, None)


@pytest.mark.parametrize("line, reason", [
    (closing(403, refusal(reason_code="reply_not_countable")), "reply_not_countable"),
    (closing(403, refusal("middleware_failed", failure_code="middleware_unavailable")), "middleware_unavailable"),
    (closing(403, refusal()), "no reason"),
    (closing(403, refusal(reason_code="not a code; tok-12345")), "an unreadable reason"),
    (closing(403, "Failed to authenticate. API Error: 403 Forbidden"), None),
])
def test_the_reason_a_gateway_refusal_gives_is_kept_only_when_it_is_a_code(tmp_path, line, reason):
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, gateway=True)
    reader.feed(line)
    reader.close()
    reader.fault()
    assert reader.reason == reason


@pytest.mark.parametrize("ident, kept", [
    ("0b6f1d6e-3c1a-4a5e-9a8b-2f4c1d0e9b7a", True),     # the form Claude Code gives (a UUID), as rogue.py prints
    ("s-1", True),
    ("s-\u00001", False), ("", False), ("../x", False), ("a b", False), ("x" * 200, False),
])
def test_a_session_id_is_kept_only_in_the_form_claude_code_gives(tmp_path, ident, kept):
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None)
    reader.feed(json.dumps({"type": "system", "subtype": "init", "session_id": ident}).encode())
    reader.close()
    assert reader.session_id == (ident if kept else None)


def test_a_line_over_the_cap_is_not_kept_whole_and_is_priced_as_output_and_marks_the_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "MAX_LINE_BYTES", 100)
    printed: list[tuple] = []
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, lambda model, size: printed.append((model, size)))
    reader.feed(json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}).encode())
    reader.feed(b"x" * 500 + b"\n")
    reader.close()
    kept = (tmp_path / "t.jsonl").read_bytes().splitlines()
    assert len(kept) == 2 and json.loads(kept[1]) == {"type": "airlock_line_cut", "bytes": 501}
    assert printed == [(None, 501)] and reader.overflow == "a line of 501 bytes, over the 100-byte cap"


def test_a_trajectory_over_its_cap_stops_growing_and_marks_the_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "MAX_TRAJECTORY_BYTES", 1000)
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None)
    line = json.dumps({"type": "system", "pad": "y" * 80}).encode()
    for _ in range(50):
        reader.feed(line)
    reader.close()
    assert (tmp_path / "t.jsonl").stat().st_size <= 1000
    assert reader.overflow == "more than 1000 bytes of output"


def _codes_the_meter_can_give() -> set[str]:
    """Every reason code the meter's source can hand the gateway: what its refusing functions return, what is
    passed to _deny and _block, and what is put in a `reason`. Read from the source, so a code the meter side adds
    is found here without anyone listing it."""
    import ast
    from pathlib import Path
    from airlock_engine import meter
    folder = Path(meter.__file__).parent
    found: set[str] = set()

    def strings(node: ast.AST) -> set[str]:
        return {each.value for each in ast.walk(node) if isinstance(each, ast.Constant) and isinstance(each.value, str)
                and worker.CODE.fullmatch(each.value) and "_" in each.value}

    for name in ("rules.py", "service.py"):
        tree = ast.parse((folder / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in ("decide", "read_body", "_refusal"):
                for each in ast.walk(node):
                    if isinstance(each, ast.Return) and each.value is not None:
                        value = each.value.elts[0] if isinstance(each.value, ast.Tuple) else each.value
                        found |= strings(value)
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("_deny", "_block"):
                found |= strings(node)
            if isinstance(node, ast.Assign) and any(
                    isinstance(target, (ast.Name, ast.Tuple)) and "reason" in ast.dump(target) for target in node.targets):
                value = node.value
                found |= strings(value.elts[0] if isinstance(value, ast.Tuple) else value)
    return found


def test_every_reason_code_the_meter_can_give_is_named_in_the_engines_table():
    codes = _codes_the_meter_can_give()
    assert {"path_refused", "calls_in_flight", "heartbeat_stale", "reply_not_countable", "body_field_refused"} <= codes
    assert codes - set(worker.DENIALS) == set(), "a meter reason code the engine does not map"


def test_with_attribution_off_the_command_carries_settings_that_turn_claude_code_s_attribution_off():
    argv = worker.command("do it", attribution=False, web_search=False)
    given = json.loads(argv[argv.index("--settings") + 1])
    assert given == {"promptCacheTtl": "5m", "attribution": {"commit": "", "pr": ""}, "includeCoAuthoredBy": False}
    assert tuple(argv[-len(worker.NO_WEB):]) == worker.NO_WEB


def test_a_message_claude_code_made_up_after_a_call_failed_is_a_call_but_not_an_answered_one(tmp_path):
    from engine_helpers import unanswered

    reader, _ = read(tmp_path / "a", unanswered())
    assert reader.calls == 1 and reader.answered == 0 and reader.unanswered() and reader.fault() is None
    reader, _ = read(tmp_path / "b", [INIT, assistant("m", TEXT), RESULT])
    assert reader.answered == 1 and not reader.unanswered()
    marked = line({"type": "assistant", "session_id": SID, "error": "unknown",
                   "message": {"id": "x", "model": "claude-sonnet-5-5", "content": [TEXT]}})
    assert read(tmp_path / "c", [marked, RESULT])[0].answered == 0


@pytest.mark.parametrize("search", [True, False])
def test_a_worker_is_started_with_the_scheduling_and_messaging_tools_disallowed(search):
    argv = worker.command("do it", web_search=search)
    off = argv[argv.index("--disallowedTools") + 1:]
    assert {"ScheduleWakeup", "CronCreate", "CronDelete", "CronList", "RemoteTrigger", "PushNotification",
            "SendMessage", "SendToProject", "SendToProjectContext"} <= set(off)
