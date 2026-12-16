"""Tests for the alarm task that waits until a clock reaches a given value."""

from time import time

from trio import fail_after, move_on_after, open_nursery, sleep

from flockwave.server.model.clock import TimeElapsedSinceReferenceClock
from flockwave.server.tasks.alarm import wait_until


async def test_edge_triggered_wait_on_clock_started_before_target():
    clock = TimeElapsedSinceReferenceClock(id="test")
    returned = False

    async def wait() -> None:
        nonlocal returned
        await wait_until(clock, seconds=-10, edge_triggered=True)
        returned = True

    async with open_nursery() as nursery:
        # The clock is stopped when the wait starts
        nursery.start_soon(wait)
        await sleep(0.05)
        assert not returned

        # The clock starts before the target and runs past it
        clock.reference_time = time() + 10.1
        with fail_after(1):
            while not returned:
                await sleep(0.01)

    assert clock.seconds >= -10


async def test_edge_triggered_wait_on_clock_started_beyond_target():
    clock = TimeElapsedSinceReferenceClock(id="test")
    returned = False

    async def wait() -> None:
        nonlocal returned
        await wait_until(clock, seconds=-10, edge_triggered=True)
        returned = True

    async with open_nursery() as nursery:
        nursery.start_soon(wait)
        await sleep(0.05)

        # Starting the clock beyond the target is not a crossing
        clock.reference_time = time() + 3
        with move_on_after(0.2):
            while not returned:
                await sleep(0.01)
        assert not returned

        nursery.cancel_scope.cancel()
