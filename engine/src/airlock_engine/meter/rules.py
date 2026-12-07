"""How the meter decides. Every refusal has a reason code, which is all a sandbox is ever told."""
from __future__ import annotations

import json
import math
import re

from .. import prices
from .store import Store

STALE_AFTER_S = 120                      # a sandbox whose engine has not been heard from for this long is refused
FUTURE_S = 5                             # a beat this far ahead is a small step back of the clock, and fresh
ALLOWED_TOOL_TYPES = (None, "custom")    # a tool the caller runs itself; anything else runs on the API's side
SEARCH_TYPE = "web_search_"              # web search, the one server-side tool, for a lane that has it on
MAX_BODY = 32 * 1024 * 1024              # the most of a request body that is held to be checked
TOKENS_PER_S = 400                       # a ceiling on how fast a model writes, thinking included, for a cut stream
MESSAGES = "/v1/messages"
# Every method and path a worker's Claude Code may use at the model API's host, exactly as the provider profiles
# (images/providers/*.json) list them. The first is the call to the model; a final `*` is one path segment.
ROUTES = (("POST", MESSAGES), ("HEAD", "/api/hello"), ("GET", "/api/hello"), ("GET", "/api/claude_code/settings"),
          ("GET", "/api/claude_code/policy_limits"), ("GET", "/api/claude_cli/bootstrap"),
          ("POST", "/api/event_logging/v2/batch"), ("POST", "/api/eval/*"), ("GET", "/mcp-registry/v0/servers"))
MESSAGES_QUERIES = ("", "beta=true")     # Claude Code's SDK asks for the model with `?beta=true`
# The top-level keys of a request body: those Claude Code 2.1.314 was seen to send, the standard sampling ones,
# and `mcp_servers`, only to be refused below. Any other (`speed`, `fallbacks`, `service_tier`, `inference_geo`)
# may change what a call costs without the reply's top-level counts showing it.
BODY_KEYS = frozenset({"context_management", "diagnostics", "max_tokens", "messages", "metadata", "model",
                       "output_config", "stream", "system", "thinking", "thread", "tools",
                       "temperature", "top_p", "top_k", "stop_sequences", "tool_choice", "mcp_servers"})
FAST_FACTOR = 2.0       # a reply whose usage says fast mode is booked at this many times the table: a ceiling
SPEEDS = {"standard": 1.0, "fast": FAST_FACTOR}
COUNTS = (("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_input_tokens"),
          ("cache_write", "cache_creation_input_tokens"))


def _finite(number: float) -> bool:
    try:
        return math.isfinite(number)
    except OverflowError:   # an integer too big for a float
        return False


def config_problem(config: object) -> str | None:
    """What is wrong with the `config` a worker policy carries for the meter, or None."""
    if not isinstance(config, dict):
        return "config must be a mapping"
    key, cap = config.get("run_key"), config.get("hard_usd")
    if not isinstance(key, str) or not key or len(key) > 200:
        return "run_key must be text"
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not _finite(cap) or cap <= 0:
        return "hard_usd must be a finite number above 0"
    if "web_search" in config and not isinstance(config["web_search"], bool):
        return "web_search must be true or false"
    return None


def searching(config: object) -> bool:
    """Whether a policy's config says the lane's workers may search the web. Absent is off."""
    return isinstance(config, dict) and config.get("web_search") is True


def decide(store: Store, config: object, sandbox: str) -> str | None:
    """Why a request from this sandbox is refused, or None to let it through. The meter's own files failing is
    a refusal like any other: nothing passes uncounted. A cap is checked when a request arrives and booked when
    its reply ends, so a run can pass `hard_usd`, and a day `daily_usd`, by at most the cost of the calls already
    in flight when it is reached."""
    try:
        if config_problem(config) is not None:
            return "bad_config"
        known = store.beat_of(sandbox)
        # The engine names a sandbox, and its run, before it creates it. One nobody named is nobody's.
        if known is None or known[0] != config["run_key"]:
            return "unknown_sandbox"
        if not -FUTURE_S <= known[1] <= STALE_AFTER_S:   # one from further in the future is no fresher than an old one
            return "heartbeat_stale"
        daily = store.daily_usd()
        if daily is not None and store.day_total() >= daily:
            return "daily_cap_exceeded"
        if store.run_total(config["run_key"]) >= float(config["hard_usd"]):
            return "spend_cap_exceeded"
    except Exception:
        return "meter_fault"
    return None


def _segment(text: str) -> bool:
    """One path segment, spelt plainly: not empty, no slash, no escape, not a step up or a step nowhere."""
    return text not in ("", ".", "..") and "/" not in text and "%" not in text


def route(method: str, path: str, query: str) -> str | None:
    """"model" for a call to the model, "other" for another of the ROUTES, or None: refused, `path_refused`. The
    meter is the wall here too, so it does not rest on how the gateway's own rules match a path: the method and
    path must be one of the ROUTES exactly, as spelt, with no trailing slash, case change, escape or extra segment.
    A call to the model may carry no query but Claude Code's own; another route's query is passed on unread."""
    for allowed, pattern in ROUTES:
        if method != allowed:
            continue
        if pattern == MESSAGES and path == MESSAGES:
            return "model" if query in MESSAGES_QUERIES else None
        if pattern.endswith("/*") and path.startswith(pattern[:-1]) and _segment(path[len(pattern) - 1:]):
            return "other"
        if path == pattern:
            return "other"
    return None


def _no_repeats(pairs: list[tuple[str, object]]) -> dict:
    """A body with a key twice in one object means whichever the API keeps; the meter will not guess."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("repeated key")
    return found


def _no_constant(token: str) -> None:
    raise ValueError(f"{token} is not a number")


def _allowed(tool: object, search: bool) -> bool:
    if not isinstance(tool, dict):
        return False
    kind = tool.get("type")
    return kind in ALLOWED_TOOL_TYPES or (search and isinstance(kind, str) and kind.startswith(SEARCH_TYPE))


def read_body(body: bytes, *, search: bool = False) -> tuple[str | None, dict]:
    """Why a /v1/messages request body is refused, or None; and the body, read, when it could be. A worker's own
    Claude Code sends plain tools and a model the price table knows, and, on a lane with search on, web search;
    any other server-side tool, or a remote MCP server, is a way out of the sandbox."""
    if len(body) > MAX_BODY:
        return "body_too_large", {}
    try:
        asked = json.loads(body, object_pairs_hook=_no_repeats, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return "body_unreadable", {}
    if not isinstance(asked, dict):
        return "body_unreadable", {}
    if not BODY_KEYS.issuperset(asked):
        return "body_field_refused", asked
    tools, servers = asked.get("tools", []), asked.get("mcp_servers", [])
    if not isinstance(tools, list) or not isinstance(servers, list):
        return "body_unreadable", asked
    if servers:
        return "mcp_server_refused", asked
    if not all(_allowed(tool, search) for tool in tools):
        return "server_tool_refused", asked
    if prices.find(asked.get("model")) is None:
        return "model_unpriced", asked
    return None, asked


def refused_keys(asked: dict, most: int = 5) -> tuple[list[str], int]:
    """The top-level keys a body was refused for, by name: at most `most` of those spelt as a key plainly is, and
    how many others, which are not shown, since a sandbox chose them and how many. Never their values."""
    extra = set(asked) - BODY_KEYS
    plain = sorted(key for key in extra if re.fullmatch(r"[a-z_]{1,40}", key))[:most]
    return plain, len(extra) - len(plain)


def body_refusal(body: bytes, *, search: bool = False) -> str | None:
    return read_body(body, search=search)[0]


def priced_name(model: object) -> str | None:
    """The name of the price row a model id is priced by, or None when it has none: a name from the table, never
    the caller's spelling."""
    row = prices.find(model)
    return next((name for name, each in prices.TABLE.items() if each is row and str(model).startswith(name)), None)


def max_tokens(asked: dict) -> int | None:
    """The most output a request asked for, or None when it named no whole number from 0 up."""
    most = asked.get("max_tokens")
    return most if isinstance(most, int) and not isinstance(most, bool) and most >= 0 else None


def cut_output(most: int | None, seconds: float) -> int:
    """The output a stream that ended without its message_stop is taken to have had at least: what the model
    could have written in the time it ran, at TOKENS_PER_S, and no more than the request's max_tokens. Thinking is
    billed and need show no bytes, so neither the stream's own counts nor its text can be relied on here."""
    written = math.ceil(max(seconds, 0.0) * TOKENS_PER_S)
    return written if most is None else min(most, written)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _step(entry: object, model: object) -> float:
    """What one of a reply's `iterations` cost, at its own model, or the reply's when it names none. ValueError
    when it cannot be read."""
    if not isinstance(entry, dict) or not isinstance(entry.get("model", ""), str):
        raise ValueError("an iteration that cannot be read")
    counts = {name: entry.get(key) for name, key in COUNTS}
    made = entry.get("cache_creation")
    if all(each is None for each in counts.values()) and made is None:
        raise ValueError("an iteration with no counts")        # never read as costing nothing
    if isinstance(made, dict):
        counts["cache_write_1h"] = made.get("ephemeral_1h_input_tokens")
    elif made is not None:
        raise ValueError("cache_creation that cannot be read")
    counts = {name: 0 if value is None else value for name, value in counts.items()}     # absent: none
    if not all(_whole(each) for each in counts.values()):
        raise ValueError("a count that cannot be read")
    return prices.cost(entry.get("model", model), **counts)


def _delta_text(event: dict) -> int:
    """How many bytes of text, thinking or partial JSON a content_block_delta event carries."""
    delta = event.get("delta")
    if event.get("type") != "content_block_delta" or not isinstance(delta, dict):
        return 0
    return sum(len(delta[key].encode()) for key in ("text", "thinking", "partial_json") if isinstance(delta.get(key), str))


class Usage:
    """Reads the token counts and web searches out of one reply as it passes, held in memory only. A streamed
    reply reports them in its message_start and message_delta events; counts only rise, so a later one never
    lowers an earlier one. A reply that cannot be read as what it says it is (one JSON object, or events whose
    data are JSON objects, at least one of them), or has a count that is there and unreadable, is not countable.
    A stream that started and never stopped was cut off: it stays countable, `cut` says so, and its output is
    taken as at least one token for every BYTES_PER_TOKEN bytes of the text it carried, and at least `floor`, which
    the service sets from how long a stream ran when it ended without its message_stop."""

    def __init__(self, event_stream: bool) -> None:
        self._stream = event_stream
        self._buffer = b""
        self.model: object = None
        self._tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0}
        self.searches = 0
        self.countable = True   # False once the reply, or a count in it, cannot be read: it is then not delivered
        self.cut = False        # a stream that began and ended without its message_stop
        self._cut = False       # a whole reply that went over MAX_BODY
        self._events = 0
        self._started = self._stopped = False
        self.reported = False   # a usage object was seen: this reply says it was billed
        self._steps_usd = 0.0   # the most its `iterations`, each at its own model, were seen to come to
        self._factor = 1.0      # FAST_FACTOR once a usage says fast mode
        self._text = 0
        self.floor = 0          # output tokens it is booked at the least, whatever it reported
        self.input_floor = 0    # and input tokens, for a stream cut before its message_start could be read

    def _more(self, name: str, value: object) -> None:
        """A count that is absent (null) is skipped; one that is not a whole number from 0 up spoils the reply."""
        if value is None:
            return
        if _whole(value):
            self._tokens[name] = max(self._tokens[name], value)
        else:
            self.countable = False

    def _take(self, usage: object) -> None:
        if not isinstance(usage, dict):
            return
        self.reported = True
        for name, key in COUNTS:
            self._more(name, usage.get(key))
        steps, speed = usage.get("iterations"), usage.get("speed")
        if steps is not None:
            try:
                if not isinstance(steps, list):
                    raise ValueError("iterations that are not a list")
                self._steps_usd = max(self._steps_usd, sum(_step(each, self.model) for each in steps))
            except ValueError:
                self.countable = False
            except OverflowError:   # a count too big for a float is a cost too big to pay
                self._steps_usd = float("inf")
        if speed is not None:
            if isinstance(speed, str) and speed in SPEEDS:
                self._factor = max(self._factor, SPEEDS[speed])
            else:
                self.countable = False
        made = usage.get("cache_creation")
        if isinstance(made, dict):
            self._more("cache_write_1h", made.get("ephemeral_1h_input_tokens"))
        elif made is not None:
            self.countable = False
        used = usage.get("server_tool_use")
        if used is None:
            return
        count = used.get("web_search_requests", 0) if isinstance(used, dict) else "unreadable"
        if count is None:
            return
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            self.searches = max(self.searches, count)
        else:
            self.countable = False

    def _event(self, obj: dict) -> None:
        self._events += 1
        kind = obj.get("type")
        if kind == "message_start" and self._started:
            self.countable = False   # two messages in one reply: only the larger would be priced
        self._started = self._started or kind == "message_start"
        self._stopped = self._stopped or kind == "message_stop"
        self._text += _delta_text(obj)
        message = obj.get("message") if kind == "message_start" else obj
        if isinstance(message, dict):
            self.model = message.get("model", self.model)
            self._take(message.get("usage"))

    def _parsed(self, text: bytes) -> None:
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            obj = None
        if isinstance(obj, dict):
            self._event(obj)
        else:
            self.countable = False

    def feed(self, data: bytes) -> None:
        self._buffer += data
        if not self._stream:
            if len(self._buffer) > MAX_BODY:
                self._buffer, self._cut = self._buffer[:MAX_BODY], True
            return
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            if line.startswith(b"data:"):
                self._parsed(line[5:])
        if len(self._buffer) > MAX_BODY:   # a line that never ends is not held without limit
            self._buffer, self.countable = b"", False

    @property
    def started(self) -> bool:
        return self._started

    @property
    def unfinished(self) -> bool:
        """A stream that ended without its message_stop, whether it had started or not."""
        return self._stream and not self._stopped

    def end(self) -> None:
        if self._stream:
            if self._buffer.startswith(b"data:"):
                self._parsed(self._buffer[5:])    # a last event with no line end
            if not self._events:
                self.countable = False            # nothing in it could be read as an event
            self.cut = self._started and not self._stopped
        elif self._cut:
            self.countable = False
        else:
            self._parsed(self._buffer)
        self._buffer = b""

    def usd(self) -> float:
        tokens = dict(self._tokens)
        if self.cut:
            tokens["output"] = max(tokens["output"], -(-self._text // prices.BYTES_PER_TOKEN))
        tokens["output"] = max(tokens["output"], self.floor)
        # Input not read is priced the dearest way input is billed, as written to the one-hour cache.
        tokens["cache_write"] = max(tokens["cache_write"], self.input_floor)
        tokens["cache_write_1h"] = max(tokens["cache_write_1h"], self.input_floor)
        try:
            top = prices.cost(self.model, **tokens, searches=self.searches) if any(tokens.values()) or self.searches else 0.0
        except OverflowError:   # a count too big for a float is a cost too big to pay
            return float("inf")
        # Billed in iterations (a fallback, a compaction): each at its own model, and never below the top level.
        steps = self._steps_usd + self.searches * prices.SEARCH_USD if self._steps_usd else 0.0
        return max(top, steps) * self._factor
