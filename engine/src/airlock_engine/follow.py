"""`airlock run` following a lane: after each run it waits, with no model, until the next piece of work may start, and
starts it (airlock-lab design note 2026-12-21-airlock-follow-design.md).

It waits for a passed run's pull request to be merged or closed, for the meter's day to turn, and for a usage limit to
pass. It ends at anything that needs a person. It never merges, and it changes nothing a worker is told: each run it
starts is one `airlock run` would have started.

A follower is not a run, so it is not in the ledger. Beside the ledger it keeps a lock (`follow-<lane>.lock`, held
while it lives), a small status file for the dashboard (`follow-<lane>.json`), and it reads `stop-follow-<lane>`, which
`airlock stop` writes, so the two need not share a terminal."""
from __future__ import annotations

import json
import os
import shlex
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import agreement, control, forge, lanes, view
from .context import Services
from .ledger import Ledger
from .meter import client as meter_client
from .stages import implement, write_cases
from .summary import summarise

LOOK_S = 60          # seconds between two looks at the forge, or at the meter
USAGE_S = 30 * 60    # seconds a usage limit is waited out before the run is tried again
USAGE_WAITS = 12     # such waits in a row before the follower ends
FORGE_LOOKS = 60     # looks in a row the forge may leave unanswered: a dropped connection is not the end
DAY_HOURS = 25       # the longest it waits for the meter's day to turn
STEP_S = 1.0         # how often a wait looks whether it was asked to stop
NOW, AFTER = "now", "after"   # what the stop file says

# The wall clock, not the monotonic one: on a Mac the monotonic clock stands still while the machine sleeps, and
# follow_hours are hours of the day. Looked up when used, so a test can stand in.
clock: Callable[[], float] = time.time
sleep: Callable[[float], None] = time.sleep


def _named(lane: str) -> str:
    """The lane's name as part of a file's name: a ticket lane's may hold any character."""
    return quote(lane, safe="")


def lock_name(lane: str) -> str:
    return f"follow-{_named(lane)}.lock"


def _status_file(home: Path, lane: str) -> Path:
    return home / f"follow-{_named(lane)}.json"


def _stop_file(home: Path, lane: str) -> Path:
    return home / f"stop-follow-{_named(lane)}"


def _home(config_path: Path) -> Path:
    """control.home without reading the lane file, which may be half edited when a follower is to be stopped."""
    return config_path.resolve().parent / ".airlock"


def _write(path: Path, text: str) -> None:
    """Whole or not at all: another process reads it at any moment."""
    made = path.with_name(f".{path.name}.{os.getpid()}")
    made.write_text(text, encoding="utf-8")
    os.replace(made, path)


def stop_line(config_path: Path, lane: str) -> str:
    return f"airlock stop --lanes {shlex.quote(str(config_path.resolve()))} --lane {shlex.quote(lane)}"


def follows(config: lanes.Config, lane: str) -> bool:
    """Whether the lane has a next piece of work to follow to: a joint lane has no tickets, and is run once."""
    return lane in config.lanes or lane in config.agree


def refuse_beside(config_path: Path, lane: str) -> None:
    """A lane being followed takes no other `airlock run`: the follower starts its runs, one at a time."""
    if control.is_locked(_home(config_path), lock_name(lane)):
        raise control.CannotStart("run_still_going", [
            f"lane {lane} is being followed by another `airlock run`; stop that one with "
            f"`{stop_line(config_path, lane)}`"])


def stop(config_path: Path, lane: str, *, now: bool = False) -> bool:
    """Ask the lane's follower to end. False when there is none; nothing is written then, so none that starts later
    is stopped by it."""
    home = _home(config_path)
    if not control.is_locked(home, lock_name(lane)):
        return False
    _write(_stop_file(home, lane), (NOW if now else AFTER) + "\n")
    return True


def seen(config: lanes.Config, lane: str) -> dict | None:
    """What the dashboard shows of the lane's follower, or None when no live one holds its lock."""
    home = control.home(config)
    if not control.is_locked(home, lock_name(lane)):
        return None
    try:
        said = json.loads(_status_file(home, lane).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        said = None   # just started
    return view.following(lane, said, stop_line(config.path, lane))


@dataclass(frozen=True)
class Ending:
    reason: str                   # one of view.FOLLOW_ENDS
    result: str | None            # the last run's result; None when none was made, or the next could not start
    problems: tuple[str, ...]     # what the owner is told of why, one line each


class _End(Exception):
    def __init__(self, reason: str, *problems: str, refused: bool = False) -> None:
        super().__init__(reason)
        self.reason, self.problems, self.refused = reason, problems, refused


@dataclass
class Shown:
    """How the terminal shows a run: `began` is given its id when it starts, `ended` once it is over."""
    began: Callable[[str], None]
    ended: Callable[[], None]


class Follower:
    """One lane's follower. `show(after)` gives the live view of the next run, from the event past `after` for one
    that is resumed; `said` prints a run's result; `say` a line of the follower's own; and `interrupt` ends the run
    in flight as SIGTERM does, for `airlock stop --now`."""

    def __init__(self, config_path: Path, lane: str, *, whole: bool = False, services: Services | None = None,
                 show: Callable[[int | None], Shown] = lambda after: Shown(lambda run_id: None, lambda: None),
                 said: Callable[[str, str, str], object] = lambda run_id, result, reason: None,
                 say: Callable[[str], None] = lambda line: None,
                 interrupt: Callable[[], None] = lambda: None) -> None:
        self.path, self.lane, self.whole, self.services = config_path, lane, whole, services
        self.show, self.said, self.say, self.interrupt = show, said, say, interrupt
        self.home = _home(config_path)
        self.run_id: str | None = None      # the last run made, or waited on
        self.result: str | None = None      # what the last run made ended as
        self.unfinished: str | None = None  # a run stopped part way, for the owner to resume
        self.began = False                  # a run was made or a wait begun: from here on, its end is told
        self.usage_waits = 0                # waits for a usage limit in a row
        self.unanswered = 0                 # looks in a row the forge did not answer
        self._gate = threading.Lock()       # held to change _running, and to interrupt what it says is running
        self._running = False
        self._interrupted = False

    # The whole of it.

    def run(self) -> Ending:
        config = lanes.load(self.path)
        control.made_home(config)
        try:
            with control.locked(self.home, lock_name(self.lane)):
                _stop_file(self.home, self.lane).unlink(missing_ok=True)   # one meant for an earlier follower
                try:
                    return self._followed()
                finally:
                    _stop_file(self.home, self.lane).unlink(missing_ok=True)
                    _status_file(self.home, self.lane).unlink(missing_ok=True)
        except control.Busy:
            exc = control.CannotStart("run_still_going", [
                f"lane {self.lane} is being followed by another `airlock run`; stop that one with "
                f"`{stop_line(self.path, self.lane)}`"])
            control._refused(self.path, "run", exc, {"lane": self.lane})
            raise exc from None

    def _followed(self) -> Ending:
        try:
            self._loop()
        except _End as end:
            self._tell("follow_ended", reason=end.reason)
            return Ending(end.reason, None if end.refused else self.result, end.problems + self._left_over(end.reason))
        except control.CannotStart:
            raise   # refused before it began, and told as run_refused: there was never a follower to end
        except (KeyboardInterrupt, SystemExit) as exc:
            left = self._left_over("asked_to_stop")
            self._tell("follow_ended", reason="asked_to_stop")
            # `airlock stop --now` ended the run in flight; or Ctrl-C came between runs, with nothing left part way.
            if self._interrupted or (isinstance(exc, KeyboardInterrupt) and not left):
                return Ending("asked_to_stop", self.result, left)
            raise
        except BaseException:
            self._tell("follow_ended", reason="stopped")
            raise
        raise AssertionError("a follower ends by saying why")

    def _left_over(self, reason: str) -> tuple[str, ...]:
        """How to carry on a run the owner's own stop left part way."""
        if (reason != "asked_to_stop" or self.unfinished is None
                or self._summary(self.unfinished).result in ("passed", "failed")):
            return ()
        return (f"{self.unfinished} was stopped part way; " + self._carry_on(self.unfinished),)

    def _carry_on(self, run_id: str) -> str:
        if self._agrees():
            return f"`airlock run --lane {shlex.quote(self.lane)}` reads its chunks again"
        return f"`airlock resume {run_id}` carries it on"

    def _agrees(self) -> bool:
        try:
            return self.lane in lanes.load(self.path).agree
        except lanes.LaneError:
            return False

    def _loop(self) -> None:
        while True:
            self._stop_asked()
            before = self._chunks()
            try:
                run_id, result, reason = self._start()
            except control.CannotStart as exc:
                self._not_started(exc)
                continue
            self._settle(run_id, result, reason)
            if self.result == "passed" and before is not None and self._chunks() == before:
                # Never expected: the same chunks, on the same specification, would be read and paid for for ever.
                raise _End("stopped", f"{run_id} passed and the same chunks still wait to be agreed; look at its report")

    # Starting, and what the start or the run's end says to do next.

    def _start(self) -> tuple[str, str, str]:
        known: dict = {"lane": self.lane}
        shown = self.show(None)

        def on_run(run_id: str) -> None:
            self.began, self.run_id, self.unfinished = True, run_id, run_id
            self._status(run_id)
            shown.began(run_id)

        try:
            with self._run_in_flight():
                made = control._start(self.path, self.lane, None, self.services, on_run, known, self.whole,
                                      self._asked)
        except control.CannotStart as exc:
            exc.known = known
            raise
        finally:
            shown.ended()
        self.said(*made)
        return made

    def _not_started(self, exc: control.CannotStart) -> None:
        """Wait for what the refusal names and return, for the next start; or end, for a refusal no wait mends."""
        known = exc.known
        if exc.code == "no_ticket_waiting":
            raise _End("no_ticket_waiting", *exc.problems)
        if exc.code == "daily_limit":
            self._any_left()
            self._wait_for_day(self.run_id)
        elif exc.code == "lane_held":
            self._wait_for_merge(exc, known.get("ticket"))
        elif exc.unasked and self.began:
            self._not_answered(exc.problems[0])
            self._pause(LOOK_S)
        else:
            control._refused(self.path, "run", exc, known)
            if not self.began:
                raise exc
            raise _End("stopped", *exc.problems, refused=True)

    def _any_left(self) -> None:
        """End when no ticket or chunk is left: the meter is asked before the tickets are looked at, and a day is not
        waited out for nothing."""
        config = lanes.load(self.path)
        if self.lane in config.agree:
            lane = config.agree[self.lane]
            if not agreement.waiting(lane) and not agreement.put_back(lane) and not write_cases.due(lane.agree):
                raise _End("no_ticket_waiting", "every chunk is agreed")
            return
        ledger = Ledger(self.home / "ledger.db", readonly=True) if (self.home / "ledger.db").is_file() else None
        try:
            control._ticket_file(config.lanes[self.lane], self.lane, None, ledger)
        except control.CannotStart as exc:
            raise _End("no_ticket_waiting", *exc.problems) from None
        finally:
            if ledger is not None:
                ledger.close()

    def _settle(self, run_id: str, result: str, reason: str) -> None:
        """Return once the next run may be looked for: the run passed. A run stopped by a limit is carried on here once
        the limit has passed; an agreement run that cannot be, since what its readers are given changed meanwhile, is
        left, and its chunks are read again in the next."""
        while True:
            self.run_id, self.result = run_id, result
            self.unanswered = 0
            code, handed_back = self._outcome(run_id)
            if result == "passed":
                self.unfinished, self.usage_waits = None, 0
                return
            if result == "failed":
                self.unfinished = None
                raise _End("handed_back" if handed_back else "failed")
            self.unfinished = run_id
            while True:
                if code == "usage_limit":
                    self._wait_for_usage(run_id)
                elif code == "daily_limit":
                    self.usage_waits = 0
                    self._wait_for_day(run_id)
                else:
                    raise _End("stopped")
                try:
                    result, reason = self._resume(run_id)
                    break
                except control.CannotStart as exc:
                    if exc.code == "daily_limit":
                        code = "daily_limit"
                    elif exc.code == "run_ended":
                        result = self._summary(run_id).result   # the owner resumed it while this waited
                        break
                    elif self._agrees() and exc.code == "other":
                        return   # it cannot be carried on: its chunks are taken by the next run
                    elif exc.code != "run_still_going":   # else the owner is resuming it: wait once more
                        control._refused(self.path, "resume", exc, exc.known)
                        raise _End("stopped", *exc.problems, refused=True) from None

    def _resume(self, run_id: str) -> tuple[str, str]:
        known: dict = {"run_id": run_id}
        with self._ledger() as ledger:
            shown = self.show(ledger.next_seq(run_id) - 1)
        self._status(run_id)
        shown.began(run_id)
        try:
            with self._run_in_flight():
                result, reason = control._resume(self.path, run_id, self.services, known)
        except control.CannotStart as exc:
            exc.known = known
            raise
        finally:
            shown.ended()
        self.said(run_id, result, reason)
        return result, reason

    # What the ledger says. Opened afresh and for reading only: the runs write it.

    @contextmanager
    def _ledger(self) -> Iterator[Ledger]:
        ledger = Ledger(self.home / "ledger.db", readonly=True)
        try:
            yield ledger
        finally:
            ledger.close()

    def _events(self, run_id: str) -> list:
        with self._ledger() as ledger:
            return ledger.events(run_id)

    def _summary(self, run_id: str):
        return summarise(self._events(run_id))

    def _outcome(self, run_id: str) -> tuple[str | None, bool]:
        """The fixed code the run's latest result was recorded with, and whether it was handed back."""
        events = self._events(run_id)
        code = next((each.body.get("code") for each in reversed(events) if each.kind == "graph_result"), None)
        return code, summarise(events).handed_back or agreement.handed_back(events)

    def _chunks(self) -> tuple | None:
        """On an agreement lane, the specification's hash and the chunks waiting to be agreed on it."""
        try:
            lane = lanes.load(self.path).agree.get(self.lane)
            return None if lane is None else (implement.spec_hash(lane.agree.spec), (
                *agreement.waiting(lane), *agreement.put_back(lane)), tuple(write_cases.due(lane.agree)))
        except Exception:
            return None   # the start says what is wrong, in its own words

    # The three waits.

    def _wait_for_merge(self, exc: control.CannotStart, starting: str | None) -> None:
        """Until every pull request that holds the lane is merged or closed. The forge is asked about those alone; the
        start that follows asks about the whole lane again."""
        for run_id in exc.holds:
            self._persons_step(run_id, exc.problems)
        lane = control._lane(lanes.load(self.path), self.lane)
        asked = self.services.forge if self.services is not None else forge.for_repo(lane.repo)
        first, hours = exc.holds[0], lane.budgets.follow_hours
        self.run_id = first
        url = view.pull_url(self._events(first), lambda each: asked.pull_address(lane.repo.name, each))
        self._waiting(first, "merge", url, f"{url or 'the pull request of ' + first} to be merged or closed, "
                                           f"for at most {hours} hour{'' if hours == 1 else 's'}")
        holds, until = exc.holds, clock() + hours * 3600
        while holds:
            if clock() >= until:
                raise _End("waited_too_long", f"waited {hours} hour{'' if hours == 1 else 's'} (budgets.follow_hours) "
                                              f"for {url or 'the pull request of ' + first}; `airlock run` again "
                                              "carries on from here")
            self._pause(min(LOOK_S, max(1.0, until - clock())))
            for run_id in holds:
                self._persons_step(run_id, exc.problems)
            with self._ledger() as ledger:
                left = control._awaiting_review(lane, self.lane, starting or "", ledger, asked, only=holds)
            if left and left[0][0] is None:
                self._not_answered(left[0][1])
                continue
            self.unanswered = 0
            holds = tuple(run_id for run_id, _ in left)

    def _persons_step(self, run_id: str, problems: list[str]) -> None:
        """A run that holds the lane and did not pass is a person's to answer, also when feedback given while the
        follower waited has just ended so. One whose new round is still going is waited for."""
        ended = self._summary(run_id)
        if ended.result == "failed":
            self.run_id, self.result = run_id, "failed"
            raise _End("handed_back" if ended.handed_back else "failed", *problems, refused=not self.began)
        if ended.result == "stopped" or (ended.result is None
                                         and not control.is_locked(self.home / "runs" / run_id)):
            self.run_id, self.result = run_id, "stopped"
            raise _End("stopped", *problems, refused=not self.began)

    def _not_answered(self, line: str) -> None:
        self.unanswered += 1
        if self.unanswered >= FORGE_LOOKS:
            raise _End("forge_unreachable", line)

    def _wait_for_day(self, run_id: str | None) -> None:
        """Until the meter says another day, or the owner has raised the limit past what today has spent."""
        meter = (self.services.meter if self.services is not None else None) or meter_client
        first = self._meter_says(meter).get("day")
        self._waiting(run_id, "meter_day", None, "the meter's day to turn: its daily limit is reached")
        until = clock() + DAY_HOURS * 3600
        while True:
            self._pause(LOOK_S)
            said = self._meter_says(meter)
            day, today, daily = said.get("day"), said.get("today_usd"), said.get("daily_usd")
            if day is not None and not said.get("config_error"):
                first = first or day
                if day != first or daily is None or (isinstance(today, (int, float)) and today < daily):
                    return
            if clock() >= until:
                raise _End("waited_too_long", f"waited {DAY_HOURS} hours for the meter's day to turn; see "
                                              "`airlock meter status`")

    @staticmethod
    def _meter_says(meter) -> dict:
        """The meter's status; nothing when it does not answer, which is looked at again a minute later."""
        try:
            return meter.status()
        except meter_client.MeterDown:
            return {}

    def _wait_for_usage(self, run_id: str) -> None:
        if self.usage_waits >= USAGE_WAITS:
            raise _End("stopped", f"waited {USAGE_WAITS} times in a row for the usage limit to pass; "
                                  + self._carry_on(run_id))
        self._waiting(run_id, "usage_limit", None, f"the usage limit to pass: {USAGE_S // 60} minutes, then "
                                                   f"{run_id} is tried again", tell=self.usage_waits == 0)
        self.usage_waits += 1
        self._pause(USAGE_S)

    def _pause(self, seconds: float) -> None:
        until = clock() + seconds
        while True:
            self._stop_asked()
            left = until - clock()
            if left <= 0:
                return
            sleep(min(STEP_S, left))

    # Being asked to stop.

    def _asked(self) -> str | None:
        try:
            said = _stop_file(self.home, self.lane).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return NOW if said == NOW else AFTER

    def _stop_asked(self) -> None:
        if self._asked():
            raise _End("asked_to_stop")

    @contextmanager
    def _run_in_flight(self) -> Iterator[None]:
        """While a run goes, a thread looks for `airlock stop --now` and interrupts it, once."""
        over = threading.Event()

        def look() -> None:
            while not over.wait(STEP_S / 2):
                if self._asked() == NOW:
                    with self._gate:
                        if self._running:
                            self._interrupted = True
                            self.interrupt()
                    return

        self._running = True
        thread = threading.Thread(target=look, name="airlock-follow-stop", daemon=True)
        thread.start()
        try:
            yield
        finally:
            with self._gate:
                self._running = False
            over.set()

    # What the owner sees.

    def _waiting(self, run_id: str | None, waiting_for: str, url: str | None, words: str, *, tell: bool = True) -> None:
        self.began = True
        self._status(run_id, waiting_for, url)
        self.say(f"following {self.lane}: waiting for {words}; to stop: {stop_line(self.path, self.lane)}")
        if tell:
            self._tell("follow_waiting", waiting_for=waiting_for, pull_request=url)

    def _status(self, run_id: str | None, waiting_for: str | None = None, url: str | None = None) -> None:
        """Rewrite the status file. The dashboard is a convenience: a disk that is full does not end the follower."""
        said = {"lane": self.lane, "run_id": run_id, "waiting_for": waiting_for, "pull_request": url,
                "since": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            _write(_status_file(self.home, self.lane), json.dumps(said) + "\n")
        except OSError:
            pass

    def _tell(self, kind: str, **fields) -> None:
        """Send one of the follower's own notifications, with what the ledger says of the run it is about."""
        known: dict = {"lane": self.lane, "run_id": self.run_id}
        if self.run_id is not None:
            try:
                with self._ledger() as ledger:
                    run = ledger.run(self.run_id)
                if run is not None:
                    control._named_run(known, run, lanes.load(self.path))
            except Exception:
                pass   # sent with what is known
        made = getattr(view, kind)
        control.tell(self.path, kind, known, lambda plain: made(title=known.get("title"), **fields, **plain))
