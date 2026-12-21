"""Tests for the buffer-driven MAVFTP upload controller."""

from pytest import mark

from flockwave.server.ext.mavlink.upload_window import AdaptiveUploadWindow


def test_growth_requires_new_reports_and_sustained_headroom():
    window = AdaptiveUploadWindow(20)
    assert window.update(100, reported_at=0, now=0) == 5
    for _ in range(100):
        assert window.update(100, reported_at=0, now=0) == 5
    assert window.update(100, reported_at=1, now=1) == 5
    assert window.update(100, reported_at=2, now=2) == 6
    previous = 6
    for timestamp in range(3, 100):
        current = window.update(100, reported_at=timestamp, now=timestamp)
        assert previous <= current <= previous + 1
        previous = current
    assert current == 20


def test_low_water_estimate_falls_quickly_and_recovers_slowly():
    window = AdaptiveUploadWindow(20)
    for timestamp in range(100):
        window.update(100, reported_at=timestamp, now=timestamp)
    before_drop = window.low_watermark
    assert before_drop is not None
    assert window.update(10, reported_at=100, now=100) == 19
    after_drop = window.low_watermark
    assert after_drop is not None
    assert window.update(100, reported_at=101, now=101) == 19
    assert window.low_watermark is not None
    assert before_drop - after_drop > window.low_watermark - after_drop
    for timestamp in range(102, 130):
        window.update(1, reported_at=timestamp, now=timestamp)
    assert window.current_window == 1


@mark.parametrize("txbuf", [0, -1, 101, 255])
def test_invalid_reports_reset_controller(txbuf: int):
    window = AdaptiveUploadWindow(20)
    for timestamp in range(20):
        window.update(100, reported_at=timestamp, now=timestamp)
    assert window.update(txbuf, reported_at=20, now=20) == 1
    assert window._low_watermark is None
    assert window.update(100, reported_at=21, now=21) == 5


@mark.parametrize("txbuf", [1, 5, 10])
def test_critical_first_report_does_not_start_controller(txbuf: int):
    """Feeds a critically full buffer report to a fresh window, followed by reports
    with plenty of free space.

    Tests that a critical report cannot start the controller: the window stays at
    a single packet while the buffer is critical, and the first report with more
    free space starts the controller at the baseline as usual.
    """
    window = AdaptiveUploadWindow(20)
    assert window.update(txbuf, reported_at=0, now=0) == 1
    assert window.low_watermark is None

    # Repeated critical reports keep the controller stopped
    assert window.update(txbuf, reported_at=1, now=1) == 1
    assert window.low_watermark is None

    # The first report with free space starts at the baseline
    assert window.update(100, reported_at=2, now=2) == 5
    assert window.update(100, reported_at=3, now=3) == 5
    assert window.update(100, reported_at=4, now=4) == 6


def test_critical_report_after_status_gap_does_not_restart_controller():
    """Grows the window with good reports, then sends a critical report after a
    status gap.

    Tests that a status gap followed by a critical report drops the window to a
    single packet instead of restarting at the baseline.
    """
    window = AdaptiveUploadWindow(20)
    for timestamp in range(20):
        window.update(100, reported_at=timestamp, now=timestamp)
    assert window.current_window > 5

    assert window.update(5, reported_at=30, now=30) == 1
    assert window.update(100, reported_at=31, now=31) == 5


def test_status_gaps_restart_at_baseline():
    window = AdaptiveUploadWindow(20)
    for timestamp in range(20):
        window.update(100, reported_at=timestamp, now=timestamp)
    assert window.update(100, reported_at=19, now=25) == 1
    assert window.update(100, reported_at=26, now=26) == 5
    assert window.update(100, reported_at=40, now=40) == 5


@mark.parametrize("maximum", [1, 3, 11, 20, 256])
def test_configured_maximum_caps_baseline_and_growth(maximum: int):
    window = AdaptiveUploadWindow(maximum)
    for timestamp in range(100):
        assert 1 <= window.update(100, reported_at=timestamp, now=timestamp) <= maximum
    assert window.current_window == min(maximum, 20)
