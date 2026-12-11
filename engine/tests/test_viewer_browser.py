"""The replay page in a real browser: what a worker wrote is shown as text and never runs, and the page asks for
nothing over the network. Marked `browser`: it needs Playwright's Chromium, so it runs only when asked
(`uv run pytest -m browser`). AIRLOCK_CHROMIUM names a Chromium to use instead of Playwright's own."""
import os

import pytest

from airlock_engine import replay, view
from airlock_engine.ledger import Event, Run

pytestmark = pytest.mark.browser

ATTACK = '<img src=x onerror="window.__ran=1"></script><script>window.__ran=2</script>'


def an_export(**change):
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [
        Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"ticket_usd": 2}}),
        Event(2, "2026-12-11T10:00:05+00:00", "stage_started", {"stage": "implement", "iteration": 1,
                                                                "trajectory": "trajectory-2.jsonl"}),
        Event(3, "2026-12-11T10:05:00+00:00", "stage_finished", {"stage": "implement", "iteration": 1,
                                                                 "signal": "done", "cost_usd": 0.4}),
        Event(4, "2026-12-11T10:06:00+00:00", "stage_finished", {"stage": "filter", "iteration": 1, "signal": "passed",
                                                                 "output": {"verdicts": [{"id": "AC-01", "verdict": "met",
                                                                                          "failing": 0, "checks": 3}],
                                                                            "failing_all": 0}}),
        Event(5, "2026-12-11T10:06:10+00:00", "stage_finished", {
            "stage": "deliver", "iteration": 1, "signal": "delivered",
            "output": {"url": "https://example.invalid/pull/1", "draft": False}}),
        Event(6, "2026-12-11T10:06:20+00:00", "graph_result", {"result": "passed", "code": ""}),
    ]
    from airlock_engine.watch import Action
    sources = view.Sources(actions=lambda seq: [Action("2026-12-11T10:01:00Z", "bash", ATTACK)],
                           summary=lambda seq: ATTACK)
    made = view.export(run, events, title=ATTACK, body=ATTACK, forge="local", graph=None, sources=sources)
    made.update(change)
    return made


@pytest.fixture
def browser():
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as driver:
        given = os.environ.get("AIRLOCK_CHROMIUM")
        launched = driver.chromium.launch(**({"executable_path": given} if given else {}))
        yield launched
        launched.close()


def opened(browser, tmp_path, made):
    path = tmp_path / "run.html"
    path.write_text(replay.page(made), encoding="utf-8")
    page = browser.new_page()
    asked = []
    page.on("request", lambda request: asked.append(request.url))
    page.goto(path.as_uri())
    return page, asked, path.as_uri()


def test_what_a_worker_wrote_is_shown_as_text_and_never_runs(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, an_export())
    assert page.evaluate("window.__ran") is None
    assert ATTACK in page.inner_text("h1")
    assert page.locator("img").count() == 0
    page.locator(".steps button").last.click()   # the end, where the worker's summary has been written
    page.get_by_role("button", name="Worker's summary").click()
    page.get_by_role("button", name="Ticket text").click()
    assert ATTACK in page.inner_text(".fold") and page.evaluate("window.__ran") is None
    assert asked == [own]


def test_playing_reaches_the_result_and_the_pull_request_is_a_link(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, an_export())
    page.get_by_role("button", name="16×").click()
    page.get_by_role("button", name="Play").click()
    sync = pytest.importorskip("playwright.sync_api")
    sync.expect(page.locator("#statustext")).to_have_text("Passed", timeout=10_000)
    assert page.get_attribute("a", "href") == "https://example.invalid/pull/1"
    assert asked == [own]


def test_an_export_of_another_schema_is_refused_in_plain_words(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, an_export(schema=99))
    assert "another version of airlock" in page.inner_text("main")
    assert page.locator(".steps").count() == 0
