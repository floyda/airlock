"""What a model call costs: a small table of prices, and a running total for one worker stage.

Prices are dollars per million tokens. A model with no row is priced at the dearest row: a count that
runs high stops a worker early, one that runs low lets it overspend."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

BYTES_PER_TOKEN = 3   # deliberately low, so output priced from its size runs high
# The encrypted signature that comes with a block of thinking, or stands in for one that is not shown: the bytes of it that
# go to a token of the thinking, which is billed as output. Set from 1,827 recorded sessions (31 December 2026): at 6 the
# count of every one of them was still at least 15% above its real output, and about 80% above it over them all. At 10 the
# lowest fell below its real output.
SIGNATURE_BYTES_PER_TOKEN = 6
SEARCH_USD = 0.01     # one web search, whatever the model: $10 per 1,000. Its results come back as input tokens.
SEARCHES_A_CALL = 8   # the most one call of Claude Code's WebSearch tool may search (it asks the API for max_uses 8)
# What one call in flight when the watchdog trips can add past ticket_usd: assumed, not pinned anywhere. A context of
# this size written whole to the one-hour cache (the dearest way to send input), and one block of output this long.
CONTEXT_TOKENS = 200_000
BLOCK_TOKENS = 32_000


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float       # written with a five-minute life
    cache_write_1h: float    # written with a one-hour life


TABLE: dict[str, Price] = {name: Price(**row) for name, row in
                           json.loads((Path(__file__).parent / "prices.json").read_text()).items()}
DEAREST = max(TABLE.values(), key=lambda row: row.output)


def find(model: object) -> Price | None:
    """The row for a model id. An id may carry a suffix: a date, or a setting in brackets."""
    if not isinstance(model, str):
        return None
    for name, row in TABLE.items():
        rest = model[len(name):] if model.startswith(name) else None
        if rest == "" or (rest and (rest[0] == "[" or (rest[0] in "-@" and rest[1:].isdigit()))):
            return row
    return None


def cost(model: object, *, input: int = 0, output: int = 0, cache_read: int = 0, cache_write: int = 0,
         cache_write_1h: int = 0, searches: int = 0) -> float:
    """Dollars for one call. cache_write is every token written; cache_write_1h is how many of those got an hour."""
    row = find(model) or DEAREST
    short = max(cache_write - cache_write_1h, 0)
    return ((input * row.input + output * row.output + cache_read * row.cache_read + short * row.cache_write
             + cache_write_1h * row.cache_write_1h) / 1_000_000 + searches * SEARCH_USD)


def overshoot(model: object) -> float:
    """The most one call in flight at a trip adds past the limit: the engine's count first sees a call's input on
    its first finished block, so a call can bring its whole context and one block of output in one line."""
    return cost(model, output=BLOCK_TOKENS, cache_write=CONTEXT_TOKENS, cache_write_1h=CONTEXT_TOKENS)


def printed_bytes(size: int, content: object) -> int:
    """The bytes a line of output is priced at. Thinking comes twice, as text and as its signature, and is billed once:
    the dearer of the two counts. Where no text is shown the signature is the only trace of it, so it is never left out."""
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict) or block.get("type") not in ("thinking", "redacted_thinking"):
            continue
        text, signed = block.get("thinking"), block.get("signature", block.get("data"))
        text = len(json.dumps(text, ensure_ascii=False).encode(errors="replace")) if isinstance(text, str) else 0
        signed = len(signed.encode(errors="replace")) if isinstance(signed, str) else 0
        priced = signed * BYTES_PER_TOKEN // SIGNATURE_BYTES_PER_TOKEN
        size += max(text, priced) - text - signed
    return max(size, 0)


class Spend:
    """A worker stage's cost so far, from what its stream reports. Read by the watchdog while the worker runs."""

    def __init__(self) -> None:
        self.usd = 0.0
        self.searches = 0   # web searches: those the stream reports, and one for each WebSearch tool call

    def call(self, call: dict) -> None:
        """One model call's input side and the searches it reports, as the reader hands them over."""
        self.searches += call.get("searches", 0)
        self.usd += cost(call.get("model"), input=call.get("input", 0), cache_read=call.get("cache_read", 0),
                         cache_write=call.get("cache_write", 0), cache_write_1h=call.get("cache_write_1h", 0),
                         searches=call.get("searches", 0))

    def printed(self, model: object, size: int) -> None:
        """Output, priced from the size of the line it arrived in: the stream's own output count is an early one."""
        self.usd += cost(model, output=size // BYTES_PER_TOKEN + 1)

    def search_call(self) -> None:
        """One call of Claude Code's WebSearch tool. It searches in a model call of its own, whose usage the stream
        does not print, so it is priced at the most that call may search, and counted as one search."""
        self.searches += 1
        self.usd += SEARCHES_A_CALL * SEARCH_USD
