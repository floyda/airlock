"""The replay page in a real browser: what a worker wrote is shown as text and never runs, and the page asks for
nothing over the network. Marked `browser`: it needs Playwright's Chromium, so it runs only when asked
(`uv run pytest -m browser`). AIRLOCK_CHROMIUM names a Chromium to use instead of Playwright's own."""
import os
import re
from pathlib import Path

import chromium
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
def browser(request):
    """The Chromium AIRLOCK_CHROMIUM names, Playwright's, or one that another Playwright downloaded. With none on this
    machine the tests fail when they were asked for by name, saying where they looked: installing a browser is the
    owner's call, never a test's."""
    asked = request.config.getoption("markexpr") or ""
    try:
        import playwright.sync_api as sync
    except ImportError:
        chromium.missing(asked, "Playwright is not installed: run `uv sync`")
    with sync.sync_playwright() as driver:
        found, looked = chromium.look(Path.home(), os.environ, driver.chromium.executable_path)
        if found is None:
            chromium.missing(asked, f"no Chromium here: looked in {', '.join(looked)}; run `uv run playwright install "
                                    "chromium`, or name one with AIRLOCK_CHROMIUM")
        # Playwright's own is started as Playwright likes: with no window, that is its headless build.
        own = found == driver.chromium.executable_path
        launched = driver.chromium.launch(**({} if own else {"executable_path": found}))
        yield launched
        launched.close()


def opened(browser, tmp_path, made, view="details"):
    """The page with the run inside it, at one of its views: most of these tests are of the details."""
    path = tmp_path / "run.html"
    path.write_text(replay.page(made), encoding="utf-8")
    page = browser.new_page()
    asked = []
    page.on("request", lambda request: asked.append(request.url))
    own = path.as_uri() + ("?view=details" if view == "details" else "")
    page.goto(own)
    return page, asked, own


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


def an_agreement_run(ended: bool = True, declined: bool = False):
    """Two readers of eight cases; the host finds two that disagree, one of them undecided, and hands it back. With
    `ended` False, the host has compared nothing yet: that was one session, and cases are left to read. With `declined`,
    the second reader's model declined, so nothing is compared."""
    run = Run(run_id="chunk-01-1", ticket="chunk-01", lane="agree", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"ticket_usd": 2},
                                                                     "agree": {"readers": ["m-1", "m-2"]}})]
    for number in (1, 2):
        events += [
            Event(2 * number, f"2026-12-11T10:0{2 * number}:00+00:00", "stage_started",
                  {"stage": f"read-{number}", "iteration": 1, "trajectory": f"trajectory-{2 * number}.jsonl"}),
            Event(2 * number + 1, f"2026-12-11T10:0{2 * number + 1}:00+00:00", "stage_finished",
                  {"stage": f"read-{number}", "iteration": 1, "signal": "done", "cost_usd": 0.3,
                   "output": {"reader": number, "cases": 8, "taken": 8, "missing": 0}})]
    events += [Event(6, "2026-12-11T10:06:00+00:00", "stage_finished",
                     {"stage": "compare", "iteration": 1, "signal": "not_agreed",
                      "output": {"cases": 8, "disagreed": 2, "undecided": 1}}),
               Event(7, "2026-12-11T10:06:10+00:00", "graph_result",
                     {"result": "failed", "code": "graph", "fail": "not_agreed"})]
    if not ended:
        events[-2:] = [Event(6, "2026-12-11T10:06:00+00:00", "stage_finished",
                             {"stage": "compare", "iteration": 1, "signal": "more",
                              "output": {"cases": 8, "waiting": 5, "disagreed": 0, "undecided": 0}})]
    if declined:
        events[-2].body["output"] = {"cases": 8, "disagreed": 0, "undecided": 0, "reason": "refused"}
    from airlock_engine.graph import Choice, Fail, Loop, StageNode
    nodes = (Loop("once", 1, (StageNode("read-1"), StageNode("read-2"), StageNode("compare")), ("compare", "agreed")),
             Choice("once", (), (Fail("not_agreed"),)))
    return view.export(run, events, title=None, body=None, forge=None, graph=nodes, sources=view.Sources(),
                       agreement=True)


def test_an_agreement_run_shows_its_readers_and_how_many_cases_agree_in_place_of_criteria(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, an_agreement_run())
    page.locator(".steps button").last.click()
    panel = page.inner_text(".split .card")
    assert "READERS AGREE" in panel.upper() and "6" in panel and "of 8 cases" in panel
    assert "reader 1" in panel and "reader 2" in panel and "2 disagree, 1 undecided" in panel
    assert page.inner_text("#statustext") == "Not passing · not agreed"
    assert "Criteria met" not in page.inner_text("main") and asked == [own]
    assert "Branch" not in page.inner_text(".facts") and "chunk-01" in page.inner_text(".facts")


def test_an_agreement_run_whose_reader_s_model_declined_says_so_and_claims_no_agreement(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, an_agreement_run(declined=True))
    page.locator(".steps button").last.click()
    panel = page.inner_text(".split .card")
    assert "handed back" in panel and "a reader's model declined" in panel
    assert "agreed" not in panel and "disagree" not in panel
    assert "Handed back: a reader's model declined" in page.locator(".steps").inner_text()


def test_a_run_stopped_because_the_model_declined_says_so_in_airlock_s_words(browser, tmp_path):
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"ticket_usd": 2}}),
              Event(2, "2026-12-11T10:01:00+00:00", "fault", {"kind": "model_refused", "response": "stop", "stage": "implement"}),
              Event(3, "2026-12-11T10:01:01+00:00", "graph_result", {"result": "stopped", "code": "fault", "fault": "model_refused"})]
    page, _, _ = opened(browser, tmp_path, view.export(run, events, title="t", body="", forge="local", graph=None, sources=view.Sources()))
    assert "Fault: model_refused (the model declined to do this work)" in page.locator(".steps").inner_text()


def test_an_agreement_run_between_two_sessions_says_there_is_more_to_read_and_claims_no_agreement(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, an_agreement_run(ended=False))
    page.locator(".steps button").last.click()
    panel = page.inner_text(".split .card")
    assert "of 8 cases read · more to read" in panel and "agreed" not in panel
    assert "8 cases read, more to read" in page.locator(".steps button").last.inner_text()


def an_agreement_run_with_its_second_reader_at_work(more=()):
    """Reader 1 has read eight cases; reader 2 has begun and called its model three times. Nothing compared yet."""
    run = Run(run_id="chunk-03-1", ticket="chunk-03", lane="agree", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"ticket_usd": 5},
                                                                     "agree": {"readers": ["m-1", "m-2"]}}),
              Event(2, "2026-12-11T10:00:01+00:00", "stage_started", {"stage": "read-1", "iteration": 1}),
              Event(3, "2026-12-11T10:00:02+00:00", "sandbox_started", {"name": "s-1", "role": "reader"}),
              Event(4, "2026-12-11T10:00:10+00:00", "model_call", {"stage": "read-1", "iteration": 1, "input": 9}),
              Event(5, "2026-12-11T10:01:01+00:00", "stage_finished",
                    {"stage": "read-1", "iteration": 1, "signal": "done", "cost_usd": 0.04, "duration_s": 60.0,
                     "output": {"reader": 1, "model": "m-1", "cases": 8, "taken": 8, "missing": 0, "turns": 5,
                                "tool_calls": 7}}),
              Event(6, "2026-12-11T10:01:02+00:00", "stage_started", {"stage": "read-2", "iteration": 1}),
              Event(7, "2026-12-11T10:01:03+00:00", "sandbox_started", {"name": "s-2", "role": "reader"})]
    events += [Event(8 + n, f"2026-12-11T10:01:{20 + 10 * n}+00:00", "model_call",
                     {"stage": "read-2", "iteration": 1, "input": 9}) for n in range(3)]
    events += more
    from airlock_engine.graph import Choice, Fail, Loop, StageNode
    nodes = (Loop("once", 1, (StageNode("read-1"), StageNode("read-2"), StageNode("compare")), ("compare", "agreed")),
             Choice("once", (), (Fail("not_agreed"),)))
    return view.export(run, events, title=None, body=None, forge=None, graph=nodes, sources=view.Sources(),
                       agreement=True)


def test_a_reader_at_work_shows_its_time_and_model_calls_and_the_case_count_shows_before_any_comparison(browser,
                                                                                                        tmp_path):
    page, asked, own = opened(browser, tmp_path, an_agreement_run_with_its_second_reader_at_work())
    page.locator(".steps button").last.click()
    assert page.inner_text(".steps button >> nth=-1").endswith("read-2 begins")
    panel = page.inner_text(".split .card")
    assert "of 8 cases" in panel and "compared when every reader is done" in panel
    assert "8 of 8 answered\nm-1 · 1 min 00 s · $0.04 · 5 turns · 7 tool calls" in panel
    assert "reading" in panel and "38 s · 3 model calls\nm-2" in panel
    strip = page.inner_text(".progress")
    assert "reader 1 ✓" in strip and "reader 2 · reading" in strip and "compare · waiting" in strip
    log = page.inner_text(".feed")
    for line in ("started · 2 readers (m-1, m-2)", "reader 2 (m-2) begins", "a fresh sandbox is started for the reader",
                 "reader 2: 1 model call so far",
                 "reader 1 done: 8 of 8 answered · m-1 · 1 min 00 s · $0.04 · 5 turns · 7 tool calls"):
        assert line in log, line
    assert asked == [own]


def test_while_the_answers_are_compared_the_strip_says_so_in_plain_words(browser, tmp_path):
    made = an_agreement_run_with_its_second_reader_at_work(more=[
        Event(11, "2026-12-11T10:02:00+00:00", "stage_finished",
              {"stage": "read-2", "iteration": 1, "signal": "done", "cost_usd": 0.04, "duration_s": 58.0,
               "output": {"reader": 2, "model": "m-2", "cases": 8, "taken": 8, "missing": 0}}),
        Event(12, "2026-12-11T10:02:01+00:00", "stage_started", {"stage": "compare", "iteration": 1})])
    page, asked, own = opened(browser, tmp_path, made)
    page.locator(".steps button").last.click()
    strip = page.inner_text(".progress")
    assert "compare · the readers' answers are being compared" in strip and "comparing" not in strip


# ---------------------------------------------------------------------------------------------------------------------
# Live: the page as `airlock serve` gives it, against a real server on made-up runs.

import json as _json
import threading

from airlock_engine import lanes, serve
from airlock_engine.ledger import Ledger


def a_line(text, n=1):
    return _json.dumps({"type": "assistant", "timestamp": f"2026-12-11T10:00:{n:02d}Z", "message": {
        "content": [{"type": "tool_use", "name": "Bash", "input": {"command": text}}]}}) + "\n"


class Writing:
    """A made-up run written a piece at a time, as a runner writes one."""

    def __init__(self, project):
        self.ledger = Ledger(project / ".airlock" / "ledger.db")
        self.run_id = self.ledger.new_run("T-001", "toy", "sha256:00")
        self.folder = project / ".airlock" / "runs" / self.run_id
        self.folder.mkdir(parents=True)
        self.trajectory = self.folder / "trajectory-2.jsonl"
        self.trajectory.write_text("")
        self.add("run_started", {"ticket": "T-001", "lane": "toy", "resumed": False, "budgets": {"ticket_usd": 2}})
        self.add("stage_started", {"stage": "intake", "iteration": 0})
        self.add("stage_finished", {"stage": "intake", "iteration": 0, "signal": "accepted"})

    def add(self, kind, body):
        self.ledger.add(self.run_id, kind, body)

    def act(self, text, n=1):
        with self.trajectory.open("a") as handle:
            handle.write(a_line(text, n))

    def implement(self, iteration):
        self.add("stage_started", {"stage": "implement", "iteration": iteration, "trajectory": self.trajectory.name})

    def finish(self):
        self.add("stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "cost_usd": 0.3})
        self.add("graph_result", {"result": "failed", "code": "graph", "fail": "attempts_exhausted"})
        self.add("run_closed", {})


@pytest.fixture
def served(project):
    server = serve.make([lanes.load(project / "lanes.yaml")], port=0)
    server.poll_s = 0.1
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def live_page(browser, server, where="", view="details"):
    page = browser.new_page()
    asked = []
    page.on("request", lambda request: asked.append(request.url))
    base = f"http://127.0.0.1:{server.server_address[1]}/"
    page.goto(base + ("?view=details" if view == "details" else "") + where)
    return page, asked, base


def test_the_first_screen_lists_the_runs_on_this_machine(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    one, two = Writing(project), Writing(project)
    one.finish()
    page, asked, base = live_page(browser, served)
    sync.expect(page.locator(".runrow")).to_have_count(1, timeout=10_000)   # one ticket: its earlier run is folded
    page.get_by_role("button", name="Show 1 earlier run of T-001").click()
    sync.expect(page.locator(".runrow")).to_have_count(2, timeout=10_000)
    listed = page.inner_text("main")
    assert one.run_id in listed and two.run_id in listed and "lane toy" in listed.lower() and "failed" in listed
    assert "1 ticket" in listed and "2 runs" in listed
    assert page.inner_text("#title") == "Runs on this machine"
    assert all(url.startswith(base) for url in asked)


def test_the_first_screen_says_what_a_followed_lane_waits_for_and_gives_the_line_that_stops_it(
        browser, project, served, monkeypatch):
    sync = pytest.importorskip("playwright.sync_api")
    Writing(project).finish()
    waits = {"lane": "toy", "run": "T-001-1", "waiting_for": "merge", "pull_request": "https://example.invalid/o/r/pull/7",
             "since": "2026-12-21T10:00:00+00:00", "stop": "airlock stop --lanes /x/lanes.yaml --lane toy"}
    monkeypatch.setattr(serve.Site, "following", lambda self: [waits])
    page, asked, base = live_page(browser, served)
    line = page.locator(".following")
    sync.expect(line).to_contain_text("Following: waiting for PR #7 to merge", timeout=10_000)
    assert line.locator("a").get_attribute("href") == waits["pull_request"]
    assert line.locator("code").inner_text() == waits["stop"]
    if os.environ.get("AIRLOCK_SHOT"):
        page.screenshot(path=os.environ["AIRLOCK_SHOT"])
    assert page.locator(".following button").count() == 0
    assert all(url.startswith(base) for url in asked)


def test_the_first_screen_says_how_fast_all_lanes_are_spending(browser, project, served, monkeypatch):
    sync = pytest.importorskip("playwright.sync_api")
    Writing(project).finish()
    monkeypatch.setattr(serve.Site, "burn", lambda self: {"usd_per_hour": 12.4, "limit_usd_per_hour": 40.0})
    page, _, _ = live_page(browser, served)
    sync.expect(page.locator(".burn")).to_have_text("Burn rate: $12.40 an hour over the last two hours, all lanes together · "
                                                    "you are told above $40.00.", timeout=10_000)


def test_the_first_screen_shows_spend_by_stage_and_model_under_the_runs(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    run = Writing(project)
    run.implement(1)
    run.add("model_call", {"stage": "implement", "iteration": 1, "session": "s-1", "model": "claude-sonnet-5-5",
                           "input": 0, "cache_read": 3_000_000, "cache_write": 1_000_000, "cache_write_1h": 1_000_000})
    run.add("session_finished", {"stage": "implement", "iteration": 1, "session": "s-1", "output": 100_000,
                                 "tool_calls": 12, "tool_errors": {"Bash": 2}, "unknown_tools": 1})
    run.finish()
    page, asked, base = live_page(browser, served)
    sync.expect(page.locator(".spendtable tbody tr")).to_have_count(1, timeout=10_000)
    cells = [each.strip() for each in page.locator(".spendtable tbody td").all_inner_texts()]
    assert cells == ["implement", "claude-sonnet-5-5", "1", "$5.30", "75%", "75%", "100%", "100,000", "12", "2", "1"]
    assert all(url.startswith(base) for url in asked)


def test_a_run_being_written_appears_and_moves_on_screen_with_no_replay_controls_until_it_ends(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    run = Writing(project)
    page, asked, base = live_page(browser, served)
    page.locator(".runrow").first.click()
    sync.expect(page.locator("#live")).to_have_text("Live", timeout=10_000)
    sync.expect(page.locator(".steps .step")).to_have_count(2, timeout=10_000)
    assert page.locator("#source").is_hidden()   # one lamp says live, not two badges
    # A run being followed has nothing to play: no replay controls, only the steps so far.
    assert page.locator(".steps button").count() == 0 and page.get_by_role("button", name="Play").count() == 0
    assert page.text_content("#kind") == "airlock · live"
    run.implement(1)
    run.act(ATTACK)
    sync.expect(page.locator(".feed")).to_contain_text(ATTACK, timeout=10_000)
    assert page.evaluate("window.__ran") is None and page.locator("img").count() == 0
    sync.expect(page.locator("#statustext")).to_have_text("Cycling · implement", timeout=10_000)
    run.finish()
    sync.expect(page.locator("#statustext")).to_contain_text("Not passing", timeout=10_000)
    sync.expect(page.locator("#live")).to_have_text("Run closed", timeout=10_000)
    assert page.locator(".steps button").count() == 4 and page.evaluate("window.__ran") is None
    assert page.get_by_role("button", name="Play").count() == 1   # once it has ended, it can be replayed
    assert all(url.startswith(base) for url in asked)


def test_the_live_page_may_not_ask_any_other_address(browser, project, served):
    page, asked, base = live_page(browser, served)
    for address in ("https://example.invalid/x", "http://localhost:1/runs", f"http://localhost:{served.server_address[1]}/runs"):
        said = page.evaluate("(address) => fetch(address).then(() => 'answered', () => 'blocked')", address)
        assert said == "blocked", address
    assert page.evaluate("fetch('/runs').then((answer) => answer.status)") == 200
    assert all(url.startswith(base) for url in asked)


def test_stopping_the_server_shows_the_lost_connection_note(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    run = Writing(project)
    run.implement(1)
    page, asked, base = live_page(browser, served, "#" + run.run_id)
    sync.expect(page.locator("#live")).to_have_text("Live", timeout=10_000)
    served.shutdown()
    served.server_close()
    sync.expect(page.locator("#live")).to_contain_text("Connection lost", timeout=10_000)


def a_talkative_export():
    """A worker stage of 60 entries: words, thinking, calls and their results, one of them an attack."""
    from airlock_engine.watch import Action
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False}),
              Event(2, "2026-12-11T10:00:05+00:00", "stage_started", {"stage": "implement", "iteration": 1,
                                                                      "trajectory": "trajectory-2.jsonl"}),
              Event(3, "2026-12-11T10:05:00+00:00", "stage_finished", {"stage": "implement", "iteration": 1,
                                                                       "signal": "done"})]
    said = [Action("2026-12-11T10:01:00Z", "says", "First I read the spec.\n\nThen " + ATTACK),
            Action("2026-12-11T10:01:01Z", "thinks", "")]
    for n in range(58):
        said.append(Action(f"2026-12-11T10:02:{n:02d}Z", "bash", f"step {n}") if n % 2 == 0
                    else Action(f"2026-12-11T10:02:{n:02d}Z", "done", "ok, 3 lines"))
    sources = view.Sources(actions=lambda seq: said if seq == 2 else [])
    return view.export(run, events, title="talk", body="", forge="local", graph=None, sources=sources)


def test_the_chamber_shows_words_as_text_thinking_apart_and_the_last_forty_following_the_newest(browser, tmp_path):
    made = a_talkative_export()
    made["items"] = [each for each in made["items"] if not (each["kind"] == "action" and each["text"] == "step 57")]
    page, asked, own = opened(browser, tmp_path, made)
    page.locator(".steps button").last.click()
    log = page.locator(".feed .log")
    assert page.evaluate("document.querySelector('.feed .log').children.length") == 40
    assert "step 56" in log.inner_text() and page.evaluate("window.__ran") is None
    done = page.locator(".feed .outcome").first   # a quiet grey line, not boxed like the header's status
    assert done.inner_text() == "ok, 3 lines" and done.evaluate("e => getComputedStyle(e).borderTopStyle") == "none"
    at_bottom = page.evaluate("(() => { const l = document.querySelector('.feed .log'); "
                              "return l.scrollHeight > l.clientHeight && l.scrollTop + l.clientHeight >= l.scrollHeight - 8; })()")
    assert at_bottom
    assert asked == [own]


def test_what_the_worker_says_is_a_paragraph_of_text_and_thinking_is_set_apart(browser, tmp_path):
    made = a_talkative_export()
    made["items"] = [each for each in made["items"] if each["kind"] != "action" or each["tool"] in ("says", "thinks")]
    page, asked, own = opened(browser, tmp_path, made)
    page.locator(".steps button").last.click()
    paragraph = page.locator(".feed .say p")
    assert ATTACK in paragraph.inner_text() and "First I read the spec." in paragraph.inner_text()
    assert page.evaluate("window.__ran") is None and page.locator(".feed img").count() == 0
    assert page.locator(".feed .outcome").count() == 0   # only words and thinking in this one
    thinking = page.locator(".feed .think span:not(.t)")
    assert thinking.inner_text() == "thinking" and thinking.evaluate("e => getComputedStyle(e).fontStyle") == "italic"
    assert paragraph.evaluate("e => getComputedStyle(e).fontStyle") == "normal"


def test_the_why_panel_shows_the_explanation_as_plain_text_only_once_it_is_opened(browser, project, tmp_path):
    sync = pytest.importorskip("playwright.sync_api")
    from engine_helpers import FakeSandboxes
    from test_agreement_explain import explains, handed_back
    box = FakeSandboxes(tmp_path / "sandboxes")
    path, run_id, _, _ = handed_back(project, box, explainer=explains(
        "# Group 1\n" + ATTACK + "\n[a link](https://example.invalid/x)\n"))
    server = serve.make([lanes.load(path)], port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page, asked, base = live_page(browser, server, "#" + run_id)
        sync.expect(page.locator("details.why")).to_have_count(1, timeout=10_000)
        assert not [url for url in asked if url.endswith("/explanation")]
        assert not page.locator("details.why").evaluate("node => node.open")
        page.locator("details.why summary").click()
        sync.expect(page.locator(".whytext")).to_contain_text("Group 1", timeout=10_000)
        shown = page.inner_text(".whytext")
        assert ATTACK in shown and "[a link](https://example.invalid/x)" in shown
        assert page.evaluate("window.__ran") is None
        assert page.locator(".whytext img, .whytext a, .whytext script").count() == 0
        assert [url for url in asked if url.endswith("/explanation")] == [f"{base}runs/{run_id}/explanation"]
        assert all(url.startswith(base) for url in asked)
    finally:
        server.shutdown()
        server.server_close()



def test_what_the_reviewer_found_is_counted_at_once_and_read_as_plain_text_only_once_it_is_opened(browser, project, tmp_path):
    sync = pytest.importorskip("playwright.sync_api")
    from engine_helpers import FakeSandboxes
    from test_quality_review import FOUND, kept
    box = FakeSandboxes(tmp_path / "sandboxes")
    kept(project, box, FOUND | {"what": "Said twice " + ATTACK})
    server = serve.make([lanes.load(project / "lanes.yaml")], port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page, asked, base = live_page(browser, server, "#T-001-1")
        sync.expect(page.locator("details.why summary")).to_have_text("What the reviewer found", timeout=10_000)
        assert "of the change: 1 finding" in page.inner_text("body")
        assert not [url for url in asked if url.endswith("/review")]
        page.locator("details.why summary").click()
        sync.expect(page.locator(".whytext")).to_contain_text("thing.py:1 (said twice, low risk): Said twice", timeout=10_000)
        assert page.evaluate("window.__ran") is None and page.locator(".whytext img, .whytext script").count() == 0
        assert [url for url in asked if url.endswith("/review")] == [f"{base}runs/T-001-1/review"]
    finally:
        server.shutdown()
        server.server_close()


def a_gate_run(forge, more):
    """A gate lane's run whose tests all passed in cycle 1, then CI: `more` is the events after the pipeline began."""
    from airlock_engine import graph as graphs
    nodes = graphs.parse([
        {"stage": "prepare"},
        {"loop": "build", "max": "iterations", "until": {"pipeline": "passed"}, "body": [
            {"stage": "implement"}, {"stage": "filter", "repeat_on": ["not_passed"]}, {"stage": "pipeline"}]},
        {"choice": "build", "converged": [{"stage": "deliver"}], "exhausted": [{"fail": "out_of_attempts"}]},
    ])
    run = Run(run_id="T-001-1", ticket="T-001", lane="gate", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [
        Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"iterations": 4}}),
        Event(2, "2026-12-11T10:01:00+00:00", "stage_started", {"stage": "implement", "iteration": 1}),
        Event(3, "2026-12-11T10:05:00+00:00", "stage_finished", {"stage": "implement", "iteration": 1,
                                                                 "signal": "done"}),
        Event(4, "2026-12-11T10:06:00+00:00", "stage_finished", {
            "stage": "filter", "iteration": 1, "signal": "passed",
            "output": {"verdicts": [{"id": "AC-01", "verdict": "met", "failing": 0, "checks": 3}], "failing_all": 0}}),
        Event(5, "2026-12-11T10:06:01+00:00", "stage_started", {"stage": "pipeline", "iteration": 1}),
    ]
    for n, (kind, body) in enumerate(more):
        events.append(Event(6 + n, f"2026-12-11T10:{7 + n:02d}:00+00:00", kind, {"iteration": 1, **body}))
    sources = view.Sources(vouched=lambda url: url.startswith(("https://gitlab.com/g/p/-/pipelines/",
                                                               "https://github.com/o/r/actions/runs/")))
    return view.export(run, events, title="gate", body="", forge=forge, graph=nodes, sources=sources)


def ci(page):
    page.locator(".steps button").last.click()
    return page.inner_text(".ci")


def test_a_gitlab_pipeline_shows_its_number_its_state_for_how_long_and_a_link_while_it_runs(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_gate_run("gitlab", [
        ("pipeline_started", {"pipeline": 9, "url": "https://gitlab.com/g/p/-/pipelines/9"}),
        ("pipeline_state", {"pipeline": 9, "state": "queued"}),
        ("pipeline_state", {"pipeline": 9, "state": "running"})]))
    panel = ci(page)
    assert "gitlab pipeline" in panel.lower() and "Pipeline #9" in panel and re.search(r"running since \d\d:\d\d:\d\d", panel)
    assert page.get_attribute(".ci a", "href") == "https://gitlab.com/g/p/-/pipelines/9"
    assert "#?" not in page.inner_text("main") and "CI running" in page.inner_text(".chart")
    assert asked == [own]


def test_github_workflow_runs_show_by_name_in_github_s_words_with_the_failed_step_when_red(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_gate_run("github", [
        ("pipeline_started", {"run": 11, "workflow": "lint", "url": "https://github.com/o/r/actions/runs/11"}),
        ("pipeline_state", {"run": 11, "state": "queued"}),
        ("pipeline_state", {"run": 11, "state": "running"}),
        ("pipeline_state", {"run": 11, "state": "failed"}),
        ("stage_finished", {"stage": "pipeline", "signal": "failed", "output": {
            "runs": [11], "urls": ["https://github.com/o/r/actions/runs/11"],
            "red": ["https://github.com/o/r/actions/runs/11"], "state": "failed",
            "jobs": [{"name": "ruff", "stage": "lint", "step": "Run ruff check", "log": "x"}]}})]))
    panel = ci(page)
    assert "github actions" in panel.lower() and "lint · run 11" in panel and "failed after 3 min 00 s" in panel
    assert "lint › ruff › step: Run ruff check" in panel and "pipeline" not in panel.lower()
    assert "Pipeline" not in " ".join(page.locator(".steps button").all_inner_texts())
    assert page.get_attribute(".ci a", "href") == "https://github.com/o/r/actions/runs/11"
    assert any("Workflow runs red" in each for each in page.locator(".steps button").all_inner_texts())
    assert "CI red" in page.inner_text(".chart")
    assert asked == [own]


def test_before_github_lists_any_run_the_panel_says_what_it_is_waiting_for(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_gate_run("github", []))
    assert "Waiting for the push's workflow runs to show up" in ci(page)
    assert asked == [own]


MARKDOWN = """# Quote one parcel

The quote is **in pence** and `int`, see [the spec](https://example.invalid/spec) or <https://example.invalid/x>.
A [bad link](javascript:window.__ran=3) stays text, and so does <b onclick="window.__ran=4">raw HTML</b>.

- first
- second
  - nested, _with emphasis_

1. one
2. two

| weight | price |
|---|---|
| 1 kg | 350 |

```
<script>window.__ran=5</script>
```
"""


def test_the_ticket_and_the_summary_are_shown_as_markdown_made_only_of_safe_elements(browser, tmp_path):
    made = an_export()
    made["run"]["body"] = MARKDOWN
    for each in made["items"]:
        if each["kind"] == "summary":
            each["text"] = "**Done.** Added `quote()`."
    page, asked, own = opened(browser, tmp_path, made)
    page.locator(".steps button").last.click()
    page.get_by_role("button", name="Ticket text").click()
    fold = page.locator(".fold .md")
    assert fold.locator("h3").inner_text() == "Quote one parcel"
    assert fold.locator("strong").first.inner_text() == "in pence" and fold.locator("code").first.inner_text() == "int"
    assert [fold.locator("a").nth(n).get_attribute("href") for n in range(fold.locator("a").count())] == [
        "https://example.invalid/spec", "https://example.invalid/x"]
    assert "bad link" in fold.inner_text() and '<b onclick="window.__ran=4">raw HTML</b>' in fold.inner_text()
    assert fold.locator("ul > li").count() == 3 and fold.locator("ul ul em").inner_text() == "with emphasis"
    assert fold.locator("ol > li").count() == 2 and fold.locator("td").all_inner_texts() == ["1 kg", "350"]
    assert fold.locator("pre code").inner_text() == "<script>window.__ran=5</script>"
    assert fold.locator("b, script, img").count() == 0
    page.get_by_role("button", name="Worker's summary").click()
    assert page.locator(".fold .md strong").inner_text() == "Done." and page.locator(".fold .md code").inner_text() == "quote()"
    assert page.evaluate("window.__ran") is None
    assert asked == [own]


def test_live_a_running_pipeline_s_time_keeps_counting_between_the_forge_s_answers(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    run = Writing(project)
    run.add("stage_finished", {"stage": "filter", "iteration": 1, "signal": "passed",
                               "output": {"verdicts": [{"id": "AC-01", "verdict": "met"}]}})
    run.add("stage_started", {"stage": "pipeline", "iteration": 1})
    run.add("pipeline_started", {"iteration": 1, "commit": "c", "pipeline": 9})
    run.add("pipeline_state", {"iteration": 1, "commit": "c", "pipeline": 9, "state": "running"})
    page, asked, base = live_page(browser, served, "#" + run.run_id)
    sync.expect(page.locator(".ci")).to_contain_text("running for", timeout=10_000)
    before = page.inner_text(".ci .tick")
    page.wait_for_timeout(2_200)
    assert page.inner_text(".ci .tick") != before
    assert all(url.startswith(base) for url in asked)


def a_run_whose_attempt_saboteurs_tried():
    run = Run(run_id="T-002-1", ticket="T-002", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [
        Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"ticket_usd": 2}}),
        Event(2, "2026-12-11T10:00:01+00:00", "stubs_record", {"proved": ["AC-01"]}),
        Event(3, "2026-12-11T10:00:02+00:00", "stage_finished", {"stage": "intake", "iteration": 0, "signal": "accepted",
                                                                 "output": {"gate": ["AC-01", "AC-02"], "own": ["AC-02"],
                                                                            "carried": ["AC-01"]}}),
        Event(4, "2026-12-11T10:06:00+00:00", "stage_finished", {"stage": "filter", "iteration": 1, "signal": "passed",
                                                                 "output": {"verdicts": [
                                                                     {"id": "AC-01", "verdict": "met", "failing": 0, "checks": 3},
                                                                     {"id": "AC-02", "verdict": "met", "failing": 0, "checks": 4}],
                                                                     "failing_all": 0}}),
        Event(5, "2026-12-11T10:06:05+00:00", "stage_started", {"stage": "sabotage", "iteration": 1}),
        Event(6, "2026-12-11T10:06:06+00:00", "sandbox_started", {"name": "s-1", "role": "saboteur"}),
        Event(7, "2026-12-11T10:08:00+00:00", "stage_finished", {"stage": "sabotage", "iteration": 1, "signal": "done",
                                                                 "output": {"tried": [
                                                                     {"id": "AC-01", "result": "caught", "failing": 2, "checks": 3},
                                                                     {"id": "AC-02", "result": "escaped", "failing": 0, "checks": 4}]}}),
        Event(8, "2026-12-11T10:08:10+00:00", "graph_result", {"result": "passed", "code": ""}),
    ]
    return view.export(run, events, title="t", body="", forge="local", graph=None, sources=view.Sources())


def test_a_saboteur_s_tries_show_caught_and_escaped_and_the_criteria_the_stubs_did_not_prove(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_run_whose_attempt_saboteurs_tried())
    page.locator(".steps button").last.click()
    shown = page.inner_text("main")
    assert "caught" in shown and "ESCAPED" in shown and "Not proved by stubs: AC-02" in shown
    assert asked == [own]


def test_the_key_says_what_each_name_means_once_it_is_opened(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_run_whose_attempt_saboteurs_tried())
    key = page.locator("details.key").first
    assert not key.get_attribute("open")
    key.locator("summary").click()
    words = key.inner_text()
    for name in ("ticket", "agreement", "pool", "judge", "stubs", "verdict", "reader", "checker", "sample",
                 "second look", "explainer", "carried", "saboteur", "proved by stubs"):
        assert name in words, name
    assert "Escaped: they did not, so a test is weak." in words


def a_pool_that_split_once_and_looked_again():
    run = Run(run_id="pool-1", ticket="pool", lane="agree", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [
        Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "agree": {"readers": ["m-1", "m-2"]}}),
        Event(2, "2026-12-11T10:00:05+00:00", "stage_finished", {"stage": "recheck-1", "iteration": 1, "signal": "touched",
                                                                 "output": {"chunk": "chunk-01", "cases": 40, "touched": 3,
                                                                            "carried": 37}}),
        Event(3, "2026-12-11T10:05:00+00:00", "stage_finished", {"stage": "compare", "iteration": 1, "signal": "split",
                                                                 "output": {"cases": 80, "disagreed": 1, "undecided": 0,
                                                                            "sampled": 4, "differed": 0, "relooked": 3,
                                                                            "split_again": 1, "chunks": {
                                                                     "chunk-01": {"signal": "agreed", "cases": 40, "disagreed": 0, "undecided": 0},
                                                                     "chunk-02": {"signal": "split", "cases": 40, "disagreed": 1,
                                                                                  "undecided": 0, "relooked": 3, "split_again": 1}}}}),
    ]
    return view.export(run, events, title=None, body=None, forge=None, graph=None, sources=view.Sources(),
                       agreement=True)


def test_a_pool_shows_each_chunk_its_checker_its_sample_and_its_second_look(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_pool_that_split_once_and_looked_again())
    page.locator(".steps button").last.click()
    shown = page.inner_text("main")
    assert "Each chunk in this pool" in shown and "chunk-01" in shown and "chunk-02" in shown
    assert "second look" in shown and "3 cases split; on a second look 2 agreed and 1 split again" in shown
    assert "recheck-1" in shown and asked == [own]


def a_pool_with_two_checkers():
    """The graph as declared has one `recheck`; the run had a checker for each of its two chunks, the second first."""
    run = Run(run_id="pool-2", ticket="pool", lane="agree", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "agree": {"readers": ["m-1", "m-2"]}})]

    def add(kind, stage, iteration, **more):
        seq = len(events) + 1
        events.append(Event(seq, f"2026-12-11T10:{seq:02d}:00+00:00", kind, {"stage": stage, "iteration": iteration, **more}))
    for stage in ("recheck-2", "recheck-1"):
        add("stage_started", stage, 0)
    for number in (1, 2):
        add("stage_finished", f"recheck-{number}", 0, signal="touched",
            output={"chunk": f"chunk-0{number}", "cases": 5, "touched": 1, "carried": 4})
    for stage in ("read-1", "read-2", "compare"):
        add("stage_started", stage, 1)
        add("stage_finished", stage, 1, signal="agreed" if stage == "compare" else "done", output={"cases": 2})
    from airlock_engine import agreement
    return view.export(run, events, title=None, body=None, forge=None, graph=agreement.graph(2, False, True, True),
                       sources=view.Sources(), agreement=True)


def test_a_pool_s_checkers_stand_first_on_the_path_in_place_of_the_one_the_graph_names(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, a_pool_with_two_checkers())
    page.locator(".steps button").last.click()
    boxes = page.locator(".path .box")
    assert boxes.all_inner_texts()[:3] == ["recheck-1", "recheck-2", "read-1"]
    assert "recheck" not in boxes.all_inner_texts()
    assert "done" in boxes.nth(0).get_attribute("class") and "done" in boxes.nth(1).get_attribute("class")


def test_the_words_in_the_criteria_column_stay_inside_their_boxes_on_a_narrow_window(browser, tmp_path):
    carried = an_export()
    for item in carried["items"]:
        for verdict in item.get("verdicts") or []:
            verdict["carried"] = True
    for made, words in ((carried, "from earlier work"), (a_pool_with_two_checkers(), "1 read again, 4 carried")):
        page, _, _ = opened(browser, tmp_path, made)
        page.locator(".steps button").last.click()
        assert words in page.inner_text(".split .card")
        for width in (920, 1200, 1600):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("""() => [...document.querySelectorAll('.crit')].filter((box) => {
                const edge = box.getBoundingClientRect().right;
                return [...box.children].some((each) => {
                    const words = document.createRange();
                    words.selectNodeContents(each);
                    return words.getBoundingClientRect().right > edge;
                });
            }).map((box) => box.innerText)""") == [], (words, width)


def test_the_first_screen_puts_judge_stubs_and_verdict_runs_under_checks_after_the_work(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    Writing(project).finish()
    ledger = Ledger(project / ".airlock" / "ledger.db")
    judged = ledger.new_run("judge", "toy", "sha256:00")
    ledger.add(judged, "run_started", {"ticket": "judge", "lane": "toy", "resumed": False})
    ledger.add(judged, "graph_result", {"result": "passed", "code": ""})
    ledger.close()
    page, asked, base = live_page(browser, served)
    sync.expect(page.locator(".runrow")).to_have_count(2, timeout=10_000)
    listed = page.inner_text("main")
    assert listed.index("T-001-1") < listed.index("Checks: judge, stubs and verdict runs") < listed.index("judge-1")
    assert "What the names mean" in listed


def many_runs(project, tickets, each):
    """A lane with many tickets, each run a few times, as a long project has, written straight to the ledger."""
    ledger = Ledger(project / ".airlock" / "ledger.db")
    for n in range(tickets):
        for attempt in range(each):
            run_id = ledger.new_run(f"T-{n + 1:03d}", "toy", "sha256:00")
            ledger.add(run_id, "run_started", {"ticket": f"T-{n + 1:03d}", "lane": "toy", "resumed": False})
            ledger.add(run_id, "graph_result", {"result": "passed" if attempt == each - 1 and n % 5 else "failed",
                                                "code": "graph", "fail": "attempts_exhausted"})
            ledger.add(run_id, "run_closed", {})
    ledger.close()


def test_a_long_lane_shows_one_row_a_ticket_the_newest_ten_first_and_all_on_asking(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    many_runs(project, 25, 3)
    page, asked, base = live_page(browser, served)
    sync.expect(page.locator(".runrow")).to_have_count(10, timeout=10_000)
    listed = page.inner_text("main")
    assert "25 tickets (latest run: 20 passed, 5 failed) · 75 runs" in listed
    page.get_by_role("button", name="Show all 25 tickets").click()
    sync.expect(page.locator(".runrow")).to_have_count(25, timeout=10_000)
    assert all(url.startswith(base) for url in asked)


def test_finding_and_the_state_filter_narrow_the_list_and_survive_its_refresh(browser, project, served):
    sync = pytest.importorskip("playwright.sync_api")
    many_runs(project, 25, 3)
    page, asked, base = live_page(browser, served)
    sync.expect(page.locator(".runrow")).to_have_count(10, timeout=10_000)
    page.get_by_role("button", name="Latest run failed or stopped").click()
    sync.expect(page.locator(".runrow")).to_have_count(5, timeout=10_000)   # T-005, T-010 ...: their latest run failed
    assert "passed" not in " ".join(page.locator(".runrow").all_inner_texts())
    page.get_by_role("button", name="All", exact=True).click()
    page.get_by_label("Find a run").fill("T-007")
    sync.expect(page.locator(".runrow")).to_have_count(1, timeout=10_000)
    page.wait_for_timeout(5_500)   # the list refreshes every five seconds
    assert page.locator(".runrow").count() == 1 and page.get_by_label("Find a run").input_value() == "T-007"


def a_sabotaged_run(result: str):
    """A ticket lane with sabotage set, whose attempt met its gate in cycle 1: passed, or stopped at sabotage."""
    from airlock_engine import graph as graphs
    from airlock_engine.graph import StageNode
    nodes = graphs.parse([
        {"stage": "prepare"},
        {"loop": "build", "max": "iterations", "until": {"filter": "passed"}, "body": [
            {"stage": "implement"}, {"stage": "filter"}]},
        {"choice": "build", "converged": [{"stage": "deliver"}], "exhausted": [{"fail": "attempts_exhausted"}]},
    ])
    nodes = (*nodes[:2], type(nodes[2])(nodes[2].loop, (StageNode("sabotage"), *nodes[2].converged),
                                        nodes[2].exhausted))
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    events = [
        Event(1, "2026-12-11T10:00:00+00:00", "run_started", {"resumed": False, "budgets": {"iterations": 4}}),
        Event(2, "2026-12-11T10:01:00+00:00", "stage_started", {"stage": "implement", "iteration": 1}),
        Event(3, "2026-12-11T10:05:00+00:00", "stage_finished", {"stage": "implement", "iteration": 1,
                                                                 "signal": "done"}),
        Event(4, "2026-12-11T10:06:00+00:00", "stage_finished", {
            "stage": "filter", "iteration": 1, "signal": "passed",
            "output": {"verdicts": [{"id": "AC-01", "verdict": "met", "failing": 0, "checks": 3}], "failing_all": 0}}),
        Event(5, "2026-12-11T10:06:01+00:00", "stage_started", {"stage": "sabotage", "iteration": 0}),
        Event(6, "2026-12-11T10:07:00+00:00", "stage_finished", {"stage": "sabotage", "iteration": 0,
                                                                 "signal": "done"}),
    ]
    if result == "passed":
        events += [Event(7, "2026-12-11T10:07:01+00:00", "stage_started", {"stage": "deliver", "iteration": 0}),
                   Event(8, "2026-12-11T10:07:10+00:00", "stage_finished", {"stage": "deliver", "iteration": 0,
                                                                            "signal": "delivered"}),
                   Event(9, "2026-12-11T10:07:20+00:00", "graph_result", {"result": "passed", "code": ""})]
    else:
        events += [Event(7, "2026-12-11T10:07:20+00:00", "graph_result",
                         {"result": "failed", "code": "graph", "fail": "attempts_exhausted"})]
    return view.export(run, events, title="sabotaged", body="", forge="local", graph=nodes, sources=view.Sources())


def test_the_path_has_a_sabotage_box_and_once_ended_shows_only_the_way_the_run_went(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, a_sabotaged_run("passed"))
    page.locator(".steps button").last.click()
    boxes = page.locator(".path .box").all_inner_texts()
    assert boxes.index("sabotage") < boxes.index("deliver") and not any(each.startswith("stop") for each in boxes)
    page, _, _ = opened(browser, tmp_path, a_sabotaged_run("failed"))
    page.locator(".steps button").last.click()
    boxes = page.locator(".path .box").all_inner_texts()
    assert "stop: attempts exhausted" in boxes and "deliver" not in boxes and "sabotage" in boxes


def test_a_broken_chain_puts_a_banner_on_the_list_of_runs_and_on_the_run(browser, project, served, tmp_path):
    sync = pytest.importorskip("playwright.sync_api")
    run = Writing(project)
    run.finish()
    run.ledger._db.execute("UPDATE events SET kind = 'other' WHERE seq = 2")
    page, _, _ = live_page(browser, served)
    sync.expect(page.locator(".banner.broken")).to_contain_text(f"event 2 of {run.run_id} was changed", timeout=10_000)
    page, _, _ = live_page(browser, served, f"#{run.run_id}")
    sync.expect(page.locator(".banner.broken")).to_contain_text("its hash chain is broken", timeout=10_000)
    page, _, _ = opened(browser, tmp_path, an_export(ledger={"intact": True, "links": 3, "head": "sha256:0"}))
    assert page.locator(".banner").count() == 0


def a_lane_s_graph():
    from airlock_engine.graph import Choice, Fail, Loop, StageNode
    return (StageNode("intake"), StageNode("prepare"),
            Loop("repair", 6, tuple(StageNode(each) for each in ("implement", "collect", "validate", "filter", "pipeline")),
                 ("pipeline", "passed")),
            Choice("repair", (StageNode("deliver"),), (StageNode("hand_back"), Fail("attempts_exhausted"))))


def a_run_on_its_second_attempt(*more):
    """One attempt that did not pass, then whatever `more` says happened, each a kind and its body."""
    events = []

    def add(kind, body):
        seq = len(events) + 1
        events.append(Event(seq, f"2026-12-11T10:{seq:02d}:00+00:00", kind, body))

    def stage(name, iteration, signal, *, cost=0.0, **output):
        add("stage_started", {"stage": name, "iteration": iteration})
        add("stage_finished", {"stage": name, "iteration": iteration, "signal": signal, "cost_usd": cost, "duration_s": 60,
                               "output": output})
    add("run_started", {"resumed": False, "budgets": {"ticket_usd": 2, "hard_usd": 3, "cap": "meter", "iterations": 6,
                                                      "stage_minutes": 30, "pipeline_minutes": 10}})
    stage("intake", 0, "accepted")
    stage("prepare", 0, "ready")
    stage("implement", 1, "done", cost=0.4)
    stage("collect", 1, "collected")
    stage("validate", 1, "validated")
    stage("filter", 1, "not_passed", verdicts=[
        {"id": "AC-01", "verdict": "met", "failing": 0, "checks": 3},
        {"id": "AC-02", "verdict": "not_met", "failing": 2, "checks": 5}], failing_all=2)
    for kind, body in more:
        add(kind, body)
    run = Run(run_id="T-001-1", ticket="T-001", lane="toy", graph_hash="x", created_at="2026-12-11T10:00:00+00:00")
    return view.export(run, events, title="A made-up ticket", body="b", forge="github", graph=a_lane_s_graph(),
                       sources=view.Sources())


AT_WORK = (("stage_started", {"stage": "implement", "iteration": 2}), ("sandbox_started", {"role": "worker"}))


def to_the_end(page):
    page.locator("input[type=range]").evaluate(
        "each => { each.value = each.max; each.dispatchEvent(new Event('input')); }")


def states(page):
    return dict(page.locator(".stage[data-stage]").evaluate_all(
        "all => all.map(each => [each.dataset.stage, each.querySelector('.state').textContent])"))


def test_the_page_opens_on_the_factory_which_says_what_is_done_what_is_happening_and_what_is_to_come(browser, tmp_path):
    page, asked, own = opened(browser, tmp_path, a_run_on_its_second_attempt(*AT_WORK), view="factory")
    to_the_end(page)
    said = states(page)
    assert said["intake"] == said["prepare"] == "Done" and said["implement"] == "Happening now"
    assert said["validate"] == said["filter"] == "To do again" and said["deliver"] == "Still to come"
    assert "Write the code" in page.inner_text(".side") and "Attempt 2 of at most 6" in page.inner_text(".side")
    assert asked == [own]


def test_the_sandbox_at_work_is_the_one_lit_and_only_the_test_sandbox_shows_the_hidden_tests(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, a_run_on_its_second_attempt(*AT_WORK), view="factory")
    to_the_end(page)
    assert page.locator(".room.on h4").all_inner_texts() == ["Worker's sandbox a model"]
    assert page.locator(".room:has(.vault) h4").all_inner_texts() == ["Test sandbox no model, no network"]


def test_the_cost_grows_as_the_run_is_played(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, a_run_on_its_second_attempt(*AT_WORK), view="factory")
    assert page.inner_text(".side .cost") == "$0.00"
    to_the_end(page)
    assert page.inner_text(".side .cost") == "$0.40" and "spent of $2.00 at most" in page.inner_text(".side")


def test_the_other_way_out_is_not_needed_once_the_work_is_handed_back(browser, tmp_path):
    made = a_run_on_its_second_attempt(
        ("stage_started", {"stage": "hand_back", "iteration": 0}),
        ("stage_finished", {"stage": "hand_back", "iteration": 0, "signal": "handed_back"}),
        ("graph_result", {"result": "failed", "code": "graph", "fail": "attempts_exhausted"}))
    page, _, _ = opened(browser, tmp_path, made, view="factory")
    to_the_end(page)
    assert states(page)["deliver"] == "Not needed"
    assert "Finished: it did not pass" in page.inner_text(".side")


def test_a_pool_shows_how_many_questions_are_carried_over_and_how_many_are_answered(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, a_pool_with_two_checkers(), view="factory")
    to_the_end(page)
    assert "10 older questions checked: 8 carried over, 2 to answer again" in page.inner_text("[data-stage=recheck]")
    assert "8 carried over from before" in page.inner_text(".cases") and "10 questions" in page.inner_text(".cases")
    assert page.locator("[data-stage=read] .room").count() == 2


def test_the_limits_view_draws_the_money_against_its_limits_and_counts_the_attempts(browser, tmp_path):
    made = a_run_on_its_second_attempt(("allowed", {"usd": 2.5, "from_usd": 2.0, "by": "someone"}), *AT_WORK)
    page, asked, own = opened(browser, tmp_path, made, view="factory")
    to_the_end(page)
    page.get_by_role("button", name="Limits", exact=True).click()
    drawn = page.text_content(".limits svg")
    assert "$2.50: it is stopped here (raised from $2.00)" in drawn and "$3.00: the meter refuses every call" in drawn
    said = page.inner_text(".limits")
    assert "the owner allowed it more, from $2.00 to $2.50" in said and "2 of 6 used" in said
    assert "1 min of 30 min" in said and "waiting for ci" in said.lower()
    assert page.locator(".attempts span.n, .attempts span.y").count() == 1
    assert asked == [own]


def test_the_views_keep_the_moment_of_the_run_that_was_on_screen(browser, tmp_path):
    page, _, _ = opened(browser, tmp_path, a_run_on_its_second_attempt(*AT_WORK), view="factory")
    to_the_end(page)
    page.get_by_role("button", name="Details", exact=True).click()
    assert page.locator(".steps").count() == 1
    page.get_by_role("button", name="Factory view", exact=True).click()
    assert states(page)["implement"] == "Happening now"


@pytest.mark.parametrize("width", [360, 1280])
def test_nothing_in_the_factory_or_the_limits_runs_off_the_side(browser, tmp_path, width):
    for number, made in enumerate((a_run_on_its_second_attempt(*AT_WORK), a_pool_with_two_checkers())):
        folder = tmp_path / str(number)
        folder.mkdir()
        page, _, _ = opened(browser, folder, made, view="factory")
        page.set_viewport_size({"width": width, "height": 800})
        to_the_end(page)
        for name in ("Factory view", "Limits"):
            page.get_by_role("button", name=name, exact=True).click()
            assert page.evaluate("document.documentElement.scrollWidth") <= width, name


def test_live_the_cost_of_a_worker_at_work_grows_before_its_stage_ends(browser, project, served, monkeypatch):
    sync = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(serve.Site, "_metered", lambda self: (None, {"usd": 30.5, "limit_usd": 100.0}))
    run = Writing(project)
    run.implement(1)
    page, asked, base = live_page(browser, served, view="factory")
    page.locator(".runrow").first.click()
    sync.expect(page.locator("[data-stage=implement] .state")).to_have_text("Happening now", timeout=10_000)
    assert page.get_by_role("button", name="Play").count() == 0
    run.add("model_call", {"stage": "implement", "iteration": 1, "session": "s-1", "model": "claude-sonnet-5-5",
                           "input": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 100_000})
    sync.expect(page.locator(".side .cost")).to_have_text(re.compile(r"about \$0\.[1-9]"), timeout=10_000)
    page.get_by_role("button", name="Limits", exact=True).click()
    sync.expect(page.locator(".limits")).to_contain_text("$30.50 of $100.00", timeout=10_000)
    run.finish()
    page.get_by_role("button", name="Factory view", exact=True).click()
    sync.expect(page.locator(".side .cost")).to_have_text("$0.30", timeout=10_000)
    assert all(url.startswith(base) for url in asked)
