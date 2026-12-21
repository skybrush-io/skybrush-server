"""Adaptive MAVFTP upload window based on radio transmit-buffer headroom."""

from time import monotonic

BASELINE_IN_FLIGHT_PACKETS = 5
TXBUF_LOW_WATER_DOWN_ALPHA = 0.5
TXBUF_LOW_WATER_UP_ALPHA = 0.05
TXBUF_GROWTH_THRESHOLDS = (
    (30, 10),
    (40, 11),
    (50, 12),
    (60, 13),
    (70, 15),
    (80, 17),
    (90, 20),
)
TXBUF_CRITICAL_THRESHOLD = 10
TXBUF_CRITICAL_REPORTS_TO_DECREASE = 1
TXBUF_LOW_WATER_DOWNSCALE_THRESHOLD = 15
TXBUF_LOW_WATER_RECOVERY_THRESHOLD = 20
TXBUF_LOW_WATER_REPORTS_TO_DECREASE = 4
MIN_SUSTAINED_WINDOW = 6
REPORTS_PER_WINDOW_STEP = 2

TXBUF_REPORT_TIMEOUT = 5.0
"""Maximum age of a report that contains the current state of the tx buffer from a
MAVLink `RADIO_STATUS` packet. Packets that were received older than this many seconds
are ignored and the upload window will be reset to its base state when attempting to
update it with such a packet.
"""


class MAVFTPUploadWindow:
    """Smooth buffer reports and adjust the upload window once per report.

    Falling headroom is tracked quickly; recovery requires sustained headroom.
    Repeated reads of the same report never advance the controller.
    """

    max_window_size: int
    """Maximum number of unacknowledged MAVFTP packets that we allow to be sent from
    the GCS.
    """

    _current_window: int
    """Current number of unacknowledged MAVFTP packets that we allow, based on the
    recent tx buffer reports.
    """

    _last_buffer_report_created_at: float | None
    """Timestamp when the last tx buffer report that we have processed was created;
    `None` if we did not process any reports since the last reset.
    """

    _last_txbuf: int | None
    """Percentage of the tx buffer that was free according to the last report we
    processed; `None` if no reports were processed since the last reset.
    """

    def __init__(self, max_window_size: int = 1):
        self.max_window_size = max_window_size
        self._reset()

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

    def _reset(self) -> None:
        """Resets the MAVFTP upload window to its base state."""
        self._current_window = 1
        self._last_buffer_report_created_at = None
        self._last_txbuf: int | None = None
        self._low_watermark: float | None = None
        self._critical_txbuf_reports = 0
        self._low_water_reports = 0
        self._window_adjustment_reports = 0

    def update(
        self, txbuf: int, *, reported_at: float, now: float | None = None
    ) -> int:
        """Return the window after observing a timestamped buffer report.

        Zero can mean an unimplemented field, so it selects the safe fallback.
        Invalid or stale reports reset all smoothing and adjustment counters.

        Args:
            txbuf: percentage of the free transmitter buffer space
            reported_at: monotonic timestamp corresponding to the time when the buffer
                report was created
            now: the current monotonic timestamp; `None` queries it automatically

        Returns:
            the size of the window
        """
        if now is None:
            now = monotonic()

        if not 0 < txbuf <= 100 or now - reported_at > TXBUF_REPORT_TIMEOUT:
            self._reset()
            return 1

        if reported_at != self._last_buffer_report_created_at:
            was_fresh = (
                self._last_buffer_report_created_at is not None
                and reported_at - self._last_buffer_report_created_at
                <= TXBUF_REPORT_TIMEOUT
            )
            self._last_buffer_report_created_at = reported_at
            self._last_txbuf = txbuf
            self._record(txbuf, was_fresh=was_fresh)

        return min(self._current_window, self.max_window_size)

    def _record(self, txbuf: int, *, was_fresh: bool) -> None:
        """Updates the size of the window based on a buffer report that we have decided
        to accept.

        Args:
            txbuf: percentage of the free transmitter buffer space
            was_fresh: whether the previous report that we know about is considered
                fresh (not outside the timeout)
        """
        if not was_fresh:
            # Resume at the known-good baseline after startup or a status gap.
            self._current_window = min(BASELINE_IN_FLIGHT_PACKETS, self.max_window_size)

            # A single idle-time sample can be nearly 100%; seed at the growth
            # threshold and require subsequent reports to prove spare capacity.
            self._low_watermark = min(
                float(txbuf), float(TXBUF_GROWTH_THRESHOLDS[0][0])
            )
            self._critical_txbuf_reports = 0
            self._low_water_reports = 0
            self._window_adjustment_reports = 0
            return

        if self._low_watermark is None:
            self._low_watermark = float(txbuf)
        else:
            # Follow falling headroom quickly, but let the low-water estimate
            # recover slowly so one brief idle sample cannot inflate the window.
            alpha = (
                TXBUF_LOW_WATER_DOWN_ALPHA
                if txbuf < self._low_watermark
                else TXBUF_LOW_WATER_UP_ALPHA
            )
            self._low_watermark += alpha * (txbuf - self._low_watermark)

        if txbuf <= TXBUF_CRITICAL_THRESHOLD:
            self._critical_txbuf_reports += 1
        else:
            self._critical_txbuf_reports = 0

        if self._low_watermark <= TXBUF_LOW_WATER_DOWNSCALE_THRESHOLD:
            self._low_water_reports += 1
        elif self._low_watermark >= TXBUF_LOW_WATER_RECOVERY_THRESHOLD:
            self._low_water_reports = 0

        target_window = min(BASELINE_IN_FLIGHT_PACKETS, self.max_window_size)
        if self._low_watermark is not None:
            for threshold, candidate_window in TXBUF_GROWTH_THRESHOLDS:
                if self._low_watermark >= threshold:
                    target_window = min(candidate_window, self.max_window_size)

        if self._critical_txbuf_reports >= TXBUF_CRITICAL_REPORTS_TO_DECREASE:
            # Persistent near-full reports back off one packet at a time.
            self._current_window = max(1, self._current_window - 1)
            self._critical_txbuf_reports = 0
            self._low_water_reports = 0
            self._window_adjustment_reports = 0
            return

        if self._low_water_reports >= TXBUF_LOW_WATER_REPORTS_TO_DECREASE:
            # Sustained low headroom reduces the window gradually, with a
            # conservative floor before the stricter near-full rule applies.
            self._low_water_reports = 0
            if self._current_window > MIN_SUSTAINED_WINDOW:
                self._current_window -= 1
                self._window_adjustment_reports = 0
                return
        elif self._current_window < BASELINE_IN_FLIGHT_PACKETS:
            # After sustained critical pressure, do not immediately jump back
            # to the baseline until the smoothed buffer shows real recovery.
            if self._low_watermark < TXBUF_GROWTH_THRESHOLDS[0][0]:
                target_window = self._current_window

        if target_window == self._current_window:
            self._window_adjustment_reports = 0
            return

        self._window_adjustment_reports += 1
        if self._window_adjustment_reports >= REPORTS_PER_WINDOW_STEP:
            direction = 1 if target_window > self._current_window else -1
            self._current_window = min(
                max(self._current_window + direction, 1), self.max_window_size
            )
            self._window_adjustment_reports = 0
