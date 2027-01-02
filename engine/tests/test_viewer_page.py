"""The replay page's own rules, read from its text: it reaches nothing outside itself and never turns data into HTML.
What it does in a real browser is in test_viewer_browser.py."""
import re

from airlock_engine import replay

TEXT = replay.PAGE.read_text(encoding="utf-8")
SCRIPT = TEXT[TEXT.index('<script>\n"use strict";'):TEXT.rindex("</script>")]


STAGE_A_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
                  "base-uri 'none'; form-action 'none'")


def test_the_page_says_by_policy_that_it_loads_nothing_from_anywhere_and_asks_only_its_own_server():
    policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', TEXT).group(1)
    assert "default-src 'none'" in policy and "base-uri 'none'" in policy and "form-action 'none'" in policy
    assert "http" not in policy and "*" not in policy
    assert policy.replace(" connect-src 'self';", "") == STAGE_A_POLICY   # stage A's, and connect-src 'self' only


def test_the_page_s_script_never_turns_text_into_html_or_code():
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                   "setAttribute(\"href", "srcdoc", ".src ="):
        assert banned not in SCRIPT, banned


def test_the_page_names_no_address_and_asks_its_own_server_only_for_runs_and_spend():
    for banned in ("XMLHttpRequest", "WebSocket", "sendBeacon", "import(", "http://", "https://", "<link",
                   "@import", "url(", "navigator.", "window.open", "postMessage", "localStorage", "document.cookie"):
        assert banned not in TEXT, banned
    asks = re.findall(r"(?:fetch|EventSource)\((.{0,8})", SCRIPT)
    assert asks and all(each.startswith(('"/runs', '"/spend"')) for each in asks), asks
    assert SCRIPT.count("fetch(") == len(re.findall(r'fetch\("/(runs|spend")', SCRIPT))
    assert SCRIPT.count("EventSource(") == len(re.findall(r'EventSource\("/runs', SCRIPT)) == 1


def test_the_page_is_live_only_when_served_empty_at_its_own_address_on_this_machine():
    assert 'mode === "live" && data === null && location.protocol === "http:"' in SCRIPT
    assert '(location.hostname === "127.0.0.1" || location.hostname === "localhost")' in SCRIPT
    assert TEXT.count('<script type="application/json" id="mode">"replay"</script>') == 1


def test_a_link_is_made_in_one_place_and_only_for_a_plain_https_address():
    assert SCRIPT.count(".href =") == 1
    made = SCRIPT[SCRIPT.index("function safeLink"):]
    assert made.index(".href =") < made.index("\n  }\n")   # inside safeLink, after its test of the address
    assert r"/^https:\/\/[^\s\"'<>\\]+$/" in made or "/^https:\\/\\/" in made


def test_the_page_has_exactly_one_data_slot_for_an_export():
    assert TEXT.count(replay.SLOT) == 1


def test_the_why_panel_is_folded_and_fetches_nothing_until_it_is_opened():
    made = SCRIPT[SCRIPT.index("function whyPanel"):]
    made = made[:made.index("\n  }\n")]
    assert 'el("details", "why")' in made and "panel.open = why.open" in made
    assert made.index('addEventListener("toggle"') < made.index("if (why.open) ask();")
    assert made.count("fetch(") == 1 and made.index("fetch(") > made.index("const ask = () =>")
    assert 'what = "explanation"' in made and 'fetch("/runs/" + encodeURIComponent(id) + "/" + what, SAME)' in made
    assert "textContent" in made


def test_the_why_panel_is_drawn_only_in_live_mode():
    assert "if (live && openId && end && newestOf(one))" in SCRIPT
