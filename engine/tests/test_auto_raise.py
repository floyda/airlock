"""What tells and does not stop: a lane's auto_raise, the caps of a stage that go up with it, and the meter asked once more
before a stop (airlock-lab design note 2026-12-31-airlock-keep-work-over-budget-design.md, parts 4b and 6)."""

import json

import pytest

from airlock_engine import checks, control, forge, lanes, prices, view, watch
from airlock_engine.context import Services
from airlock_engine.ledger import Event
from engine_helpers import FakeMeter, FakeSandboxes, commits, finds
from test_control import HALF, MET, pull_requests, services
from test_feedback import HANDING
from test_keep_work import OVER, bodies, log, overspends, resume, stages, ticket_lane
from test_metered_count import call
from test_quality_review import text_of
from test_side_by_side import PRICED, spending

REVIEW = "{review: {model: test-model, usd: 0.50}}"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture
def lane(project):
    (project / "lanes.yaml").write_text(HANDING.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, hard_usd: 6.00, auto_raise: true,"))
    return project / "lanes.yaml"


def without(lane):
    lane.write_text(lane.read_text().replace(" auto_raise: true,", ""))


def metered(lane):
    lane.write_text(lane.read_text().replace("auto_raise: true,", "auto_raise: true, cap: meter,"))


def start(lane, box, meter=None):
    return control.start(lane, "toy", services=Services(sandboxes=box, forge=forge.Local(sleep=lambda s: None), meter=meter))


def spends(act, *usd):
    """A round that does its work and prints calls of these prices on the way."""
    def made(repo, command):
        said, ran = act(repo, command)
        return [said[0], *map(spending, usd), *said[1:]], ran
    return made


# The run's own limit.

def test_with_auto_raise_a_worker_that_passes_the_expected_cost_goes_on_and_the_owner_is_told_once(lane, box):
    box.rounds += [spends(commits("a.txt"), 1.0, 0.7, 0.6, 1.0)]
    box.cards += [MET]
    assert start(lane, box) == ("T-001-1", "passed", "")
    assert bodies(lane, "allowed") == [{"usd": 6.0, "by": "auto_raise", "from_usd": 2.0}]
    (said,) = bodies(lane, "limit_near")
    assert 1.6 <= said["spent_usd"] < 2.0 and said["raised"] is True
    assert (said["limit_usd"], said["most_usd"], said["cases_left"]) == (2.0, 6.0, None)


def test_the_raise_is_in_the_pull_request_the_report_and_the_live_view(lane, box):
    box.rounds += [spends(commits("a.txt"), 2.5)]
    box.cards += [MET]
    start(lane, box)
    assert "It came near the $2.00 expected and went on, with a limit of $6.00." in pull_requests(lane.parent)[0]["body"]
    assert "Its limit was raised by the lane's auto_raise, to $6.00." in text_of(lane.parent)
    line = watch.event_line(Event(3, "2026-12-31T08:00:00+00:00", "limit_near", bodies(lane, "limit_near")[0]))
    assert line.endswith("spent of the $2.00 expected; it goes on, up to $6.00")


def test_nothing_passes_hard_usd_and_there_the_work_is_kept(lane, box):
    box.rounds += [overspends(commits("a.txt"), usd=6.2, b__txt="half")]
    box.cards += [HALF]
    assert start(lane, box) == ("T-001-1", "failed", OVER)
    assert [each[0] for each in log(lane)] == ["add a.txt", "Unfinished work"]
    assert len(bodies(lane, "limit_near")) == 1
    assert "raise `hard_usd` in the lane file" in pull_requests(lane.parent)[0]["body"]


def test_the_attempts_of_a_ticket_go_on_past_the_expected_cost_too(lane, box):
    box.rounds += [commits("a.txt", "1", cost=1.9), commits("a.txt", "2", message="m-2", cost=1.9), commits("a.txt", "3", message="m-3")]
    box.cards += [HALF, HALF, MET]
    assert start(lane, box)[1:] == ("passed", "") and len(bodies(lane, "limit_near")) == 1


def test_without_auto_raise_a_ticket_gets_the_notice_and_stops_at_its_limit_with_its_work_kept(lane, box):
    without(lane)
    box.rounds += [spends(overspends(commits("a.txt"), usd=0.5), 1.7)]
    box.cards += [HALF]
    assert start(lane, box) == ("T-001-1", "failed", OVER)
    (said,) = bodies(lane, "limit_near")
    assert "raised" not in said and said["limit_usd"] == 2.0 and bodies(lane, "allowed") == []
    assert [each[0] for each in log(lane)] == ["add a.txt"]


def test_allow_gives_a_ticket_at_work_more_and_its_worker_uses_it(lane, box):
    without(lane)

    def act(repo, command):
        said, ran = commits("a.txt")(repo, command)

        def lines():
            yield said[0]
            yield spending(1.7)
            assert control.allow(lane, "T-001-1", 4.0) == (2.0, 4.0)
            yield spending(1.0)
            yield from said[1:]
        return lines(), ran
    box.rounds += [act]
    box.cards += [MET]
    assert start(lane, box)[1:] == ("passed", "") and bodies(lane, "allowed") == [{"usd": 4.0}]


def test_a_limit_of_the_owner_s_own_holds_and_auto_raise_goes_no_further(lane, box):
    box.rounds += [overspends(commits("a.txt"), usd=6.2)]
    box.cards += [HALF]
    start(lane, box)
    lane.write_text(lane.read_text().replace("hard_usd: 6.00", "hard_usd: 20.00"))
    box.rounds += [overspends(commits("b.txt"), usd=3.0)]
    box.cards += [HALF]
    assert resume(lane, box, usd=8.0) == ("failed", OVER)
    assert [each["usd"] for each in bodies(lane, "allowed")] == [6.0, 8.0]


def test_the_notification_says_that_the_limit_was_raised_and_gives_nothing_to_paste():
    facts = view.RunFacts("T-001-1", "T-001", "toy", "Write the thing")
    body = {"spent_usd": 1.7, "limit_usd": 2.0, "most_usd": 6.0, "cases_left": None}
    asks, tells = (view.limit_near(facts, event, [event]) for event in (
        Event(4, "2026-12-31T08:00:00+00:00", "limit_near", each) for each in (body, body | {"raised": True})))
    assert (asks["raised"], asks["allow"]) == (False, "airlock allow T-001-1 --usd N")
    assert (tells["raised"], tells["allow"]) == (True, None) and set(tells) == view.FIELDS["limit_near"]


def test_an_owner_told_of_a_raise_is_not_told_again_after_a_resume():
    told = Event(4, "2026-12-31T08:00:00+00:00", "limit_near", {"limit_usd": 2.0, "most_usd": 6.0, "raised": True})
    assert control.warned([told]) == 6.0


def test_check_notes_auto_raise_on_a_lane_with_an_api_key_and_not_on_a_subscription(lane):
    config = lanes.load(lane)
    kept = config.lanes["toy"]

    def noted(kind):
        key = lanes.Credential.model_construct(kind=kind, file=None)
        return checks._auto_raise_note("toy", kept.model_copy(update={"credential": key}))
    assert noted("subscription") == []
    (said,) = noted("api_key")
    assert "auto_raise is on and the credential is an API key" in said and "$6.00" in said


# A stage with a cap of its own.

def test_a_reviewer_s_cap_goes_up_near_its_end_and_the_review_is_not_cut_off(lane, box):
    ticket_lane(lane, quality=REVIEW)
    box.rounds += [commits("a.txt"), spends(finds(message="r-1"), 0.45, 0.45, 0.45)]
    box.cards += [MET]
    assert start(lane, box)[1:] == ("passed", "")
    assert bodies(lane, "cap_raised") == [{"stage": "review", "iteration": 1, "from_usd": 0.5, "usd": 2.5}]
    assert "reason" not in next(each["output"] for each in bodies(lane, "stage_finished") if each["stage"] == "review")
    assert "The review came near its $0.50 and went on, with a limit of $2.50." in pull_requests(lane.parent)[0]["body"]


def test_a_reviewer_is_stopped_at_five_times_its_cap(lane, box):
    ticket_lane(lane, quality=REVIEW)
    box.rounds += [commits("a.txt"), spends(finds(message="r-1"), 0.45, 2.10)]
    box.cards += [MET]
    start(lane, box)
    assert next(each["output"] for each in bodies(lane, "stage_finished") if each["stage"] == "review")["reason"] == "over_budget"


def test_a_cap_never_goes_up_past_what_the_ticket_has_left(lane, box):
    ticket_lane(lane, quality=REVIEW)
    box.rounds += [commits("a.txt", cost=5.0), spends(finds(message="r-1"), 0.45)]
    box.cards += [MET]
    start(lane, box)
    (said,) = bodies(lane, "cap_raised")
    assert said["usd"] == pytest.approx(1.0)


def test_a_cap_stays_where_it_is_without_auto_raise(lane, box):
    without(lane)
    ticket_lane(lane, quality=REVIEW)
    box.rounds += [commits("a.txt"), spends(finds(message="r-1"), 0.45, 0.45)]
    box.cards += [MET]
    start(lane, box)
    assert bodies(lane, "cap_raised") == []
    assert next(each["output"] for each in bodies(lane, "stage_finished") if each["stage"] == "review")["reason"] == "over_budget"


def test_a_saboteur_s_cap_goes_up_in_the_same_way(lane, box):
    ticket_lane(lane, sabotage="{model: test-model, usd: 0.40, sample: 1}")
    box.rounds += [commits("a.txt"), spends(commits("a.txt", "broken", message="s-1"), 0.35, 0.35)]
    box.cards += [MET, HALF]
    assert start(lane, box)[1:] == ("passed", "")
    assert bodies(lane, "cap_raised") == [{"stage": "sabotage", "iteration": 0, "from_usd": 0.4, "usd": 2.0}]
    done = next(each["output"] for each in bodies(lane, "stage_finished") if each["stage"] == "sabotage")
    assert done["void"] == 0


# The meter asked once more. No tick falls within these: they are 30 seconds apart.

def reviewing(meter, *calls, quiet=False):
    """A reviewer whose calls each cost (as the stream makes out, as the meter books them once the next one begins)."""
    def act(repo, command):
        said, ran = finds(message="r-1")(repo, command)

        def lines():
            meter.down = quiet
            for number, (seen, real) in enumerate(calls):
                yield call(number, seen)
                meter.usd += real
            meter.down = False
            yield from said
        return lines(), ran
    return act


def printed(number, usd):
    """A later line of a call: a piece of output long enough to be priced at this much."""
    line = json.loads(call(number, 0.0))
    line["message"]["content"] = [{"type": "text", "text": "x" * int(usd / prices.cost(PRICED, output=1) * prices.BYTES_PER_TOKEN)}]
    return json.dumps(line).encode() + b"\n"


@pytest.fixture
def reviewed(lane, box, monkeypatch):
    metered(lane)
    lane.write_text(lane.read_text().replace(" auto_raise: true,", ""))
    ticket_lane(lane, quality=REVIEW)
    box.rounds += [commits("a.txt")]
    box.cards += [MET]

    def go(meter):
        start(lane, box, meter)
        return next(each["output"] for each in bodies(lane, "stage_finished") if each["stage"] == "review").get("reason")
    return go


def test_a_session_whose_estimate_passes_its_limit_while_the_meter_s_figure_does_not_goes_on(reviewed, box):
    meter = FakeMeter()
    box.rounds += [reviewing(meter, (0.30, 0.05), (0.30, 0.05), (0.30, 0.05))]
    assert reviewed(meter) is None


def test_one_that_has_really_spent_its_limit_is_stopped(reviewed, box):
    meter = FakeMeter()
    box.rounds += [reviewing(meter, (0.30, 0.25), (0.30, 0.25), (0.30, 0.25))]
    assert reviewed(meter) == "over_budget"


def test_a_meter_that_does_not_answer_leaves_the_estimate_and_the_session_is_stopped(reviewed, box):
    meter = FakeMeter()
    box.rounds += [reviewing(meter, (0.30, 0.10), (0.30, 0.10), quiet=True)]
    assert reviewed(meter) == "over_budget"


def test_the_meter_is_asked_at_most_once_more_in_each_model_call(reviewed, box):
    """Its answer puts the ended call at $0.10; the open one's estimate then stands, and passes the limit on its own."""
    meter, asked = FakeMeter(), []

    def one_call_in_pieces(repo, command):
        said, ran = finds(message="r-1")(repo, command)

        def lines():
            yield call(1, 0.30)
            meter.usd = 0.10
            asked.append(meter.asked)
            yield call(2, 0.25)
            asked.append(meter.asked)
            for _ in range(2):
                yield printed(2, 0.07)
                asked.append(meter.asked)
            yield printed(2, 0.07)
            yield from said
        return lines(), ran
    box.rounds += [one_call_in_pieces]
    assert reviewed(meter) == "over_budget"
    assert [after - asked[0] for after in asked] == [0, 1, 1, 1]
