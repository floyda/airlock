"""The replay page's own rules, read from its text: it reaches nothing outside itself and never turns data into HTML.
What it does in a real browser is in test_viewer_browser.py."""
import re

from airlock_engine import replay

TEXT = replay.PAGE.read_text(encoding="utf-8")
SCRIPT = TEXT[TEXT.index('<script>\n"use strict";'):TEXT.rindex("</script>")]


def test_the_page_says_by_policy_that_it_loads_nothing_from_anywhere():
    policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', TEXT).group(1)
    assert "default-src 'none'" in policy and "base-uri 'none'" in policy and "form-action 'none'" in policy
    assert "connect-src" not in policy and "http" not in policy


def test_the_page_s_script_never_turns_text_into_html_or_code():
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                   "setAttribute(\"href", "srcdoc", ".src ="):
        assert banned not in SCRIPT, banned


def test_the_page_names_no_address_and_asks_for_nothing_over_the_network():
    for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import(", "http://",
                   "https://", "<link", "@import", "url("):
        assert banned not in TEXT, banned


def test_a_link_is_made_in_one_place_and_only_for_a_plain_https_address():
    assert SCRIPT.count(".href =") == 1
    made = SCRIPT[SCRIPT.index("function safeLink"):]
    assert made.index(".href =") < made.index("\n  }\n")   # inside safeLink, after its test of the address
    assert r"/^https:\/\/[^\s\"'<>\\]+$/" in made or "/^https:\\/\\/" in made


def test_the_page_has_exactly_one_data_slot_for_an_export():
    assert TEXT.count(replay.SLOT) == 1
