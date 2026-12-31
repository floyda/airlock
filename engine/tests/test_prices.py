import json

import pytest

from airlock_engine import prices, worker


def test_a_call_is_priced_from_its_token_counts():
    cost = prices.cost("claude-sonnet-5-5", input=1_000_000, output=1_000_000, cache_read=1_000_000,
                       cache_write=3_000_000, cache_write_1h=1_000_000)
    # 2.00 in, 10.00 out, 0.10 read, two million written for five minutes at 2.50, one million for an hour at 4.00
    assert cost == pytest.approx(2.00 + 10.00 + 0.10 + 5.00 + 4.00)


@pytest.mark.parametrize("model", ["claude-sonnet-5-5[1m]", "claude-sonnet-5-5-20261001", "claude-sonnet-5-5@20261001"])
def test_a_suffixed_id_is_priced_as_its_base_model(model):
    assert prices.find(model) == prices.find("claude-sonnet-5-5")


def test_an_id_that_only_starts_like_a_known_one_is_not_that_model():
    assert prices.find("claude-sonnet-5-55") is None and prices.find("claude-sonnet") is None


@pytest.mark.parametrize("model", ["scripted", None, "", 7])
def test_a_model_with_no_row_is_priced_at_the_dearest_rate_and_never_free(model):
    assert prices.find(model) is None
    assert prices.cost(model, output=1_000_000) == prices.DEAREST.output > 0


def test_every_row_has_five_positive_prices():
    assert set(prices.TABLE) >= {"claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-1"}
    for row in prices.TABLE.values():
        assert min(row.input, row.output, row.cache_read, row.cache_write, row.cache_write_1h) > 0


def test_spend_adds_up_calls_and_what_was_printed():
    spend = prices.Spend()
    spend.call({"model": "claude-sonnet-5-5", "input": 1000, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0})
    spend.printed("claude-sonnet-5-5", 3000)        # 3 bytes a token: about 1000 tokens of output
    assert spend.usd == pytest.approx(1000 * 2.00 / 1e6 + 1001 * 10.00 / 1e6)


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-fable-5-1", "scripted"])
def test_a_web_search_costs_a_cent_whatever_the_model(model):
    assert prices.SEARCH_USD == 0.01
    assert prices.cost(model, searches=3) == pytest.approx(0.03)


def test_spend_counts_reported_searches_at_a_cent_and_a_search_call_at_its_most():
    spend = prices.Spend()
    spend.call({"model": "claude-sonnet-5-5", "input": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0,
                "searches": 2})
    assert (spend.searches, spend.usd) == (2, pytest.approx(0.02))
    spend.search_call()                              # Claude Code's own WebSearch tool: its searches are not reported
    assert spend.searches == 3 and spend.usd == pytest.approx(0.02 + prices.SEARCHES_A_CALL * 0.01)


def test_the_dearest_row_is_at_least_every_row_on_every_field():
    for row in prices.TABLE.values():
        for field in ("input", "output", "cache_read", "cache_write", "cache_write_1h"):
            assert getattr(prices.DEAREST, field) >= getattr(row, field)


def test_the_current_fable_is_priced():
    assert prices.find("claude-fable-5-2") is not None


def test_the_overshoot_of_one_call_in_flight_is_a_whole_context_written_for_an_hour_and_one_block_of_output():
    # 200,000 tokens at the one-hour cache write price, and 32,000 output tokens.
    assert prices.overshoot("claude-fable-5-1") == pytest.approx(200_000 * 20.00 / 1e6 + 32_000 * 50.00 / 1e6)
    assert prices.overshoot("claude-fable-5-1") == pytest.approx(5.60)
    assert prices.overshoot("claude-sonnet-5-5") == pytest.approx(1.12)
    assert prices.overshoot("a-model-with-no-row") == pytest.approx(5.60)          # the dearest row's


def thought(text="", signature="s" * 3000, **more):
    return [{"type": "thinking", "thinking": text, "signature": signature, **more}]


def line(content):
    return len(json.dumps({"type": "assistant", "message": {"content": content}}, ensure_ascii=False).encode())


def test_thinking_that_comes_as_text_and_as_a_signature_is_counted_once_at_the_dearer_of_the_two():
    text = "a thought. " * 200
    for words, signed, dearer in ((text, "s" * 900, len(text) + 2), (text, "s" * 9000, 4500)):
        content = thought(words, signed)
        envelope = line(content) - len(text) - 2 - len(signed)
        assert prices.printed_bytes(line(content), content) == envelope + dearer


def test_thinking_whose_text_is_not_shown_is_still_counted_by_its_signature():
    content = thought("")
    assert prices.printed_bytes(line(content), content) >= 1500
    hidden = [{"type": "redacted_thinking", "data": "s" * 3000}]
    assert prices.printed_bytes(line(hidden), hidden) >= 1500


def test_a_line_with_no_thinking_is_priced_whole():
    content = [{"type": "text", "text": "x" * 500, "signature": "s" * 500}]
    assert prices.printed_bytes(700, content) == prices.printed_bytes(700, "words") == 700


def test_the_reader_prices_a_line_of_thinking_so(tmp_path):
    seen = []
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None, lambda model, size: seen.append(size))
    text = "t" * 3000
    data = json.dumps({"type": "assistant", "message": {"id": "m", "content": thought(text)}}).encode()
    reader.feed(data)
    reader.close()
    assert seen == [len(data) - 3000]
