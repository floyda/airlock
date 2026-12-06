"""Claude Code as the worker: its command line, and reading what it prints in streaming JSON mode."""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

LOGIN_ERRORS = {"authentication_failed", "billing_error"}
LIMIT_ERRORS = {"rate_limit"}


# Web fetch connects from inside the sandbox, which can reach only the model's host, so it could never work:
# it is off for every worker. Web search runs on the provider's side, inside the call to the model, and is
# the lane's choice (web_search, on by default). With it on, what a worker can read may go into its queries.
NO_FETCH = ("--disallowedTools", "WebFetch")
NO_WEB = ("--disallowedTools", "WebSearch", "WebFetch")


def command(prompt: str, *, program: Sequence[str] = ("claude",), model: str | None = None, max_turns: int = 60,
            resume: str | None = None, web_search: bool = True) -> list[str]:
    """The command line for one run of the worker. The model's name is passed as written."""
    argv = [*program, "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions", "--max-turns", str(max_turns)]
    if model:
        argv += ["--model", model]
    if resume:
        argv += ["--resume", resume]
    # Last: the flag takes a list, and nothing after it can be taken for part of that list.
    return [*argv, *(NO_FETCH if web_search else NO_WEB)]


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class Reader:
    """Takes the worker's output a line at a time: keeps every line, and picks out what the engine needs."""

    def __init__(self, trajectory: Path, on_call: Callable[[dict], None],
                 on_printed: Callable[[str | None, int], None] | None = None,
                 on_search: Callable[[], None] | None = None) -> None:
        trajectory.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(trajectory, "ab")
        self._on_call = on_call
        self._on_printed = on_printed
        self._on_search = on_search
        self._seen: set[str] = set()
        self._errors: set[str] = set()
        self.session_id: str | None = None
        self.calls = 0          # model calls, counted by message id
        self.tool_calls = 0
        self.unreadable = 0     # lines that were not a JSON object
        self.result: dict | None = None   # the closing line; None when the worker ended without one

    def feed(self, line: bytes) -> None:
        self._file.write(line if line.endswith(b"\n") else line + b"\n")
        self._file.flush()
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            obj = None
        if not isinstance(obj, dict):
            self.unreadable += 1
            return
        if isinstance(obj.get("session_id"), str):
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
        if self._errors & LOGIN_ERRORS or status in (401, 403):
            return "login_rejected"
        if self._errors & LIMIT_ERRORS or status == 429:
            return "usage_limit"
        return None

    def close(self) -> None:
        self._file.close()
