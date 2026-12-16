"""Tests for the point of no return of the `show` extension when the show
clock is slaved to another clock.
"""

from collections.abc import Iterator
from logging import getLogger
from time import time
from unittest.mock import MagicMock

from flockwave.concurrency import CancellableTaskGroup
from pytest import LogCaptureFixture, approx, fixture
from trio import fail_after, open_nursery, sleep

from flockwave.server.ext.clocks import ClockRegistry
from flockwave.server.ext.show.clock import ShowClock, ShowEndClock
from flockwave.server.ext.show.extension import DroneShowExtension
from flockwave.server.model.clock import TimeElapsedSinceReferenceClock


@fixture
def primary() -> TimeElapsedSinceReferenceClock:
    """Primary clock, running at 100 seconds."""
    clock = TimeElapsedSinceReferenceClock(id="mtc")
    clock.reference_time = time() - 100
    return clock


@fixture
def ext(primary: TimeElapsedSinceReferenceClock) -> Iterator[DroneShowExtension]:
    registry = ClockRegistry()
    app = MagicMock()
    app.import_api.return_value.registry = registry

    ext = DroneShowExtension()
    ext.app = app
    ext.log = getLogger(__name__)
    ext._clock_sync.log = ext.log
    ext._clock = ShowClock()
    ext._end_clock = ShowEndClock()
    ext._clock_sync.point_of_no_return_seconds = -10

    with (
        registry.use(primary),
        ext._config.updated_v2.connected_to(ext._on_config_updated, sender=ext._config),
        ext._clock_sync.use_secondary_clock(ext._clock),
        ext._end_clock_sync.use_secondary_clock(ext._end_clock),
    ):
        yield ext


def configure(ext: DroneShowExtension, **start) -> None:
    ext._config.update_from_json({"start": start})


def show_seconds(ext: DroneShowExtension) -> float:
    assert ext._clock is not None
    return ext._clock.seconds


def test_start_time_change_applies_when_not_authorized(ext: DroneShowExtension):
    configure(ext, clock="mtc", time=95)
    assert show_seconds(ext) == approx(5, abs=0.5)
    assert not ext._clock_sync.latched

    configure(ext, time=50)
    assert show_seconds(ext) == approx(50, abs=0.5)


def test_start_time_change_is_deferred_until_deauthorization(
    ext: DroneShowExtension,
):
    configure(ext, clock="mtc", time=95, authorized=True, authorizationScope="live")
    assert ext._clock_sync.latched
    assert show_seconds(ext) == approx(5, abs=0.5)

    # Deferred while latched
    configure(ext, time=50)
    assert ext._clock_sync.latched
    assert show_seconds(ext) == approx(5, abs=0.5)

    # Applied on deauthorization
    configure(ext, authorized=False)
    assert not ext._clock_sync.latched
    assert show_seconds(ext) == approx(50, abs=0.5)


def test_deauthorization_and_new_start_time_in_one_update(ext: DroneShowExtension):
    configure(ext, clock="mtc", time=95, authorized=True, authorizationScope="live")
    assert ext._clock_sync.latched

    configure(ext, time=50, authorized=False)
    assert not ext._clock_sync.latched
    assert show_seconds(ext) == approx(50, abs=0.5)


def test_deauthorization_does_not_touch_show_clock(ext: DroneShowExtension):
    configure(ext, clock="mtc", time=95, authorized=True, authorizationScope="live")
    assert ext._clock is not None
    reference_time = ext._clock.reference_time

    configure(ext, authorized=False)
    assert not ext._clock_sync.latched
    assert ext._clock.reference_time == reference_time


def test_switching_to_wall_clock_is_deferred(ext: DroneShowExtension):
    configure(ext, clock="mtc", time=95, authorized=True, authorizationScope="live")
    assert ext._clock_sync.latched

    configure(ext, clock=None, time=time() + 3600)
    assert show_seconds(ext) == approx(5, abs=0.5)

    configure(ext, authorized=False)
    assert show_seconds(ext) == approx(-3600, abs=0.5)


def test_unregistered_clock_is_logged(
    ext: DroneShowExtension, caplog: LogCaptureFixture
):
    configure(ext, clock="smpte", time=95)

    assert "'smpte', which is not registered" in caplog.text
    assert ext._clock is not None
    assert not ext._clock.running


def test_start_beyond_point_of_no_return_logs_actual_position(
    ext: DroneShowExtension,
    primary: TimeElapsedSinceReferenceClock,
    caplog: LogCaptureFixture,
):
    # The timecode is stopped when the show is authorized. It starts at
    # T = -3 seconds, beyond the point of no return at T = -10 seconds.
    primary.reference_time = None
    configure(ext, clock="mtc", time=100, authorized=True, authorizationScope="live")
    assert not ext._clock_sync.latched

    caplog.set_level("INFO")
    primary.reference_time = time() - 97

    # The start is applied, and further changes are ignored
    assert ext._clock_sync.latched
    assert show_seconds(ext) == approx(-3, abs=0.5)
    assert (
        "Clock 'show' passed the point of no return (T = -10 seconds) and is "
        "at T = -3.0 seconds now." in caplog.text
    )


async def test_latch_when_clock_started_later_runs_past_point_of_no_return(
    ext: DroneShowExtension,
    primary: TimeElapsedSinceReferenceClock,
    caplog: LogCaptureFixture,
):
    caplog.set_level("INFO")

    async with open_nursery() as nursery:
        ext._show_tasks = CancellableTaskGroup(nursery)

        # The timecode is stopped when the show is authorized. The watcher of
        # the point of no return starts on a stopped show clock.
        primary.reference_time = None
        configure(
            ext, clock="mtc", time=100, authorized=True, authorizationScope="live"
        )
        await sleep(0.05)

        # The timecode starts at T = -10.2 seconds and runs past the point of
        # no return without any further change.
        primary.reference_time = time() - 89.8
        assert not ext._clock_sync.latched

        with fail_after(1):
            while not ext._clock_sync.latched:
                await sleep(0.01)

        assert (
            "Clock 'show' reached the point of no return at T = -10 seconds."
            in caplog.text
        )
        ext._show_tasks.cancel_all()
