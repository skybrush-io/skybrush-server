"""Tests for the buffer-driven MAVFTP upload controller."""

from pytest import mark

from flockwave.server.ext.mavlink.upload_window import MAVFTPUploadWindow


def test_growth_requires_new_reports_and_sustained_headroom():
    window = MAVFTPUploadWindow(20)
    assert window.update(100, 0, 0) == 5
    for _ in range(100):
        assert window.update(100, 0, 0) == 5
    assert window.update(100, 1, 1) == 5
    assert window.update(100, 2, 2) == 6
    previous = 6
    for timestamp in range(3, 100):
        current = window.update(100, timestamp, timestamp)
        assert previous <= current <= previous + 1
        previous = current
    assert current == 20


def test_low_water_estimate_falls_quickly_and_recovers_slowly():
    window = MAVFTPUploadWindow(20)
    for timestamp in range(100):
        window.update(100, timestamp, timestamp)
    before_drop = window.txbuf_low_watermark
    assert before_drop is not None
    assert window.update(10, 100, 100) == 19
    after_drop = window.txbuf_low_watermark
    assert after_drop is not None
    assert window.update(100, 101, 101) == 19
    assert window.txbuf_low_watermark is not None
    assert before_drop - after_drop > window.txbuf_low_watermark - after_drop
    for timestamp in range(102, 130):
        window.update(1, timestamp, timestamp)
    assert window.current_window == 1


@mark.parametrize("txbuf", [0, -1, 101, 255])
def test_invalid_reports_reset_controller(txbuf: int):
    window = MAVFTPUploadWindow(20)
    for timestamp in range(20):
        window.update(100, timestamp, timestamp)
    assert window.update(txbuf, 20, 20) == 1
    assert window.txbuf_low_watermark is None
    assert window.update(100, 21, 21) == 5


def test_status_gaps_restart_at_baseline():
    window = MAVFTPUploadWindow(20)
    for timestamp in range(20):
        window.update(100, timestamp, timestamp)
    assert window.update(100, 19, 25) == 1
    assert window.update(100, 26, 26) == 5
    assert window.update(100, 40, 40) == 5


@mark.parametrize("maximum", [1, 3, 11, 20, 256])
def test_configured_maximum_caps_baseline_and_growth(maximum: int):
    window = MAVFTPUploadWindow(maximum)
    for timestamp in range(100):
        assert 1 <= window.update(100, timestamp, timestamp) <= maximum
    assert window.current_window == min(maximum, 20)
