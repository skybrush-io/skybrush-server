"""Tests for the clock registry."""

from pytest import fixture, raises

from flockwave.server.ext.clocks import ClockRegistry
from flockwave.server.model.clock import Clock, TimeElapsedSinceReferenceClock


class SignalRecorder:
    """Records the clocks sent in the ``added`` and ``removed`` signals of a
    clock registry.
    """

    def __init__(self, registry: ClockRegistry):
        self.events: list[tuple[str, Clock]] = []
        registry.added.connect(self._on_added, sender=registry)
        registry.removed.connect(self._on_removed, sender=registry)

    def _on_added(self, sender: ClockRegistry, *, clock: Clock) -> None:
        self.events.append(("added", clock))

    def _on_removed(self, sender: ClockRegistry, *, clock: Clock) -> None:
        self.events.append(("removed", clock))


@fixture
def registry() -> ClockRegistry:
    return ClockRegistry()


@fixture
def clock() -> Clock:
    return TimeElapsedSinceReferenceClock(id="mtc")


def test_added_and_removed_signals(registry: ClockRegistry, clock: Clock):
    recorder = SignalRecorder(registry)

    registry.add(clock)
    assert recorder.events == [("added", clock)]

    registry.remove(clock)
    assert recorder.events == [("added", clock), ("removed", clock)]


def test_remove_by_id_sends_removed_signal(registry: ClockRegistry, clock: Clock):
    registry.add(clock)
    recorder = SignalRecorder(registry)

    assert registry.remove_by_id("mtc") is clock
    assert recorder.events == [("removed", clock)]


def test_use_sends_both_signals(registry: ClockRegistry, clock: Clock):
    recorder = SignalRecorder(registry)

    with registry.use(clock):
        assert recorder.events == [("added", clock)]

    assert recorder.events == [("added", clock), ("removed", clock)]


def test_no_signals_for_no_ops(registry: ClockRegistry, clock: Clock):
    registry.add(clock)
    recorder = SignalRecorder(registry)

    # Adding a registered clock again and removing an unknown clock are no-ops
    registry.add(clock)
    assert registry.remove_by_id("nonexistent") is None
    assert recorder.events == []


def test_no_signal_when_id_is_taken(registry: ClockRegistry, clock: Clock):
    registry.add(clock)
    recorder = SignalRecorder(registry)

    with raises(KeyError):
        registry.add(TimeElapsedSinceReferenceClock(id="mtc"))

    assert recorder.events == []
    assert registry.find_by_id("mtc") is clock


def test_signals_are_filtered_by_registry(clock: Clock):
    # The signals are class attributes and are shared by all registries
    first, second = ClockRegistry(), ClockRegistry()
    recorder = SignalRecorder(first)

    second.add(clock)
    second.remove(clock)
    assert recorder.events == []
