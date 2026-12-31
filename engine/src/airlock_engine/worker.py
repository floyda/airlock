"""Claude Code as the worker: its command line, and reading what it prints in streaming JSON mode."""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path

from . import prices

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
DECLINED = "refusal"   # the stop reason of a reply in which the model declined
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
NO_ATTRIBUTION = {"attribution": {"commit": "", "pr": ""}, "includeCoAuthoredBy": False}
# How long what a session writes to the prompt cache lives. Claude Code asks for an hour on its own on a subscription,
# at 1.6 times the price of five minutes; no reader, checker or explainer pauses for more than a few minutes between
# calls, so the hour buys nothing. A lane may keep the hour with `cache: 1h`. Claude Code 2.1.242 or newer reads it.
CACHE_LIVES = ("5m", "1h")
# The only tools a reader, a checker or an explainer is offered: their job is fixed and narrow, and a tool a new
# Claude Code adds stays out of their sessions until airlock names it. A ticket worker keeps the full set, less
# the tools above, because a ticket may need a tool no one foresaw.
READER_TOOLS = ("Bash", "Read", "Write", "Edit", "Glob", "Grep")


def settings(*, cache: str = "5m", attribution: bool = True) -> str:
    """What goes to Claude Code's --settings: the cache's life, and with attribution off no line of its own."""
    if cache not in CACHE_LIVES:
        raise ValueError(f"cache is 5m or 1h, not {cache!r}")
    said: dict = {"promptCacheTtl": cache}
    if not attribution:
        said.update(NO_ATTRIBUTION)
    return json.dumps(said, separators=(",", ":"))


def command(prompt: str, *, program: Sequence[str] = ("claude",), model: str | None = None, max_turns: int = 60,
            resume: str | None = None, web_search: bool = True, attribution: bool = True, cache: str = "5m",
            tools: Sequence[str] | None = None) -> list[str]:
    """The command line for one run of the worker. The model's name is passed as written. With attribution off (a
    lane with a footprint), Claude Code is told to add no Co-Authored-By trailer or other line of its own to a
    commit or pull request. `cache` is the prompt cache's life, 5m or 1h. `tools`, when given, is the only set of
    Claude Code's tools the session is offered (a reader's); none: its full set, less those turned off below."""
    argv = [*program, "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions", "--max-turns", str(max_turns)]
    if model:
        argv += ["--model", model]
    if resume:
        argv += ["--resume", resume]
    argv += ["--settings", settings(cache=cache, attribution=attribution)]
    if tools is not None:
        # One argument, the names joined by commas, so the list cannot run on into the arguments after it.
        argv += ["--tools", ",".join(tools)]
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


def _stop(line: dict) -> bool:
    """Whether a line of the stream is Claude Code saying that the model's safeguards stopped a reply: its switch to a
    fallback model, or the message it writes itself for a second try, which names the reply that was stopped."""
    if line.get("type") == "system":
        return line.get("subtype") in ("model_refusal_fallback", "model_refusal_no_fallback")
    return line.get("type") == "user" and isinstance(line.get("refused_message_id"), str)


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


# The tools that set a reminder for later: a session that calls one may stay open after its work is done (#55).
REMINDERS = ("ScheduleWakeup", "CronCreate")
TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}")   # what a tool's name looks like; any other is "other"
MAX_TOOL_NAMES = 64   # the most tool names a session's counts keep; the rest are counted under "other"


class Reader:
    """Takes the worker's output a line at a time: keeps every line, and picks out what the engine needs."""

    def __init__(self, trajectory: Path, on_call: Callable[[dict], None],
                 on_printed: Callable[[str | None, int], None] | None = None,
                 on_search: Callable[[], None] | None = None, *, gateway: bool = False,
                 stage: str | None = None, on_shown: Callable[[str], None] | None = None) -> None:
        trajectory.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(trajectory, "ab")
        self._on_call = on_call
        self._on_printed = on_printed
        self._on_search = on_search
        self._on_shown = on_shown   # told the text of each tool call's result: what the worker was shown
        self.stage = stage      # the stage whose worker this is, for the session_finished event
        self._gateway = gateway   # a middleware at the gateway may refuse this worker's calls: a lane with cap: meter
        self._seen: set[str] = set()
        self._errors: set[str] = set()
        self.session_id: str | None = None
        self._declined = False  # the conversation's latest reply was the model declining; a helper's is not counted
        self._stopped = False   # the model's safeguards stopped a reply, and the conversation has used no tool since
        self.calls = 0          # model calls, counted by message id
        self.answered = 0       # of those, the ones the model answered: not an error Claude Code wrote itself
        self.made_up_last = False   # the last call was one Claude Code made up itself: it could not reach the model
        self.tool_calls = 0
        self.tools: dict[str, int] = {}         # tool calls, by the tool's name
        self.tool_errors: dict[str, int] = {}   # tool calls whose result came back marked as an error, by name
        self.unknown_tools = 0  # calls to a tool the session was not offered, such as `bash` in lower case
        self.reminder = False   # the session called a tool that sets a reminder
        self.output = 0         # output tokens, as each call's first line gives them: an early count
        self._offered: set[str] | None = None   # the tools the session's opening line lists, if it lists them
        self._called: dict[str, str] = {}       # a tool call's id -> the tool's name, until its result comes
        self.unreadable = 0     # lines that were not a JSON object
        self.result: dict | None = None   # the closing line; None when the worker ended without one
        self.denied = False       # the gateway's middleware refused a call
        self.reason: str | None = None    # the code it gave, when it did; only a code's form is ever kept
        self.overflow: str | None = None  # what went past a cap on the output, once one has
        self.call: tuple[str | None, str] | None = None   # the conversation (a helper's, or None) and call of the latest line
        self._written = 0

    def _keep(self, data: bytes) -> None:
        if self._written + len(data) > MAX_TRAJECTORY_BYTES:
            self.overflow = self.overflow or f"more than {MAX_TRAJECTORY_BYTES} bytes of output"
            return
        self._written += len(data)
        self._file.write(data)
        self._file.flush()

    def feed(self, line: bytes) -> None:
        self.call = None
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
        if not isinstance(obj.get("parent_tool_use_id"), str) and _stop(obj):
            self._stopped = True
        if isinstance(obj.get("session_id"), str) and SESSION_ID.fullmatch(obj["session_id"]):
            self.session_id = obj["session_id"]
        if obj.get("type") == "assistant":
            self._assistant(obj, len(line))
        elif obj.get("type") == "user":
            self._results(obj)
        elif obj.get("type") == "system" and obj.get("subtype") == "init" and isinstance(obj.get("tools"), list):
            self._offered = {each for each in obj["tools"] if isinstance(each, str)}
        elif obj.get("type") == "result":
            self.result = obj

    def _name(self, name: object) -> str:
        """A tool's name as it is counted: its own when it looks like one and there is room, else "other"."""
        if isinstance(name, str) and TOOL_NAME.fullmatch(name) and (name in self.tools
                                                                    or len(self.tools) < MAX_TOOL_NAMES):
            return name
        return "other"

    def _tool_call(self, block: dict) -> None:
        name = self._name(block.get("name"))
        self.tools[name] = self.tools.get(name, 0) + 1
        if isinstance(block.get("id"), str) and len(self._called) < 100_000:
            self._called[block["id"]] = name
        if self._offered is not None and block.get("name") not in self._offered:
            self.unknown_tools += 1
        if block.get("name") in REMINDERS:
            self.reminder = True

    def _results(self, obj: dict) -> None:
        """A tool call's result, read for whether it came back marked as an error and, for a caller that asked, for
        the text the worker was shown."""
        message = obj.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if not (isinstance(block, dict) and block.get("type") == "tool_result"):
                continue
            if self._on_shown is not None:
                shown = block.get("content")
                for each in shown if isinstance(shown, list) else [{"text": shown}]:
                    if isinstance(each, dict) and isinstance(each.get("text"), str):
                        self._on_shown(each["text"])
            name = self._called.pop(block.get("tool_use_id"), None) if isinstance(block.get("tool_use_id"), str) else None
            if block.get("is_error") is True:
                name = name or "other"
                self.tool_errors[name] = self.tool_errors.get(name, 0) + 1

    def finished(self) -> dict:
        """What the session_finished event keeps: the closing line's turns, API time, cost and output tokens, and the
        counts made as the lines went by. Numbers and tool names only; nothing the worker wrote."""
        result = self.result or {}
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        cost = result.get("total_cost_usd")
        return {"session": self.session_id, "result": self.result is not None,
                "num_turns": _number(result.get("num_turns")) if "num_turns" in result else None,
                "api_ms": _number(result.get("duration_api_ms")) if "duration_api_ms" in result else None,
                "cost_usd": float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
                "output": _number(usage.get("output_tokens")) if "output_tokens" in usage else self.output,
                "calls": self.calls, "tool_calls": self.tool_calls, "tools": dict(sorted(self.tools.items())),
                "tool_errors": dict(sorted(self.tool_errors.items())), "unknown_tools": self.unknown_tools,
                "reminder": self.reminder}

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
            self._on_printed(model, prices.printed_bytes(size, message.get("content")))
        if not isinstance(obj.get("parent_tool_use_id"), str):
            self._declined = message.get("stop_reason") == DECLINED
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                self.tool_calls += 1
                self._tool_call(block)
                if not isinstance(obj.get("parent_tool_use_id"), str):
                    self._stopped = False   # it went on with the work
                if block.get("name") == "WebSearch" and self._on_search is not None:
                    self._on_search()
        ident = message.get("id")
        if isinstance(ident, str):
            parent = obj.get("parent_tool_use_id")   # the tool call that started the helper whose line this is
            self.call = (parent if isinstance(parent, str) else None, ident)
        # A call that failed for good (no connection, after Claude Code's own retries) is printed as a message
        # Claude Code makes up, marked by an `error` field or a model named in angle brackets ("<synthetic>").
        made_up = not model or model.startswith("<") or isinstance(obj.get("error"), str)
        # One model call is printed as several lines, one for each block of its reply, with the same id.
        if not isinstance(ident, str) or ident in self._seen:
            if not isinstance(ident, str):
                self.made_up_last = made_up
            return
        self._seen.add(ident)
        self.calls += 1
        self.made_up_last = made_up
        if not made_up:
            self.answered += 1
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        server = usage.get("server_tool_use") if isinstance(usage.get("server_tool_use"), dict) else {}
        self.output += _number(usage.get("output_tokens"))
        self._on_call({
            "session": self.session_id, "message": ident, "model": model,
            "input": _number(usage.get("input_tokens")), "cache_read": _number(usage.get("cache_read_input_tokens")),
            "cache_write": _number(usage.get("cache_creation_input_tokens")),
            "cache_write_1h": _number(creation.get("ephemeral_1h_input_tokens")),
            "searches": _number(server.get("web_search_requests")),
            # As the call's first line gives it: the stream's count is an early one, and the closing line's total,
            # kept in session_finished, is the one to go by.
            "output": _number(usage.get("output_tokens")),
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

    def refused(self) -> bool:
        """Whether the model declined the work: the session's last reply was a refusal, after Claude Code's own second
        try and the model it falls back to. Read from the stop reason alone, the closing line's when it gives one, and
        never from wording. A refusal the session then got past is not one. Such a session looks like a dropped one
        (Claude Code writes the last message itself, with no HTTP status), so this is asked before `unanswered`."""
        said = self.result.get("stop_reason") if self.result else None
        return said == DECLINED if isinstance(said, str) else self._declined

    def turned_down(self) -> bool:
        """Whether the model declined the work, asked only of a session with nothing to show for it. Besides `refused`,
        that is one whose reply the model's safeguards stopped, and which used no tool after the last such stop: the
        second try, or the fallback model, only wrote words back, and Claude Code then closes the session like any other.
        Its words are not read. A session with something to show may have had no more than its last remark stopped."""
        return self.refused() or self._stopped

    def dropped(self) -> bool:
        """Whether the worker lost its connection: its last model call was one Claude Code made up itself, after its
        own retries, and it ended with no closing line, or with an error closing line that has no HTTP status or a
        5xx one. Read from fields only, never from wording. A login, a limit or a gateway's refusal has a status of
        its own and is never a drop."""
        if not self.made_up_last or self.refused():
            return False
        if self.result is None:
            return True
        status = self.result.get("api_error_status")
        if self.result.get("is_error") is not True:
            return False
        return status is None or (isinstance(status, int) and not isinstance(status, bool) and 500 <= status <= 599)

    def unanswered(self) -> bool:
        """Whether the worker ran without one model call answered: most likely the model's host could not be
        reached from the sandbox. Asked only of a worker that ended with its closing line."""
        return self.answered == 0

    def close(self) -> None:
        self._file.close()
