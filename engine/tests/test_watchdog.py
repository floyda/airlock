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


def test_a_stop_that_fails_is_still_a_trip_and_leaving_the_block_never_hangs():
    world = World()
    world.stop = lambda: (_ for _ in ()).throw(RuntimeError("delete failed"))
    slow = threading.Event()
    world.beat = lambda: slow.wait(30)             # a tick stuck in a slow call
    started = time.monotonic()
    dog = world.dog(limit=1.0, tick=0.05)
    dog._tick = lambda: None                       # the first tick, made inline, must not block this test
    with dog:
        dog._tick = Watchdog._tick.__get__(dog)
        world.spent = 2.0
        dog.spending()
        time.sleep(0.2)
    slow.set()
    assert dog.tripped == "budget" and time.monotonic() - started < 10


def test_nothing_trips_once_the_block_is_left():
    world = World()
    with world.dog(limit=1.0, tick=60) as dog:
        pass
    world.spent, world.alive = 5.0, False
    dog.spending()
    dog._tick()                                    # a tick still in flight when the block was left
    assert dog.tripped is None and world.stops == 0
