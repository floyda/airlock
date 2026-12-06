import gzip
import json
import sqlite3

import pytest

from airlock_engine import prices
from airlock_engine.meter import rules, store

OK = {"run_key": "p:T-001-1", "hard_usd": 3.0}
SANDBOX = "airlock-worker-aa11"


@pytest.fixture
def books(tmp_path):
    now = [1_800_000_000.0]
    held = store.Store(tmp_path, clock=lambda: now[0])
    held.tick = lambda seconds: now.__setitem__(0, now[0] + seconds)
    held.beat(SANDBOX, OK["run_key"])
    yield held
    held.close()


def test_a_known_sandbox_with_a_fresh_beat_and_room_in_every_budget_is_let_through(books):
    assert rules.decide(books, OK, SANDBOX) is None


def test_a_beat_from_the_future_is_not_fresh(books):
    books.tick(-3600)                                          # the clock moved back: the engine may be long dead
    assert rules.decide(books, OK, SANDBOX) == "heartbeat_stale"


def test_a_beat_a_few_seconds_in_the_future_is_fresh(books):
    """Review Minor 3: a small step back of the clock just after a beat must not cost the run its worker."""
    assert rules.FUTURE_S == 5
    books.tick(-5)
    assert rules.decide(books, OK, SANDBOX) is None
    books.tick(-0.01)
    assert rules.decide(books, OK, SANDBOX) == "heartbeat_stale"


def test_each_refusal_has_its_own_reason_code(books):
    assert rules.decide(books, OK, "airlock-worker-zz99") == "unknown_sandbox"
    assert rules.decide(books, OK | {"run_key": "someone:elses"}, SANDBOX) == "unknown_sandbox"
    books.tick(rules.STALE_AFTER_S + 1)
    assert rules.decide(books, OK, SANDBOX) == "heartbeat_stale"
    books.beat(SANDBOX, OK["run_key"])
    books.add(OK["run_key"], SANDBOX, 2.99)
    assert rules.decide(books, OK, SANDBOX) is None
    books.add(OK["run_key"], "airlock-worker-bb22", 0.01)      # the ticket's other sandbox takes it to the cap
    assert rules.decide(books, OK, SANDBOX) == "spend_cap_exceeded"
    books.set_daily(2.50)
    assert rules.decide(books, OK, SANDBOX) == "daily_cap_exceeded"      # the daily limit is said first


def test_the_daily_limit_stops_every_sandbox_whatever_its_own_budget(books):
    books.set_daily(1.00)
    books.add("q:T-007-1", "airlock-worker-cc33", 1.00)        # another lane, another ticket
    assert rules.decide(books, OK, SANDBOX) == "daily_cap_exceeded"
    books.set_daily(5.00)                                      # raised: takes effect at once
    assert rules.decide(books, OK, SANDBOX) is None


@pytest.mark.parametrize("config", [{}, {"run_key": "x"}, {"run_key": "", "hard_usd": 1}, {"run_key": "x", "hard_usd": 0},
                                    {"run_key": "x", "hard_usd": "3"}, {"run_key": 7, "hard_usd": 1},
                                    {"run_key": "x", "hard_usd": True}, {"run_key": "x", "hard_usd": 1, "web_search": "yes"},
                                    {"run_key": "x", "hard_usd": 1, "web_search": 1},
                                    {"run_key": "x", "hard_usd": float("nan")}, {"run_key": "x", "hard_usd": float("inf")},
                                    {"run_key": "x", "hard_usd": 10 ** 400}])
def test_a_policy_config_the_meter_cannot_use_is_refused(books, config):
    assert rules.config_problem(config) is not None and rules.decide(books, config, SANDBOX) == "bad_config"
    assert rules.config_problem(OK) is None


def test_search_is_on_only_when_the_config_says_true():
    assert rules.config_problem(OK | {"web_search": True}) is None and rules.config_problem(OK | {"web_search": False}) is None
    assert rules.searching(OK | {"web_search": True}) is True
    assert rules.searching(OK | {"web_search": False}) is False and rules.searching(OK) is False


def test_a_meter_whose_own_files_cannot_be_used_refuses_and_does_not_crash(books, tmp_path):
    """Review Focus 5."""
    (tmp_path / "meter.json").write_text('{"daily_usd": 4')    # half-written
    assert rules.decide(books, OK, SANDBOX) == "meter_fault"
    (tmp_path / "meter.json").unlink()
    assert rules.decide(books, OK, SANDBOX) is None

    def broken(*args):
        raise sqlite3.OperationalError("database is locked")

    books.run_total = broken
    assert rules.decide(books, OK, SANDBOX) == "meter_fault"


def body(**over) -> bytes:
    return json.dumps({"model": "claude-sonnet-5-5", "max_tokens": 10, "messages": []} | over).encode()


SEARCH = {"type": "web_search_20260209", "name": "web_search"}
FETCH = {"type": "web_fetch_20260209", "name": "web_fetch"}
SERVER = {"type": "url", "url": "https://example.invalid", "name": "x"}


@pytest.mark.parametrize("sent, reason", [
    (body(), None),
    (body(tools=[{"name": "Bash", "description": "run", "input_schema": {}}, {"type": "custom", "name": "Edit"}]), None),
    (body(model="claude-sonnet-5-5[1m]"), None),
    (body(tools=[{"name": "Bash"}, {"type": "code_execution_20260521", "name": "code_execution"}]), "server_tool_refused"),
    (body(tools=[{"type": "mcp_toolset", "mcp_server_name": "x"}]), "server_tool_refused"),
    (body(tools=[FETCH]), "server_tool_refused"),
    (body(tools=["web_search"]), "server_tool_refused"),
    (body(tools={"type": "custom"}), "body_unreadable"),
    (body(mcp_servers=[SERVER]), "mcp_server_refused"),
    (body(mcp_servers=[]), None),
    (body(model="some-other-model"), "model_unpriced"),
    (json.dumps({"messages": []}).encode(), "model_unpriced"),
    (b"not json", "body_unreadable"),
    (b"[]", "body_unreadable"),
    (b"", "body_unreadable"),
    (b'{"model": "claude-sonnet-5-5", "tools": [' + json.dumps(FETCH).encode() + b'], "tools": []}', "body_unreadable"),
    (b'{"model": "claude-sonnet-5-5", "tools": [{"type": "web_fetch_20260209", "type": "custom"}]}', "body_unreadable"),
    (b'{"model": "claude-sonnet-5-5", "mcp_servers": [' + json.dumps(SERVER).encode() + b'], "mcp_servers": []}',
     "body_unreadable"),
    (b'{"model": "claude-sonnet-5-5", "metadata": {"a": 1, "a": 1}}', "body_unreadable"),
    (b'{"model": "claude-sonnet-5-5", "max_tokens": NaN}', "body_unreadable"),
    (b'{"model": "claude-sonnet-5-5", "temperature": Infinity}', "body_unreadable"),
])
def test_a_request_body_is_let_through_only_with_a_priced_model_and_plain_tools(sent, reason):
    # The lane's search setting changes nothing for a body that does not ask for web search.
    assert rules.body_refusal(sent) == reason and rules.body_refusal(sent, search=True) == reason


@pytest.mark.parametrize("tools, off, on", [
    ([SEARCH], "server_tool_refused", None),
    ([{"name": "Bash"}, SEARCH | {"max_uses": 8}], "server_tool_refused", None),
    ([SEARCH, FETCH], "server_tool_refused", "server_tool_refused"),
    ([SEARCH, {"type": "code_execution_20260521", "name": "code_execution"}], "server_tool_refused", "server_tool_refused"),
    ([SEARCH, {"type": "mcp_toolset", "mcp_server_name": "x"}], "server_tool_refused", "server_tool_refused"),
    ([SEARCH, "web_search_20260209"], "server_tool_refused", "server_tool_refused"),        # not an object
    ([{"type": "web_search", "name": "web_search"}], "server_tool_refused", "server_tool_refused"),   # no version
    ([{"type": "Web_search_20260209", "name": "web_search"}], "server_tool_refused", "server_tool_refused"),
    ([{"type": 7, "name": "web_search"}], "server_tool_refused", "server_tool_refused"),
])
def test_web_search_is_the_one_server_tool_and_only_on_a_lane_that_has_it_on(tools, off, on):
    """Review Focus 6."""
    assert rules.body_refusal(body(tools=tools)) == off
    assert rules.body_refusal(body(tools=tools), search=True) == on


def test_web_search_does_not_bring_a_remote_mcp_server_with_it():
    assert rules.body_refusal(body(tools=[SEARCH], mcp_servers=[SERVER]), search=True) == "mcp_server_refused"


def test_a_body_over_the_limit_is_refused_unread():
    assert rules.body_refusal(b" " * (rules.MAX_BODY + 1)) == "body_too_large"


STREAM = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"claude-sonnet-5-5","usage":'
          b'{"input_tokens":1000,"cache_read_input_tokens":4000,"cache_creation_input_tokens":3000,'
          b'"cache_creation":{"ephemeral_1h_input_tokens":1000},"output_tokens":1}}}\n\n'
          b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"hi"}}\n\n'
          b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":500}}\n\n')
EXPECTED = prices.cost("claude-sonnet-5-5", input=1000, output=500, cache_read=4000, cache_write=3000, cache_write_1h=1000)


@pytest.mark.parametrize("pieces", [1, 7, len(STREAM)])
def test_usage_is_read_from_a_stream_however_it_is_cut_up(pieces):
    usage = rules.Usage(event_stream=True)
    step = max(1, len(STREAM) // pieces)
    for start in range(0, len(STREAM), step):
        usage.feed(STREAM[start:start + step])
    usage.end()
    assert usage.model == "claude-sonnet-5-5" and usage.usd() == pytest.approx(EXPECTED)
    assert usage.searches == 0 and usage.countable


def with_searches(used: bytes) -> bytes:
    """STREAM, with its last usage carrying `server_tool_use` as given."""
    return STREAM.replace(b'"usage":{"output_tokens":500}', b'"usage":{"output_tokens":500,"server_tool_use":' + used + b'}')


SEARCHED = with_searches(b'{"web_search_requests":3}')


def test_searches_are_read_from_a_replys_usage_and_cost_a_cent_each():
    usage = rules.Usage(event_stream=True)
    usage.feed(SEARCHED)
    usage.end()
    assert (usage.searches, usage.countable) == (3, True) and usage.usd() == pytest.approx(EXPECTED + 0.03)


@pytest.mark.parametrize("used", [b'{"web_search_requests":"3"}', b'{"web_search_requests":-1}',
                                  b'{"web_search_requests":true}', b'[]', b'"three"'])
def test_a_search_count_that_cannot_be_read_makes_the_reply_uncountable(used):
    usage = rules.Usage(event_stream=True)
    usage.feed(with_searches(used))
    usage.end()
    assert usage.countable is False and usage.usd() == pytest.approx(EXPECTED)   # what could be read still counts


def test_usage_is_read_from_a_whole_json_reply_and_a_reply_with_none_costs_nothing():
    usage = rules.Usage(event_stream=False)
    usage.feed(json.dumps({"model": "claude-haiku-5-5", "usage": {"input_tokens": 2_000_000, "output_tokens": 0}}).encode())
    usage.end()
    # priced from the table
    assert usage.usd() == pytest.approx(prices.cost("claude-haiku-5-5", input=2_000_000)) and usage.countable
    error = rules.Usage(event_stream=False)
    error.feed(b'{"error": {"type": "overloaded_error"}}')
    error.end()
    assert error.usd() == 0.0 and error.countable


@pytest.mark.parametrize("sent", [b"not json", b"", b"[]", b'"text"', b'{"usage": {"output_tokens": 9}',
                                  gzip.compress(b'{"usage": {"output_tokens": 9}}')])
def test_a_whole_reply_that_is_not_one_json_object_is_uncountable(sent):
    usage = rules.Usage(event_stream=False)
    usage.feed(sent)
    usage.end()
    assert usage.countable is False


def test_a_whole_reply_cut_off_at_the_limit_is_uncountable():
    usage = rules.Usage(event_stream=False)
    usage.feed(b'{"pad": "' + b"x" * rules.MAX_BODY + b'", "usage": {"output_tokens": 9}}')
    usage.end()
    assert usage.countable is False


@pytest.mark.parametrize("line", [b"data: {not json\n\n", b"data: [1, 2]\n\n", b"data: {cut off at the end"])
def test_a_stream_with_an_event_that_cannot_be_read_is_uncountable(line):
    usage = rules.Usage(event_stream=True)
    usage.feed(STREAM + line)
    usage.end()
    assert usage.countable is False and usage.usd() == pytest.approx(EXPECTED)   # what could be read still counts


def test_a_reply_from_a_model_with_no_price_is_counted_at_the_dearest_rate():
    usage = rules.Usage(event_stream=False)
    usage.feed(json.dumps({"model": "mystery", "usage": {"output_tokens": 1_000_000}}).encode())
    usage.end()
    assert usage.usd() == pytest.approx(prices.DEAREST.output)


STOP = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'


def run(data: bytes, *, stream: bool = True) -> rules.Usage:
    usage = rules.Usage(event_stream=stream)
    usage.feed(data)
    usage.end()
    return usage


def test_a_stream_that_ends_with_its_message_stop_is_not_cut():
    usage = run(STREAM + STOP)
    assert usage.cut is False and usage.countable and usage.usd() == pytest.approx(EXPECTED)


def test_a_stream_cut_off_after_its_start_is_counted_for_the_text_it_carried_and_stays_countable():
    text = "x" * 300_000
    started = STREAM.split(b"event: content_block_delta")[0]
    delta = json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}).encode()
    usage = run(started + b"data: " + delta + b"\n\n")
    assert usage.cut is True and usage.countable
    assert usage.usd() == pytest.approx(prices.cost("claude-sonnet-5-5", input=1000, output=100_000, cache_read=4000,
                                                    cache_write=3000, cache_write_1h=1000))


def test_the_estimate_for_a_cut_stream_reads_thinking_and_partial_json_and_never_lowers_a_reported_count():
    started = STREAM.split(b"event: content_block_delta")[0]
    sent = b""
    for delta in ({"thinking": "t" * 30}, {"partial_json": "j" * 30}, {"text": "é" * 15}):    # 30 bytes each
        sent += b"data: " + json.dumps({"type": "content_block_delta", "delta": delta}, ensure_ascii=False).encode() + b"\n\n"
    usage = run(started + sent)
    assert usage.usd() == pytest.approx(prices.cost("claude-sonnet-5-5", input=1000, output=30, cache_read=4000,
                                                    cache_write=3000, cache_write_1h=1000))
    assert run(STREAM).usd() == pytest.approx(EXPECTED)        # reported 500 beats an estimate of 1


@pytest.mark.parametrize("sent", [gzip.compress(STREAM + STOP), STREAM.replace(b"\n", b"\r"), b""])
def test_a_stream_in_which_no_event_could_be_read_is_uncountable(sent):
    assert run(sent).countable is False


def test_an_error_only_stream_is_countable_and_costs_nothing():
    usage = run(b'event: error\ndata: {"type":"error","error":{"type":"overloaded_error"}}\n\n')
    assert usage.countable and usage.cut is False and usage.usd() == 0.0


def delta(usage: bytes) -> bytes:
    return STREAM + b'event: message_delta\ndata: {"type":"message_delta","usage":' + usage + b'}\n\n' + STOP


@pytest.mark.parametrize("usage", [b'{"input_tokens":null}', b'{"output_tokens":null,"cache_read_input_tokens":null}',
                                   b'{"server_tool_use":null}', b'{"cache_creation":null}'])
def test_a_null_count_is_taken_as_absent_and_drops_nothing_already_read(usage):
    got = run(delta(usage))
    assert got.countable and got.usd() == pytest.approx(EXPECTED)


@pytest.mark.parametrize("usage", [b'{"input_tokens":"5"}', b'{"output_tokens":"100000"}', b'{"input_tokens":-1}',
                                   b'{"output_tokens":1.5}', b'{"cache_read_input_tokens":true}',
                                   b'{"cache_creation":{"ephemeral_1h_input_tokens":"9"}}', b'{"cache_creation":[]}'])
def test_a_count_that_is_present_and_unreadable_is_uncountable_and_drops_nothing_already_read(usage):
    got = run(delta(usage))
    assert got.countable is False and got.usd() == pytest.approx(EXPECTED)


def test_a_count_that_falls_in_a_later_event_does_not_lower_what_was_read():
    assert run(delta(b'{"input_tokens":0,"output_tokens":3}')).usd() == pytest.approx(EXPECTED)


def test_a_stream_line_that_never_ends_is_uncountable_instead_of_held_without_limit():
    usage = rules.Usage(event_stream=True)
    usage.feed(STREAM)
    usage.feed(b"data: " + b"x" * (rules.MAX_BODY + 1))
    usage.end()
    assert usage.countable is False and usage.usd() == pytest.approx(EXPECTED)


def test_an_absurd_count_prices_as_infinite_and_does_not_raise():
    usage = run(json.dumps({"model": "mystery", "usage": {"output_tokens": 10 ** 400}}).encode(), stream=False)
    assert usage.usd() == float("inf")


def test_spend_of_an_infinite_cost_trips_both_caps(books):
    books.add(OK["run_key"], SANDBOX, run(json.dumps({"model": "mystery", "usage": {"output_tokens": 10 ** 400}}).encode(),
                                           stream=False).usd())
    assert rules.decide(books, OK, SANDBOX) == "spend_cap_exceeded"
    books.set_daily(1000)
    assert rules.decide(books, OK, SANDBOX) == "daily_cap_exceeded"


def test_two_messages_in_one_stream_are_not_countable():
    assert run(STREAM + STOP + STREAM + STOP).countable is False


def test_the_meters_list_of_allowed_routes_is_the_provider_profiles_list():
    """One list in code; both profiles must say the same, or the gateway and the meter disagree about the wall."""
    from pathlib import Path
    folder = Path(__file__).resolve().parents[2] / "images" / "providers"
    for name in ("airlock-model.json", "airlock-model-key.json"):
        (endpoint,) = json.loads((folder / name).read_text())["endpoints"]
        assert tuple((rule["allow"]["method"], rule["allow"]["path"]) for rule in endpoint["rules"]) == rules.ROUTES


@pytest.mark.parametrize("method, path, query, where", [
    ("POST", "/v1/messages", "", "model"),
    ("POST", "/v1/messages", "beta=true", "model"),        # Claude Code's own spelling of a call to the model
    ("HEAD", "/api/hello", "", "other"),
    ("GET", "/api/hello", "", "other"),
    ("GET", "/api/claude_code/settings", "", "other"),
    ("GET", "/api/claude_code/policy_limits", "", "other"),
    ("GET", "/api/claude_cli/bootstrap", "", "other"),
    ("POST", "/api/event_logging/v2/batch", "", "other"),
    ("POST", "/api/eval/sdk-abc_123", "", "other"),
    ("GET", "/mcp-registry/v0/servers", "version=latest&limit=100", "other"),   # a query there is read by no one
    # Every spelling the review probed, and more: none of them is a route.
    ("POST", "/v1/messages/", "", None),
    ("POST", "/v1/messages/batches", "", None),
    ("POST", "//v1/messages", "", None),
    ("POST", "/V1/MESSAGES", "", None),
    ("POST", "/v1/%6dessages", "", None),
    ("POST", "/api/eval/../../v1/messages", "", None),
    ("POST", "/v1/messages", "beta=true&x=1", None),
    ("POST", "/v1/messages", "x=1", None),
    ("post", "/v1/messages", "", None),
    ("GET", "/v1/messages", "", None),
    ("PUT", "/api/hello", "", None),
    ("GET", "/api/hello/", "", None),
    ("POST", "/api/eval/", "", None),
    ("POST", "/api/eval/a/b", "", None),
    ("POST", "/api/eval/..", "", None),
    ("POST", "/api/eval/.", "", None),
    ("POST", "/api/eval/%2e%2e", "", None),
    ("POST", "/api/eval//", "", None),
    ("POST", "/v1/files", "", None),
    ("POST", "", "", None),
])
def test_only_the_allowed_method_and_path_pairs_are_routes(method, path, query, where):
    assert rules.route(method, path, query) == where


def test_a_usage_object_in_a_reply_is_noticed_even_when_it_is_empty():
    assert run(b'{"usage": {}}', stream=False).reported is True
    assert run(b'{"ok": true}', stream=False).reported is False


SEEN = {"context_management": {"edits": []}, "diagnostics": {}, "max_tokens": 32000, "messages": [], "metadata": {},
        "model": "claude-sonnet-5-5", "output_config": {}, "stream": True, "system": [], "thinking": {"type": "adaptive"},
        "thread": {}, "tools": [], "temperature": 1, "top_p": 0.9, "top_k": 5, "stop_sequences": [], "tool_choice": {},
        "mcp_servers": []}


def test_the_top_level_keys_claude_code_sends_are_allowed():
    assert set(SEEN) == set(rules.BODY_KEYS)
    assert rules.body_refusal(json.dumps(SEEN).encode()) is None


@pytest.mark.parametrize("key, value", [("speed", "fast"), ("fallbacks", [{"model": "claude-fable-5-1"}]),
                                        ("service_tier", "priority"), ("inference_geo", "us"), ("container", "c"),
                                        ("Model", "x")])
def test_any_other_top_level_key_is_refused_as_it_may_change_the_price_unseen(key, value):
    """Review I4."""
    assert rules.body_refusal(body(**{key: value})) == "body_field_refused"


def priced(usage: dict, model: str = "claude-sonnet-5-5") -> rules.Usage:
    return run(json.dumps({"model": model, "usage": usage}).encode(), stream=False)


def test_a_reply_billed_in_iterations_is_booked_at_the_larger_of_their_sum_and_the_top_level():
    """Fallbacks and server-side compaction bill each step at its own model, and report it in `iterations`."""
    steps = [{"model": "claude-fable-5-1", "input_tokens": 1000, "output_tokens": 5000},
             {"input_tokens": 10, "output_tokens": 10},                          # no model: the reply's own
             {"model": "mystery", "output_tokens": 100}]                         # unknown: the dearest row
    got = priced({"input_tokens": 1000, "output_tokens": 100, "iterations": steps})
    assert got.countable
    assert got.usd() == pytest.approx(prices.cost("claude-fable-5-1", input=1000, output=5000)
                                      + prices.cost("claude-sonnet-5-5", input=10, output=10)
                                      + prices.cost("mystery", output=100))
    small = priced({"input_tokens": 1000, "output_tokens": 100, "iterations": [{"input_tokens": 1, "output_tokens": 1}]})
    assert small.usd() == pytest.approx(prices.cost("claude-sonnet-5-5", input=1000, output=100))


def test_iterations_in_a_stream_are_read_where_they_come():
    steps = b'"iterations":[{"model":"claude-fable-5-1","input_tokens":0,"output_tokens":20000}]'
    got = run(STREAM.replace(b'"usage":{"output_tokens":500}', b'"usage":{"output_tokens":500,' + steps + b'}') + STOP)
    assert got.countable and got.usd() == pytest.approx(prices.cost("claude-fable-5-1", output=20000))


def test_a_reply_in_fast_mode_is_booked_at_the_fast_factor_and_a_standard_one_as_it_is():
    assert rules.FAST_FACTOR == 2
    plain = prices.cost("claude-sonnet-5-5", input=1000, output=100)
    assert priced({"input_tokens": 1000, "output_tokens": 100, "speed": "fast"}).usd() == pytest.approx(2 * plain)
    assert priced({"input_tokens": 1000, "output_tokens": 100, "speed": "standard"}).usd() == pytest.approx(plain)
    assert priced({"input_tokens": 1000, "output_tokens": 100, "speed": None}).usd() == pytest.approx(plain)


@pytest.mark.parametrize("usage", [
    {"iterations": {"input_tokens": 5}}, {"iterations": [5]}, {"iterations": [{"input_tokens": "5"}]},
    {"iterations": [{"model": 7, "input_tokens": 5}]}, {"iterations": [{"output_tokens": -1}]},
    {"iterations": [{"cache_creation": []}]}, {"iterations": [{"input_tokens": False}]},
    {"iterations": [{"cache_creation": {"ephemeral_1h_input_tokens": "9"}}]},
    {"iterations": [{"model": "claude-fable-5-1"}]}, {"iterations": [{"usage": {"output_tokens": 5}}]},
    {"iterations": [{}]}, {"speed": "turbo"}, {"speed": 2}, {"speed": ["fast"]}])
def test_an_iterations_or_speed_value_that_cannot_be_read_makes_the_reply_uncountable(usage):
    assert priced({"input_tokens": 1000, "output_tokens": 100} | usage).countable is False
