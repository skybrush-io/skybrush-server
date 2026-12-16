"""Clock that can be used to determine how much time is left until the start
of the show, or the elapsed time into the show if it is already running.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from logging import Logger
from time import time
from typing import Any

from flockwave.server.model.clock import (
    Clock,
    TimeElapsedSinceReferenceClock,
)

__all__ = ("ShowClock", "ShowEndClock")


class ShowClock(TimeElapsedSinceReferenceClock):
    """Clock that shows the number of seconds elapsed since the scheduled start
    of the drone show.
    """

    def __init__(self):
        """Constructor."""
        super().__init__(id="show", epoch=None)

    @property
    def start_time(self) -> float | None:
        """The scheduled start time, in seconds since the UNIX epoch, or ``None``
        if no start time has been scheduled yet.

        Same as the reference time; kept for compatibility purposes only.
        """
        return self.reference_time

    @start_time.setter
    def start_time(self, value: float | None):
        self.reference_time = value


class ShowEndClock(TimeElapsedSinceReferenceClock):
    """Clock that shows the number of seconds elapsed since the scheduled end
    of the drone show.
    """

    def __init__(self):
        """Constructor."""
        super().__init__(id="end_of_show", epoch=None)


class ClockSynchronizationHandler:
    """Class that holds references to a primary and a secondary clock and that
    synchronizes the two clocks such that the secondary clock is running if and
    only if the primary clock is running and the offset between the two clocks
    is constant.

    The clock synchronization handler has an optional concept called "the point
    of no return". This is a threshold on the number of seconds on the secondary
    clock. When the handler is _armed_ and the running secondary clock reaches
    this point, the handler _latches_. A latched handler ignores all changes of
    the primary clock: adjustments, stops and starts alike. The latch is
    released only when the handler is disarmed.

    In a drone light show context, the owner of the handler arms it while the show
    is authorized to start. The latch protects a show that may already be running
    from changes of the primary clock.
    """

    log: Logger | None = None
    """Logger to use for logging messages. If ``None``, no logging will be done
    by the handler.
    """

    point_of_no_return_seconds: float | None = None
    """The number of seconds on the secondary clock that correspond to the
    so-called "point of no return".
    """

    _current_time: Callable[[], float]
    """Getter that returns the current time when called with no arguments.
    Useful in unit tests.
    """

    _enabled: bool = False
    """Whether the clock synchronization is enabled."""

    _armed: bool = False
    """Whether the handler may latch at the point of no return."""

    _latched: bool = False
    """Whether the handler has latched at the point of no return."""

    _primary_clock: Clock | None = None
    """The primary (main) clock to synchronize the secondary clock _to_. No changes
    will be made to this clock by the clock synchronization handler.
    """

    _secondary_clock: TimeElapsedSinceReferenceClock | None = None
    """The secondary clock that is being synchronized to the primary clock. Adjustments
    to this clock may be made by the clock synchronization handler if needed.

    The clock needs to have a reference time that can be adjusted at will, hence the
    typing.
    """

    _subscribed_clock: Clock | None = None
    """The clock whose signals the handler is currently subscribed to. Updated
    dynamically when the enabled / disabled state or the primary clock changes.

    It is guaranteed that this clock is identical to the primary clock _or_ ``None``
    if no event subscriptions are needed at the moment.
    """

    _primary_seconds_for_zero_secondary_seconds: float = 0
    """Number of seconds on the primary clock that should correspond to zero
    seconds on the secondary clock.
    """

    def __init__(
        self,
        *,
        point_of_no_return_seconds: float | None = None,
        current_time: Callable[[], float] = time,
    ):
        """Constructor.

        Parameters:
            point_of_no_return_seconds: the number of seconds on the secondary
                clock that correspond to the so-called "point of no return"
            current_time: function that can be called with no arguments to get the
                current time. Useful in unit tests.
        """
        self.point_of_no_return_seconds = point_of_no_return_seconds
        self._current_time = current_time

    @property
    def armed(self) -> bool:
        """Whether the handler may latch when the secondary clock reaches the
        point of no return. Disarming the handler releases the latch.

        Releasing the latch does not adjust the secondary clock. The next
        change of the primary clock will adjust it as usual.
        """
        return self._armed

    @armed.setter
    def armed(self, value: bool) -> None:
        self._armed = bool(value)
        if not self._armed and self._latched:
            self._latched = False
            if self.log:
                self.log.info(
                    f"Point of no return released, clock {self._clock_id(self._secondary_clock)!r} "
                    f"follows clock {self._clock_id(self._primary_clock)!r} again"
                )

    @property
    def latched(self) -> bool:
        """Whether the handler has latched at the point of no return. A
        latched handler does not adjust the secondary clock.
        """
        return self._latched

    @property
    def enabled(self) -> bool:
        """Whether the synchronization mechanism is enabled. It is guaranteed
        that the secondary clock will not be adjusted by the synchronization
        mechanism when it is disabled.
        """
        return self._enabled

    @property
    def primary_clock(self) -> Clock | None:
        """The primary clock; ``None`` means that it has not been assigned yet and
        the secondary clock should be stopped.
        """
        return self._primary_clock

    @property
    def secondary_clock(self) -> TimeElapsedSinceReferenceClock | None:
        """The secondary clock; ``None`` means that it has not been assigned
        yet.

        Changing the clock while the synchronization is active will _not_ reset
        the state of the old clock as it is deassigned, but it _will_ update the
        state of the new clock immediately.
        """
        return self._secondary_clock

    @secondary_clock.setter
    def secondary_clock(self, value: TimeElapsedSinceReferenceClock | None) -> None:
        if self._secondary_clock == value:
            return

        self._secondary_clock = value
        self._update_secondary_clock()

    def check_latch(self) -> bool:
        """Latches the handler if it is armed, the synchronization is enabled
        and the running secondary clock has reached the point of no return.

        Returns:
            whether the handler latched in this call
        """
        now = self._current_time()
        if self._latched or not self._should_latch(now):
            return False

        self._latched = True
        if self.log and self._secondary_clock is not None:
            # The clock may have jumped beyond the point of no return, e.g.,
            # when the primary clock started from a later position. The log
            # message shows the actual position of the clock.
            seconds = self._secondary_clock.seconds_given_time(now)
            deadline = self.point_of_no_return_seconds
            if deadline is not None:
                if round(seconds, 1) == round(deadline, 1):
                    self.log.info(
                        f"Clock {self._secondary_clock.id!r} reached the point of no "
                        f"return at T = {deadline:g} seconds. "
                    )
                else:
                    self.log.info(
                        f"Clock {self._secondary_clock.id!r} passed the point of no "
                        f"return (T = {deadline:g} seconds) and "
                        f"is at T = {seconds:.1f} seconds now."
                    )
        return True

    def disable(self) -> None:
        """Disables the synchronization mechanism, but does not make any changes
        to the configuration of the secondary clock.
        """
        self._primary_clock = None
        self._primary_seconds_for_zero_secondary_seconds = 0.0
        self._subscribe_to_or_unsubscribe_from_primary_clock()
        self._enabled = False

    def disable_and_stop(self) -> None:
        """Disables the synchronization mechanism and stops the secondary
        clock.
        """
        self.disable()
        if self._secondary_clock:
            self._secondary_clock.reference_time = None

    def synchronize_to(self, clock: Clock, seconds: float) -> None:
        """Enables the synchronization mechanism and attaches it to the given
        primary clock.

        Parameters:
            clock: the primary clock to synchronize to
            seconds: the number of seconds on the primary clock that should
                belong to zero seconds in the secondary clock
        """
        self._enabled = True
        self._primary_clock = clock
        self._primary_seconds_for_zero_secondary_seconds = seconds
        self._subscribe_to_or_unsubscribe_from_primary_clock()
        self._update_secondary_clock()

    @contextmanager
    def use_secondary_clock(
        self, clock: TimeElapsedSinceReferenceClock
    ) -> Generator[None, None, None]:
        """Context manager that assigns the given clock as a secondary clock
        to the synchronization object when entering the context and that
        detaches the clock when exiting the context.
        """
        if self.secondary_clock is not None:
            raise RuntimeError(
                "no secondary clock must be attached to the synchronization handler yet"
            )

        self.secondary_clock = clock
        try:
            yield
        finally:
            self.secondary_clock = None

    def _calculate_desired_state_of_secondary_clock(
        self, now: float
    ) -> tuple[bool, float | None]:
        """Calculates the desired state of the secondary clock, given the
        primary clock. Assumes that the synchronization mechanism is enabled.

        Parameters:
            now: the current timestamp

        Returns:
            a tuple containing whether the secondary clock should be running
            and the number of _seconds_ that the secondary clock should display
        """
        if not self._primary_clock:
            return (False, 0)

        ticks_on_primary = self._primary_clock.ticks_given_time(now)
        time_diff_sec = (
            ticks_on_primary / self._primary_clock.ticks_per_second
            - self._primary_seconds_for_zero_secondary_seconds
        )
        return (self._primary_clock.running, time_diff_sec)

    def _on_primary_clock_changed(self, sender: Any = None, **kwds):
        """Event handler that is called when the primary clock has been started,
        stopped, adjusted or reassigned.

        Updates the secondary clock to reflect the current state of the primary
        clock, except when the handler has latched at the point of no return.
        """
        self.check_latch()

        if self._latched:
            if self.log and self._secondary_clock is not None:
                self.log.warning(
                    f"Clock {self._secondary_clock.id!r} has reached "
                    f"the point of no return, skipping adjustment"
                )
            return

        self._update_secondary_clock()

        # The adjustment may have moved the secondary clock beyond the point
        # of no return
        self.check_latch()

    @staticmethod
    def _clock_id(clock: Clock | None) -> str | None:
        return clock.id if clock is not None else None

    def _should_latch(self, now: float) -> bool:
        """Returns whether the handler should latch at the given time."""
        point_of_no_return = self.point_of_no_return_seconds
        secondary_clock = self._secondary_clock
        return (
            self._armed
            and self._enabled
            and self._primary_clock is not None
            and point_of_no_return is not None
            and secondary_clock is not None
            and secondary_clock.running
            and secondary_clock.seconds_given_time(now) >= point_of_no_return
        )

    def _subscribe_to_or_unsubscribe_from_primary_clock(self):
        target_clock = self._primary_clock if self._enabled else None
        if target_clock == self._subscribed_clock:
            return

        if self._subscribed_clock:
            self._subscribed_clock.started.disconnect(
                self._on_primary_clock_changed,
                sender=self._subscribed_clock,
            )
            self._subscribed_clock.stopped.disconnect(
                self._on_primary_clock_changed,
                sender=self._subscribed_clock,
            )
            self._subscribed_clock.changed.disconnect(
                self._on_primary_clock_changed,
                sender=self._subscribed_clock,
            )

        self._subscribed_clock = target_clock

        if self._subscribed_clock:
            self._subscribed_clock.started.connect(
                self._on_primary_clock_changed,
                sender=self._subscribed_clock,
            )
            self._subscribed_clock.stopped.connect(
                self._on_primary_clock_changed,
                sender=self._subscribed_clock,
            )
            self._subscribed_clock.changed.connect(
                self._on_primary_clock_changed,
                sender=self._subscribed_clock,
            )

    def _update_secondary_clock(self) -> None:
        """Updates the start time (epoch) of the secondary clock, i.e. the
        time instant when the clock is supposed to show zero ticks. Does nothing
        if there is no secondary clock or if the synchronization handler is
        disabled.
        """
        if not self._enabled or self._secondary_clock is None:
            return

        now = self._current_time()
        (
            should_run,
            time_on_secondary_clock,
        ) = self._calculate_desired_state_of_secondary_clock(now)

        if time_on_secondary_clock is None:
            reference_time = None
        else:
            reference_time = now - time_on_secondary_clock

        self._secondary_clock.reference_time = reference_time if should_run else None
