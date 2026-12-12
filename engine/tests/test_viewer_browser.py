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
                           summary=lambda seq: ATTACK, vouched_pull=lambda url: url == "https://example.invalid/pull/1")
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


def a_run_of_three_rounds():
    """Three rounds of four cycles each, under a limit of six cycles a round: iterations 1 to 12 in the ledger."""
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events, seq, iteration = [], 0, 0

    def add(kind, body):
        nonlocal seq
        seq += 1
        events.append(Event(seq, f"2026-12-11T{10 + seq // 60:02d}:{seq % 60:02d}:00+00:00", kind, body))

    add("run_started", {"resumed": False, "budgets": {"iterations": 6, "ticket_usd": 5}})
    for round_ in (1, 2, 3):
        if round_ > 1:
            add("feedback", {"round": round_, "file": f"feedback-{round_}.md"})
            add("run_started", {"resumed": False, "round": round_, "budgets": {"iterations": 6}})
        for cycle in (1, 2, 3, 4):
            iteration += 1
            add("stage_started", {"stage": "implement", "iteration": iteration})
            add("stage_finished", {"stage": "implement", "iteration": iteration, "signal": "done",
                                   "duration_s": 60, "cost_usd": 0.1})
            met = cycle == 4
            add("stage_finished", {"stage": "filter", "iteration": iteration,
                                   "signal": "passed" if met else "not_passed",
                                   "output": {"verdicts": [{"id": "AC-01", "verdict": "met" if met else "not_met",
                                                            "failing": 0 if met else 1, "checks": 3}],
                                              "failing_all": 0 if met else 5 - cycle}})
        add("stage_finished", {"stage": "deliver", "iteration": iteration, "signal": "delivered",
                               "output": {"url": "https://example.invalid/pull/1", "draft": False}})
        add("graph_result", {"result": "passed", "code": ""})
    sources = view.Sources(feedback=lambda round_: "Please look again.")
    return view.export(run, events, title="three rounds", body="", forge="local", graph=None, sources=sources)


def test_a_cycle_is_counted_within_its_round_against_the_limit_for_one_round(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_run_of_three_rounds())
    page.locator(".steps button").last.click()
    assert "round 3 · cycle 4 of 6" in page.inner_text(".chamber")
    assert "cycle 12" not in page.inner_text("main")
    assert asked == [own]


def test_every_cycle_of_a_long_run_can_be_seen_in_the_chart(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_run_of_three_rounds())
    page.locator(".steps button").last.click()
    labels = page.locator(".chart .labels span")
    assert labels.count() == 12
    assert labels.last.inner_text() == "R3 · 4"
    chart = page.locator(".chart").bounding_box()
    for index in (0, 11):
        labels.nth(index).scroll_into_view_if_needed()
        shown, frame = labels.nth(index).bounding_box(), page.locator(".chart").bounding_box()
        assert frame["x"] <= shown["x"] and shown["x"] + shown["width"] <= frame["x"] + frame["width"] + 1
    assert chart["width"] <= page.viewport_size["width"]


def test_the_page_s_policy_blocks_a_request_even_when_a_script_on_it_asks_for_one(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, an_export())
    reached = []   # what got past the page's policy: the browser handed it on to be fetched, and it is answered here

    def answer(route):
        reached.append(route.request.url)
        route.fulfill(status=200, body="")
    page.route("https://example.invalid/**", answer)
    page.evaluate("""() => {
        fetch("https://example.invalid/fetched").catch(() => {});
        const image = new Image();
        image.src = "https://example.invalid/image.png";
        document.body.append(image);
    }""")
    page.wait_for_timeout(500)
    assert reached == []


def an_old_run_cut_short():
    """A resumed second round, verdicts with no counts, a worker killed, and no result at all."""
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [
        Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {}}),
        Event(2, "2026-12-11T10:01:00+00:00", "stage_finished", {"stage": "filter", "iteration": 1,
                                                                 "signal": "not_passed",
                                                                 "output": {"verdicts": [{"id": "AC-01",
                                                                                          "verdict": "not_met"}]}}),
        Event(3, "2026-12-11T10:02:00+00:00", "feedback", {"round": 2}),
        Event(4, "2026-12-11T10:03:00+00:00", "run_started", {"resumed": False, "round": 2}),
        Event(5, "2026-12-11T10:04:00+00:00", "run_started", {"resumed": True, "round": 2}),
        Event(6, "2026-12-11T10:05:00+00:00", "stage_finished", {"stage": "implement", "iteration": 2,
                                                                 "signal": "done", "ended_by": "killed"}),
    ]
    return view.export(run, events, title="cut short", body="", forge="local", graph=None, sources=view.Sources())


def test_an_old_run_cut_short_reads_plainly(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, an_old_run_cut_short())
    steps = page.locator(".steps button")
    words = steps.all_inner_texts()
    assert any("Round 2" in each for each in words) and any("Resumed · round 2" in each for each in words)
    assert any("implement: done (killed)" in each for each in words)
    steps.last.click()
    assert page.inner_text("#statustext") == "No result recorded"
    assert "null" not in page.inner_text("main")
    assert asked == [own]
