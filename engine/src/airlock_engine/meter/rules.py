"""How the meter decides. Every refusal has a reason code, which is all a sandbox is ever told."""
from __future__ import annotations

import json

from .. import prices
from .store import Store

STALE_AFTER_S = 120                      # a sandbox whose engine has not been heard from for this long is refused
ALLOWED_TOOL_TYPES = (None, "custom")    # a tool the caller runs itself; anything else runs on the API's side
SEARCH_TYPE = "web_search_"              # web search, the one server-side tool, for a lane that has it on
MAX_BODY = 32 * 1024 * 1024              # the most of a request body that is held to be checked


def config_problem(config: object) -> str | None:
    """What is wrong with the `config` a worker policy carries for the meter, or None."""
    if not isinstance(config, dict):
        return "config must be a mapping"
    key, cap = config.get("run_key"), config.get("hard_usd")
    if not isinstance(key, str) or not key or len(key) > 200:
        return "run_key must be text"
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
        return "hard_usd must be a number above 0"
    if "web_search" in config and not isinstance(config["web_search"], bool):
        return "web_search must be true or false"
    return None


def searching(config: object) -> bool:
    """Whether a policy's config says the lane's workers may search the web. Absent is off."""
    return isinstance(config, dict) and config.get("web_search") is True


def decide(store: Store, config: object, sandbox: str) -> str | None:
    """Why a request from this sandbox is refused, or None to let it through. The meter's own files failing is
    a refusal like any other: nothing passes uncounted."""
    try:
        if config_problem(config) is not None:
            return "bad_config"
        known = store.beat_of(sandbox)
        # The engine names a sandbox, and its run, before it creates it. One nobody named is nobody's.
        if known is None or known[0] != config["run_key"]:
            return "unknown_sandbox"
        if known[1] > STALE_AFTER_S:
            return "heartbeat_stale"
        daily = store.daily_usd()
        if daily is not None and store.day_total() >= daily:
            return "daily_cap_exceeded"
        if store.run_total(config["run_key"]) >= float(config["hard_usd"]):
            return "spend_cap_exceeded"
    except Exception:
        return "meter_fault"
    return None


def _allowed(tool: object, search: bool) -> bool:
    if not isinstance(tool, dict):
        return False
    kind = tool.get("type")
    return kind in ALLOWED_TOOL_TYPES or (search and isinstance(kind, str) and kind.startswith(SEARCH_TYPE))


def body_refusal(body: bytes, *, search: bool = False) -> str | None:
    """Why a /v1/messages request body is refused, or None. A worker's own Claude Code sends plain tools and a
    model the price table knows, and, on a lane with search on, web search; any other server-side tool, or a
    remote MCP server, is a way out of the sandbox."""
    if len(body) > MAX_BODY:
        return "body_too_large"
    try:
        asked = json.loads(body)
    except (ValueError, RecursionError):
        return "body_unreadable"
    if not isinstance(asked, dict):
        return "body_unreadable"
    tools, servers = asked.get("tools", []), asked.get("mcp_servers", [])
    if not isinstance(tools, list) or not isinstance(servers, list):
        return "body_unreadable"
    if servers:
        return "mcp_server_refused"
    if not all(_allowed(tool, search) for tool in tools):
        return "server_tool_refused"
    if prices.find(asked.get("model")) is None:
        return "model_unpriced"
    return None


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


class Usage:
    """Reads the token counts and web searches out of one reply as it passes, held in memory only. A streamed
    reply reports them in its message_start and message_delta events; a later count replaces an earlier one.
    A reply that cannot be read as what it says it is (one JSON object, or events whose data are JSON objects)
    is not countable, nor is one whose search count cannot be read."""

    def __init__(self, event_stream: bool) -> None:
        self._stream = event_stream
        self._buffer = b""
        self.model: object = None
        self._tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0}
        self.searches = 0
        self.countable = True   # False once the reply, or a search count in it, cannot be read: it is then not delivered
        self._cut = False

    def _take(self, usage: object) -> None:
        if not isinstance(usage, dict):
            return
        for name, key in (("input", "input_tokens"), ("output", "output_tokens"),
                          ("cache_read", "cache_read_input_tokens"), ("cache_write", "cache_creation_input_tokens")):
            if key in usage:
                self._tokens[name] = _count(usage[key])
        if isinstance(usage.get("cache_creation"), dict):
            self._tokens["cache_write_1h"] = _count(usage["cache_creation"].get("ephemeral_1h_input_tokens"))
        if "server_tool_use" in usage:
            used = usage["server_tool_use"]
            count = used.get("web_search_requests", 0) if isinstance(used, dict) else None
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                self.searches = count
            else:
                self.countable = False

    def _event(self, obj: object) -> None:
        if not isinstance(obj, dict):
            return
        message = obj.get("message") if obj.get("type") == "message_start" else obj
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

    def end(self) -> None:
        if self._stream:
            if self._buffer.startswith(b"data:"):
                self._parsed(self._buffer[5:])    # a last event with no line end
        elif self._cut:
            self.countable = False
        else:
            self._parsed(self._buffer)
        self._buffer = b""

    def usd(self) -> float:
        if not any(self._tokens.values()) and not self.searches:
            return 0.0
        return prices.cost(self.model, **self._tokens, searches=self.searches)
