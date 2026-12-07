import threading
import time

from airlock_engine.watchdog import Watchdog


class World:
    def __init__(self):
        self.spent, self.alive, self.beats, self.stops = 0.0, True, 0, 0
        self.beat_fails = self.health_fails = False

    def beat(self):
        self.beats += 1
        if self.beat_fails:
            raise RuntimeError("no route")

    def healthy(self):
        if self.health_fails:
            raise RuntimeError("the gateway did not answer")
        return self.alive

    def stop(self):
        self.stops += 1

    def dog(self, limit=1.0, tick=0.05):
        return Watchdog(limit_usd=limit, spent=lambda: self.spent, healthy=self.healthy, beat=self.beat,
                        stop=self.stop, tick_s=tick)


def wait_until(test, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not test():
        time.sleep(0.01)
    return test()


def test_a_quiet_watch_beats_at_once_and_on_every_tick_and_trips_nothing():
    world = World()
    with world.dog() as dog:
        assert world.beats == 1                    # before the first tick
        assert wait_until(lambda: world.beats >= 4)
    assert dog.tripped is None and world.stops == 0
    beats = world.beats
    time.sleep(0.2)
    assert world.beats == beats                    # nothing runs after the block


def test_reaching_the_budget_stops_the_worker_once_as_the_line_arrives():
    world = World()
    with world.dog(limit=1.0, tick=60) as dog:
        world.spent = 0.99
        dog.spending()
        assert dog.tripped is None
        world.spent = 1.0
        dog.spending()
        dog.spending()
    assert dog.tripped == "budget" and world.stops == 1


def test_a_sandbox_that_is_not_ready_stops_the_worker_within_a_tick():
    world = World()
    with world.dog() as dog:
        world.alive = False
        assert wait_until(lambda: dog.tripped == "health")
    assert world.stops == 1


def test_a_budget_already_spent_trips_before_anything_runs():
    world = World()
    world.spent = 5.0
    with world.dog(limit=1.0, tick=60) as dog:
        assert dog.tripped == "budget"


def test_a_check_that_cannot_be_made_trips_nothing():
    world = World()
    world.beat_fails = world.health_fails = True
    with world.dog() as dog:
        assert wait_until(lambda: world.beats >= 3)
    assert dog.tripped is None and world.stops == 0


def test_a_stop_that_fails_is_tried_again_on_the_next_tick_and_not_after_it_works(capsys):
    world = World()
    failures = [RuntimeError("still listed")]

    def stop():
        world.stops += 1
        if failures:
            raise failures.pop()

    world.stop = stop
    with world.dog(limit=1.0, tick=0.05) as dog:
        world.spent = 2.0
        dog.spending()
        assert dog.tripped == "budget" and world.stops == 1
        assert wait_until(lambda: world.stops == 2)
        time.sleep(0.3)
    assert world.stops == 2                         # gone: nothing more to do
    (line,) = capsys.readouterr().err.splitlines()
    assert "could not be stopped yet" in line and "RuntimeError" in line


def test_a_stop_that_never_works_is_tried_on_every_tick_and_no_heartbeat_follows_a_trip(capsys):
    world = World()
    world.stop = lambda: (_ for _ in ()).throw(RuntimeError("still listed"))
    with world.dog(limit=1.0, tick=0.05) as dog:
        world.spent = 2.0
        dog.spending()
        beats, said = world.beats, []
        assert wait_until(lambda: said.extend(capsys.readouterr().err.splitlines()) or len(said) >= 3)
    assert all("could not be stopped yet (budget: RuntimeError: still listed)" in line for line in said)
    assert dog.tripped == "budget" and world.beats == beats   # the supervisor ends what is left two minutes on


def test_a_stop_in_flight_is_not_started_twice_and_leaving_the_block_never_hangs():
    world = World()
    slow, calls = threading.Event(), []
    world.stop = lambda: (calls.append(1), slow.wait(30))
    started = time.monotonic()
    dog = world.dog(limit=1.0, tick=0.02)
    with dog:
        world.spent = 2.0
        threading.Thread(target=dog.spending, daemon=True).start()   # the stop is stuck in a slow call
        time.sleep(0.3)
    slow.set()
    assert dog.tripped == "budget" and len(calls) == 1 and time.monotonic() - started < 10


def test_nothing_trips_once_the_block_is_left():
    world = World()
    with world.dog(limit=1.0, tick=60) as dog:
        pass
    world.spent, world.alive = 5.0, False
    dog.spending()
    dog._tick()                                    # a tick still in flight when the block was left
    assert dog.tripped is None and world.stops == 0
