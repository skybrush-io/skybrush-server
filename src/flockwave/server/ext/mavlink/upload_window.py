"""Adaptive MAVFTP upload window based on radio transmit-buffer headroom."""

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


class MAVFTPUploadWindow:
    """Smooth buffer reports and adjust the upload window once per report.

    Falling headroom is tracked quickly; recovery requires sustained headroom.
    Repeated reads of the same report never advance the controller.
    """

    def __init__(self, max_in_flight: int):
        self.max_in_flight = max_in_flight
        self._reset()

    def _reset(self) -> None:
        self.current_window = 1
        self.last_txbuf_at: float | None = None
        self.last_txbuf: int | None = None
        self.txbuf_low_watermark: float | None = None
        self.critical_txbuf_reports = 0
        self.low_water_reports = 0
        self.window_adjustment_reports = 0

    def update(self, txbuf: int, reported_at: float, now: float) -> int:
        """Return the window after observing a timestamped buffer report.

        Zero can mean an unimplemented field, so it selects the safe fallback.
        Invalid or stale reports reset all smoothing and adjustment counters.
        """
        if not 0 < txbuf <= 100 or now - reported_at > TXBUF_REPORT_TIMEOUT:
            self._reset()
            return 1
        if reported_at != self.last_txbuf_at:
            was_fresh = (
                self.last_txbuf_at is not None
                and reported_at - self.last_txbuf_at <= TXBUF_REPORT_TIMEOUT
            )
            self.last_txbuf_at = reported_at
            self.last_txbuf = txbuf
            self._record(txbuf, was_fresh)
        return min(self.current_window, self.max_in_flight)

    def _record(self, txbuf: int, was_fresh: bool) -> None:
        if not was_fresh:
            # Resume at the known-good baseline after startup or a status gap.
            self.current_window = min(BASELINE_IN_FLIGHT_PACKETS, self.max_in_flight)
            # A single idle-time sample can be nearly 100%; seed at the growth
            # threshold and require subsequent reports to prove spare capacity.
            self.txbuf_low_watermark = min(
                float(txbuf), float(TXBUF_GROWTH_THRESHOLDS[0][0])
            )
            self.critical_txbuf_reports = 0
            self.low_water_reports = 0
            self.window_adjustment_reports = 0
            return

        if self.txbuf_low_watermark is None:
            self.txbuf_low_watermark = float(txbuf)
        else:
            # Follow falling headroom quickly, but let the low-water estimate
            # recover slowly so one brief idle sample cannot inflate the window.
            alpha = (
                TXBUF_LOW_WATER_DOWN_ALPHA
                if txbuf < self.txbuf_low_watermark
                else TXBUF_LOW_WATER_UP_ALPHA
            )
            self.txbuf_low_watermark += alpha * (txbuf - self.txbuf_low_watermark)

        if txbuf <= TXBUF_CRITICAL_THRESHOLD:
            self.critical_txbuf_reports += 1
        else:
            self.critical_txbuf_reports = 0

        if self.txbuf_low_watermark <= TXBUF_LOW_WATER_DOWNSCALE_THRESHOLD:
            self.low_water_reports += 1
        elif self.txbuf_low_watermark >= TXBUF_LOW_WATER_RECOVERY_THRESHOLD:
            self.low_water_reports = 0

        target_window = min(BASELINE_IN_FLIGHT_PACKETS, self.max_in_flight)
        if self.txbuf_low_watermark is not None:
            for threshold, candidate_window in TXBUF_GROWTH_THRESHOLDS:
                if self.txbuf_low_watermark >= threshold:
                    target_window = min(candidate_window, self.max_in_flight)

        if self.critical_txbuf_reports >= TXBUF_CRITICAL_REPORTS_TO_DECREASE:
            # Persistent near-full reports back off one packet at a time.
            self.current_window = max(1, self.current_window - 1)
            self.critical_txbuf_reports = 0
            self.low_water_reports = 0
            self.window_adjustment_reports = 0
            return
        if self.low_water_reports >= TXBUF_LOW_WATER_REPORTS_TO_DECREASE:
            # Sustained low headroom reduces the window gradually, with a
            # conservative floor before the stricter near-full rule applies.
            self.low_water_reports = 0
            if self.current_window > MIN_SUSTAINED_WINDOW:
                self.current_window -= 1
                self.window_adjustment_reports = 0
                return
        elif self.current_window < BASELINE_IN_FLIGHT_PACKETS:
            # After sustained critical pressure, do not immediately jump back
            # to the baseline until the smoothed buffer shows real recovery.
            if self.txbuf_low_watermark < TXBUF_GROWTH_THRESHOLDS[0][0]:
                target_window = self.current_window

        if target_window == self.current_window:
            self.window_adjustment_reports = 0
            return

        self.window_adjustment_reports += 1
        if self.window_adjustment_reports >= REPORTS_PER_WINDOW_STEP:
            direction = 1 if target_window > self.current_window else -1
            self.current_window = min(
                max(self.current_window + direction, 1), self.max_in_flight
            )
            self.window_adjustment_reports = 0
