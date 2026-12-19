"""Claude Code as the worker: its command line, and reading what it prints in streaming JSON mode."""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path

LOGIN_ERRORS = {"authentication_failed", "billing_error"}
LIMIT_ERRORS = {"rate_limit"}
# A gateway middleware's refusal, by its reason code. A worker that asked for something it may not have (a tool,
# a path, a body field, more calls at once than Claude Code makes) gets the answer a worker gone wrong gets, and
# so does a code with no entry. The meter refuses a run whose spend it could not count or book until it is
# restarted, so a fresh worker would meet the same refusal: that run stops.
ASKED_TOO_MUCH = ("server_tool_refused", "mcp_server_refused", "body_too_large", "body_unreadable",
                  "body_not_inspectable", "path_refused", "body_field_refused", "calls_in_flight")
DENIALS = {"spend_cap_exceeded": "over_budget", "daily_cap_exceeded": "daily_limit", "heartbeat_stale": "worker_lost",
           "unknown_sandbox": "worker_lost", "model_unpriced": "misconfigured", "bad_config": "misconfigured",
           "reply_not_countable": "meter_fault", "meter_fault": "meter_fault",
           **dict.fromkeys(ASKED_TOO_MUCH, "worker_crashed")}
CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")   # what a reason code looks like; anything else is not recorded
# What a conversation's id looks like: Claude Code gives a UUID. Any other form is taken as no id, so nothing a
# worker printed in its place ever reaches a command line.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# What a worker's output may make the host keep. openshell.stream already bounds what the host holds (a line is
# cut at its LINE_MAX, 8 MiB); these are the engine's rules on top. A line longer than the first is not kept or
# read, only priced as output from its size; a trajectory that would grow past the second stops growing. Either
# way the worker is stopped as crashed: Claude Code prints nothing near either.
MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_TRAJECTORY_BYTES = 256 * 1024 * 1024


# Web fetch connects from inside the sandbox, which can reach only the model's host, so it could never work:
# it is off for every worker. Web search runs on the provider's side, inside the call to the model, and is
# the lane's choice (web_search, on by default). With it on, what a worker can read may go into its queries.
# A sealed sandbox has no use for Claude Code's tools that schedule, remind or message, and a reminder keeps a
# session open after its work is done, holding the run and every run behind it. They are off for every worker.
# Taking a tool away gives the worker nothing new.
IDLE = ("ScheduleWakeup", "CronCreate", "CronDelete", "CronList", "RemoteTrigger", "PushNotification",
        "SendMessage", "SendToProject", "SendToProjectContext")
NO_FETCH = ("--disallowedTools", "WebFetch", *IDLE)
NO_WEB = ("--disallowedTools", "WebSearch", "WebFetch", *IDLE)
# Claude Code's own settings for no attribution: `attribution` with empty strings, and the older
# `includeCoAuthoredBy`, which earlier versions read instead.
NO_ATTRIBUTION = json.dumps({"attribution": {"commit": "", "pr": ""}, "includeCoAuthoredBy": False},
                            separators=(",", ":"))


def command(prompt: str, *, program: Sequence[str] = ("claude",), model: str | None = None, max_turns: int = 60,
            resume: str | None = None, web_search: bool = True, attribution: bool = True) -> list[str]:
    """The command line for one run of the worker. The model's name is passed as written. With attribution off (a
    lane with a footprint), Claude Code is told to add no Co-Authored-By trailer or other line of its own to a
    commit or pull request."""
    argv = [*program, "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions", "--max-turns", str(max_turns)]
    if model:
        argv += ["--model", model]
    if resume:
        argv += ["--resume", resume]
    if not attribution:
        argv += ["--settings", NO_ATTRIBUTION]
    # Last: the flag takes a list, and nothing after it can be taken for part of that list.
    return [*argv, *(NO_FETCH if web_search else NO_WEB)]


def _refusal(result: dict | None) -> tuple[str, str] | None:
    """A gateway middleware's refusal, as (error, reason code), read from the JSON object the gateway sent and
    Claude Code quotes in its closing line. None when there is no such object: the wording around it is not read.
    A refusal because the middleware failed carries its code as failure_code."""
    text = result.get("result") if result else None
    if not isinstance(text, str) or "{" not in text:
        return None
    try:
        said, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
    except (ValueError, RecursionError):
        return None
    if isinstance(said, dict) and said.get("error") in ("middleware_denied", "middleware_failed"):
        code = said.get("reason_code" if said["error"] == "middleware_denied" else "failure_code")
        return said["error"], code if isinstance(code, str) else ""
    return None


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class Reader:
    """Takes the worker's output a line at a time: keeps every line, and picks out what the engine needs."""

    def __init__(self, trajectory: Path, on_call: Callable[[dict], None],
                 on_printed: Callable[[str | None, int], None] | None = None,
                 on_search: Callable[[], None] | None = None, *, gateway: bool = False) -> None:
        trajectory.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(trajectory, "ab")
        self._on_call = on_call
        self._on_printed = on_printed
        self._on_search = on_search
        self._gateway = gateway   # a middleware at the gateway may refuse this worker's calls: a lane with cap: meter
        self._seen: set[str] = set()
        self._errors: set[str] = set()
        self.session_id: str | None = None
        self.calls = 0          # model calls, counted by message id
        self.answered = 0       # of those, the ones the model answered: not an error Claude Code wrote itself
        self.tool_calls = 0
        self.unreadable = 0     # lines that were not a JSON object
        self.result: dict | None = None   # the closing line; None when the worker ended without one
        self.denied = False       # the gateway's middleware refused a call
        self.reason: str | None = None    # the code it gave, when it did; only a code's form is ever kept
        self.overflow: str | None = None  # what went past a cap on the output, once one has
        self._written = 0

    def _keep(self, data: bytes) -> None:
        if self._written + len(data) > MAX_TRAJECTORY_BYTES:
            self.overflow = self.overflow or f"more than {MAX_TRAJECTORY_BYTES} bytes of output"
            return
        self._written += len(data)
        self._file.write(data)
        self._file.flush()

    def feed(self, line: bytes) -> None:
        if len(line) > MAX_LINE_BYTES:
            self._keep(json.dumps({"type": "airlock_line_cut", "bytes": len(line)}).encode() + b"\n")
            self.overflow = self.overflow or f"a line of {len(line)} bytes, over the {MAX_LINE_BYTES}-byte cap"
            self.unreadable += 1
            if self._on_printed is not None:
                self._on_printed(None, len(line))   # priced as output at the dearest row: it runs high
            return
        self._keep(line if line.endswith(b"\n") else line + b"\n")
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            obj = None
        if not isinstance(obj, dict):
            self.unreadable += 1
            return
        if isinstance(obj.get("session_id"), str) and SESSION_ID.fullmatch(obj["session_id"]):
            self.session_id = obj["session_id"]
        if obj.get("type") == "assistant":
            self._assistant(obj, len(line))
        elif obj.get("type") == "result":
            self.result = obj

    def _assistant(self, obj: dict, size: int) -> None:
        if isinstance(obj.get("error"), str):
            self._errors.add(obj["error"])
        message = obj.get("message")
        if not isinstance(message, dict):
            if self._on_printed is not None:
                self._on_printed(None, size)
            return
        model = message.get("model") if isinstance(message.get("model"), str) else None
        if self._on_printed is not None:
            self._on_printed(model, size)
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                self.tool_calls += 1
                if block.get("name") == "WebSearch" and self._on_search is not None:
                    self._on_search()
        ident = message.get("id")
        # One model call is printed as several lines, one for each block of its reply, with the same id.
        if not isinstance(ident, str) or ident in self._seen:
            return
        self._seen.add(ident)
        self.calls += 1
        # A call that failed for good (no connection, after Claude Code's own retries) is printed as a message
        # Claude Code makes up, marked by an `error` field or a model named in angle brackets ("<synthetic>").
        if model and not model.startswith("<") and not isinstance(obj.get("error"), str):
            self.answered += 1
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        server = usage.get("server_tool_use") if isinstance(usage.get("server_tool_use"), dict) else {}
        self._on_call({
            "session": self.session_id, "message": ident, "model": model,
            "input": _number(usage.get("input_tokens")), "cache_read": _number(usage.get("cache_read_input_tokens")),
            "cache_write": _number(usage.get("cache_creation_input_tokens")),
            "cache_write_1h": _number(creation.get("ephemeral_1h_input_tokens")),
            "searches": _number(server.get("web_search_requests")),
        })

    def fault(self) -> str | None:
        """A fault the worker's own output reports, from its fields and never from its wording."""
        status = self.result.get("api_error_status") if self.result else None
        if self._gateway and status == 403 and (refused := _refusal(self.result)) is not None:
            # The gateway answers 403 for its middleware too. Its body says which, in members with fixed values.
            error, code = refused
            self.denied = True
            self.reason = code if CODE.fullmatch(code) else "an unreadable reason" if code else "no reason"
            return "meter_unreachable" if error == "middleware_failed" else DENIALS.get(code, "worker_crashed")
        if self._errors & LOGIN_ERRORS or status in (401, 403):
            return "login_rejected"
        if self._errors & LIMIT_ERRORS or status == 429:
            return "usage_limit"
        return None

    def unanswered(self) -> bool:
        """Whether the worker ran without one model call answered: most likely the model's host could not be
        reached from the sandbox. Asked only of a worker that ended with its closing line."""
        return self.answered == 0

    def close(self) -> None:
        self._file.close()
