"""Adaptive MAVFTP upload window based on radio transmit-buffer headroom."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import NamedTuple

__all__ = (
    "AdaptiveUploadWindow",
    "FixedUploadWindow",
    "TxBufferReport",
    "UploadWindow",
)

BASELINE_IN_FLIGHT_PACKETS = 5
"""Baseline number of unacknowledged MAVFTP packets that we would like to keep in flight
(towards the drone from the GCS) during normal conditions. Default is set to 5 because
ArduPilot has an incoming queue for 5 waiting MAVFTP requests.
"""

TXBUF_TARGET_WINDOW_SIZES = (
    (30, 10),
    (40, 11),
    (50, 12),
    (60, 13),
    (70, 15),
    (80, 17),
    (90, 20),
)
"""Target window sizes that we are aiming for, depending on the amount of free tx buffer
space sustained for a long time (as estimated by the low watermark property of the
MAVFTPUploadWindow_ class). For instance, we aim for 15 in-flight packets if 70% of the
tx buffer is free for a prolonged period of time. Below 30% the target is simply the
baseline (i.e. `BASELINE_IN_FLIGHT_PACKETS`).
"""

REPORTS_PER_WINDOW_STEP = 2
"""Number of reports proposing a change of window size needed before the window moves
one step.
"""

TXBUF_CRITICAL_REPORTS_TO_DECREASE = 1
"""Number of consecutive tx buffer updates that are below the criticality threshold
that will trigger a decrease in the window size.
"""

TXBUF_CRITICAL_THRESHOLD = 10
"""Percentage at or below which the tx buffer is considered to be in a critically full
state. The window will start decreasing its size if this condition persists for at
least `TXBUF_CRITICAL_REPORTS_TO_DECREASE` consecutive reports. A report at or below
this threshold also cannot start the controller after a reset or a status gap; the
window stays at a single packet until a report shows more free space.
"""

TXBUF_LOW_WATER_DOWN_ALPHA = 0.5
"""Smoothing factor that specifies how fast we are following changes in the free space
in the tx buffer if the buffer is becoming _full_ (the free space goes _down_). A
larger factor means that we react to such changes faster. Must be between 0 and 1.
"""

TXBUF_LOW_WATER_DOWNSCALE_THRESHOLD = 15
"""Lower threshold on the low watermark; if the low watermark reaches or falls below
this value, we increase the low water counter by 1, preparing for a downscale of the
window size.
"""

TXBUF_LOW_WATER_RECOVERY_THRESHOLD = 20
"""Upper threshold on the low watermark; if the low watermark reaches or rises above
this value, we reset the low water counter to zero, stopping any downscaling that we
were preparing for due to the decreasing tx buffer free space.
"""

TXBUF_LOW_WATER_UP_ALPHA = 0.05
"""Smoothing factor that specifies how fast we are following changes in the free space
in the tx buffer if the buffer is becoming _empty_ (the free space goes _up_). A
larger factor means that we react to such changes faster. Must be between 0 and 1.
"""

TXBUF_REPORT_TIMEOUT = 5.0
"""Maximum age of a `RADIO_STATUS` report, in seconds. An update with an older report
resets the window to a single packet. If two consecutive reports are further apart than
this, the window restarts at `BASELINE_IN_FLIGHT_PACKETS`.
"""

TXBUF_LOW_WATER_REPORTS_TO_DECREASE = 4
MIN_SUSTAINED_WINDOW = 6


class TxBufferReport(NamedTuple):
    """Free space in the transmit buffer of the radio link, as reported in a
    MAVLink `RADIO_STATUS` message.
    """

    free_percentage: int
    """Percentage of the tx buffer that was free."""

    received_at: float
    """Monotonic timestamp when the report was received."""


class UploadWindow(ABC):
    """Interface of objects that limit the number of unacknowledged writes during a
    single MAVFTP upload.

    Each upload creates its own window object and discards it when the upload ends.
    """

    @abstractmethod
    def poll(self) -> int:
        """Updates the window from the latest observations and returns the number of
        writes that may be in flight before the next write is sent.
        """
        ...


@dataclass
class FixedUploadWindow(UploadWindow):
    """Upload window with a fixed size."""

    size: int = 1
    """Number of writes that may be in flight at the same time."""

    def poll(self) -> int:
        return self.size


class AdaptiveUploadWindow(UploadWindow):
    """Adaptive upload window that smooths tx buffer reports and adjust the upload
    window once per report.

    Falling headroom is tracked quickly; recovery requires sustained headroom.
    Repeated reads of the same report never advance the controller.
    """

    max_window_size: int
    """Maximum number of unacknowledged MAVFTP packets that we allow to be sent from
    the GCS.
    """

    _report_source: Callable[[], TxBufferReport | None] | None
    """Function that returns the latest tx buffer report, or `None` if there is no
    report. Used by `poll()`.
    """

    _current_window: int
    """Current number of unacknowledged MAVFTP packets that we allow, based on the
    recent tx buffer reports.
    """

    _last_report_received_at: float | None
    """Timestamp when the last tx buffer report that we have processed was received;
    `None` if we did not process any reports since the last reset.
    """

    _low_watermark: float | None
    """Smoothed estimate of the percentage of the tx buffer that stays free under
    load; `None` if no reports were processed since the last reset.

    The estimate follows falling free space quickly (`TXBUF_LOW_WATER_DOWN_ALPHA`)
    and rising free space slowly (`TXBUF_LOW_WATER_UP_ALPHA`). A brief idle period
    with a nearly empty buffer barely moves it. The first report after a reset or a
    gap seeds it at no more than the lowest threshold in `TXBUF_TARGET_WINDOW_SIZES`.
    """

    _num_critical_txbuf_reports: int
    """Counts the number of consecutive updates with a tx buffer report that was
    below the critical threshold.
    """

    _num_low_water_reports: int
    """Number of reports processed while the low watermark was at or below
    `TXBUF_LOW_WATER_DOWNSCALE_THRESHOLD`. Reset when the watermark reaches
    `TXBUF_LOW_WATER_RECOVERY_THRESHOLD`. The counter keeps its value between the two
    thresholds.
    """

    _num_window_adjustment_reports: int
    """Counts the number of updates that ended up with proposing a target window size
    smaller or larger than the current window size. When this reaches
    `REPORTS_PER_WINDOW_STEP`, we modify the window size towards the new target size.
    """

    def __init__(
        self,
        max_window_size: int = 1,
        *,
        report_source: Callable[[], TxBufferReport | None] | None = None,
    ):
        """Constructor.

        Args:
            max_window_size: maximum number of unacknowledged MAVFTP packets
            report_source: function that returns the latest tx buffer report, or
                `None` if there is no report. Required by `poll()`.
        """
        self.max_window_size = max_window_size
        self._report_source = report_source
        self._reset()

    def _reset(self) -> None:
        """Resets the MAVFTP upload window to its base state."""
        self._current_window = 1
        self._last_report_received_at = None
        self._low_watermark = None
        self._num_critical_txbuf_reports = 0
        self._num_low_water_reports = 0
        self._num_window_adjustment_reports = 0

    @property
    def current_window(self) -> int:
        """Current number of unacknowledged MAVFTP packets that we allow, based on the
        recent tx buffer reports.
        """
        return self._current_window

    @property
    def low_watermark(self) -> float | None:
        """Exponentially smoothed low watermark of the percentage of the tx buffer that
        was free; `None` if no reports were received yet.
        """
        return self._low_watermark

    def poll(self) -> int:
        """Processes the latest report from the report source and returns the size
        of the window.

        This is the primary entry point for the upload window object. You can use
        `update()` instead if you want to feed reports directory into the upload window.

        Returns:
            the size of the upload window; 1 if there is no report source or no report.
        """
        report = self._report_source() if self._report_source else None
        return (
            self.update(report.free_percentage, reported_at=report.received_at)
            if report is not None
            else 1
        )

    def update(
        self, free_percentage: int, *, reported_at: float, now: float | None = None
    ) -> int:
        """Returns the window after observing a timestamped buffer report.

        A free percentage of zero can mean an unimplemented field in the `RADIO_STATUS`
        message, so it selects the safe fallback.

        Invalid or stale reports reset all smoothing and adjustment counters.

        Args:
            free_percentage: percentage of the free transmitter buffer space
            reported_at: monotonic timestamp corresponding to the time when the buffer
                report was received
            now: the current monotonic timestamp; `None` queries it automatically

        Returns:
            the size of the window
        """
        if now is None:
            now = monotonic()

        if not 0 < free_percentage <= 100 or now - reported_at > TXBUF_REPORT_TIMEOUT:
            self._reset()
            return 1

        if reported_at != self._last_report_received_at:
            was_fresh = (
                self._last_report_received_at is not None
                and reported_at - self._last_report_received_at <= TXBUF_REPORT_TIMEOUT
            )
            self._last_report_received_at = reported_at
            self._record(free_percentage, was_fresh=was_fresh)

        return min(self._current_window, self.max_window_size)

    def _adjust_window_size(self, delta: int) -> int:
        """Adjusts the size of the current window by the given delta, clamped to the
        range from 1 to `self.max_window_size`.

        Returns:
            the new size of the window
        """
        self._current_window = max(
            1, min(self.max_window_size, self._current_window + delta)
        )
        return self._current_window

    def _get_new_low_watermark(self, txbuf: int) -> float:
        """Returns the proposed new low watermark based on the current one and a
        new incoming sample.
        """
        if self._low_watermark is None:
            return float(txbuf)

        # Follow falling headroom quickly, but let the low-water estimate
        # recover slowly. This prevents one brief idle sample from inflating the window.
        alpha = (
            TXBUF_LOW_WATER_DOWN_ALPHA
            if txbuf < self._low_watermark
            else TXBUF_LOW_WATER_UP_ALPHA
        )
        return self._low_watermark + alpha * (txbuf - self._low_watermark)

    def _record(self, txbuf: int, *, was_fresh: bool) -> None:
        """Updates the size of the window based on a buffer report that we have decided
        to accept.

        Args:
            txbuf: percentage of the free transmitter buffer space
            was_fresh: whether the previous report that we know about is considered
                fresh (not outside the timeout)
        """
        if not was_fresh:
            if txbuf <= TXBUF_CRITICAL_THRESHOLD:
                # The buffer is already critically full before the controller
                # starts. Stay at a single packet and treat the report as if it
                # was missing. The first report with more free space starts the
                # controller at the baseline.
                self._reset()
                return

            # Resume at the known-good baseline after startup or a status gap.
            self._current_window = min(BASELINE_IN_FLIGHT_PACKETS, self.max_window_size)

            # A single idle-time sample can be nearly 100%; seed at the growth
            # threshold and require subsequent reports to prove spare capacity.
            self._low_watermark = min(
                float(txbuf), float(TXBUF_TARGET_WINDOW_SIZES[0][0])
            )
            self._num_critical_txbuf_reports = 0
            self._num_low_water_reports = 0
            self._num_window_adjustment_reports = 0
            return

        # Update the low watermark
        self._low_watermark = self._get_new_low_watermark(txbuf)

        # Update critical and low water report counters
        if txbuf <= TXBUF_CRITICAL_THRESHOLD:
            self._num_critical_txbuf_reports += 1
        else:
            self._num_critical_txbuf_reports = 0
        if self._low_watermark <= TXBUF_LOW_WATER_DOWNSCALE_THRESHOLD:
            self._num_low_water_reports += 1
        elif self._low_watermark >= TXBUF_LOW_WATER_RECOVERY_THRESHOLD:
            self._num_low_water_reports = 0

        # Select the window size that we are targeting based on the maximum allowed
        # window size, the baseline window size and the growth threshold table
        target_window = min(BASELINE_IN_FLIGHT_PACKETS, self.max_window_size)
        for threshold, candidate_window in TXBUF_TARGET_WINDOW_SIZES:
            if self._low_watermark >= threshold:
                target_window = min(candidate_window, self.max_window_size)

        # If the drone reports that the tx buffer is critically full persistently,
        # we back off one packet at a time until the window size reaches 1.
        if self._num_critical_txbuf_reports >= TXBUF_CRITICAL_REPORTS_TO_DECREASE:
            self._adjust_window_size(-1)
            self._num_critical_txbuf_reports = 0
            self._num_low_water_reports = 0
            self._num_window_adjustment_reports = 0
            return

        # Sustained low headroom reduces the window gradually, with a
        # conservative floor before the stricter near-full rule applies.
        if self._num_low_water_reports >= TXBUF_LOW_WATER_REPORTS_TO_DECREASE:
            self._num_low_water_reports = 0
            if self._current_window > MIN_SUSTAINED_WINDOW:
                self._adjust_window_size(-1)
                self._num_window_adjustment_reports = 0
                return
        elif self._current_window < BASELINE_IN_FLIGHT_PACKETS:
            # After sustained critical pressure, do not immediately jump back
            # to the baseline until the smoothed buffer shows real recovery.
            if self._low_watermark < TXBUF_TARGET_WINDOW_SIZES[0][0]:
                target_window = self._current_window

        # If we have reached the target window size, reset the window adjustment
        # report counter
        if target_window == self._current_window:
            self._num_window_adjustment_reports = 0
        else:
            # Otherwise increase the counter and act if we have reached
            # REPORTS_PER_WINDOW_STEP
            self._num_window_adjustment_reports += 1
            if self._num_window_adjustment_reports >= REPORTS_PER_WINDOW_STEP:
                self._adjust_window_size(
                    1 if target_window > self._current_window else -1
                )
                self._num_window_adjustment_reports = 0
