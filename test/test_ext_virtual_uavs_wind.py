from math import atan2, cos, degrees, exp, hypot, radians, sin
from random import Random
from statistics import fmean, pstdev

from flockwave.gps.vectors import GPSCoordinate
from pytest import approx, raises

from flockwave.server.ext.virtual_uavs.config import VirtualUAVsConfig
from flockwave.server.ext.virtual_uavs.driver import VirtualUAVDriver
from flockwave.server.ext.virtual_uavs.extension import VirtualUAVProviderExtension
from flockwave.server.ext.virtual_uavs.wind import (
    OrnsteinUhlenbeckProcess,
    SimulatedWind,
    VirtualWindSensor,
)


def angle_difference(a: float, b: float) -> float:
    """Returns the signed difference of two angles in degrees, in [-180, 180)."""
    return (a - b + 180) % 360 - 180


def test_ou_process_without_noise_decays_exponentially():
    process = OrnsteinUhlenbeckProcess(2, 0, 10, rng=Random(1), value=12)

    assert process.advance(10) == approx(2 + 10 * exp(-1))
    assert process.advance(0) == approx(2 + 10 * exp(-1))
    assert process.advance(-5) == approx(2 + 10 * exp(-1))


def test_ou_process_rejects_non_positive_time_constant():
    with raises(ValueError):
        OrnsteinUhlenbeckProcess(0, 1, 0, rng=Random(1))


def test_ou_process_stationary_distribution():
    process = OrnsteinUhlenbeckProcess(5, 2, 1, rng=Random(42))
    values = [process.advance(0.5) for _ in range(20000)]

    assert fmean(values) == approx(5, abs=0.15)
    assert pstdev(values) == approx(2, abs=0.15)


def test_simulated_wind_stays_around_mean():
    wind = SimulatedWind(speed=6, direction=350, rng=Random(7))
    samples = [wind.sample(float(t)) for t in range(7200)]
    speeds = [speed for speed, _ in samples]
    offsets = [angle_difference(direction, 350) for _, direction in samples]

    assert wind.mean_speed == 6
    assert wind.mean_direction == 350
    assert min(speeds) >= 0
    assert fmean(speeds) == approx(6, abs=0.5)
    assert all(abs(offset) < 75 for offset in offsets)
    assert fmean(offsets) == approx(0, abs=8)

    # The wind must actually change over time
    assert pstdev(speeds) > 0.5
    assert pstdev(offsets) > 5


def test_simulated_wind_changes_smoothly():
    wind = SimulatedWind(speed=4, direction=270, rng=Random(3))
    samples = [wind.sample(t * 0.2) for t in range(1000)]

    for (speed1, dir1), (speed2, dir2) in zip(samples, samples[1:]):
        assert abs(speed2 - speed1) < 1
        assert abs(angle_difference(dir2, dir1)) < 10


def test_simulated_wind_does_not_change_without_elapsed_time():
    wind = SimulatedWind(rng=Random(5))
    first = wind.sample(100)

    assert wind.sample(100) == first
    assert wind.sample(99) == first

    # Going back in time must not make the next step longer
    assert wind.sample(100) == first


def test_simulated_wind_never_has_negative_speed():
    wind = SimulatedWind(speed=0, rng=Random(11))

    assert all(wind.sample(float(t))[0] >= 0 for t in range(1000))


def to_vector(speed: float, direction: float) -> tuple[float, float]:
    """Converts a wind speed and direction to North and East components."""
    return speed * cos(radians(direction)), speed * sin(radians(direction))


def test_wind_sensors_report_different_but_close_estimates():
    rng = Random(13)
    wind = SimulatedWind(speed=8, direction=90, rng=rng)
    sensors = [VirtualWindSensor(wind, rng=rng) for _ in range(50)]

    for t in range(0, 600, 30):
        speed, direction = wind.sample(t)
        north, east = to_vector(speed, direction)
        estimates = [sensor.measure(t) for sensor in sensors]
        vectors = [to_vector(e.speed, e.direction) for e in estimates]

        # Each sensor has its own error, and the error is small. The error is
        # checked in vector form because the direction error grows when the
        # wind is weak.
        assert len({(e.speed, e.direction) for e in estimates}) == len(estimates)
        for n, e in vectors:
            assert hypot(n - north, e - east) < 1.8

        # The vector average of the estimates is close to the shared wind
        mean_north = fmean(n for n, _ in vectors)
        mean_east = fmean(e for _, e in vectors)
        assert hypot(mean_north, mean_east) == approx(speed, abs=0.3)
        assert angle_difference(
            degrees(atan2(mean_east, mean_north)), direction
        ) == approx(0, abs=3)


def test_virtual_uav_reports_wind_if_driver_has_wind():
    driver = VirtualUAVDriver()
    driver.wind = SimulatedWind(speed=5, direction=180, rng=Random(17))
    uav = driver.create_uav("01", home=GPSCoordinate(lat=0, lon=0))

    uav.step(0.1)

    assert uav.status.wind is not None
    assert uav.status.wind.speed > 0


def test_virtual_uav_does_not_report_wind_if_driver_has_no_wind():
    driver = VirtualUAVDriver()
    uav = driver.create_uav("01", home=GPSCoordinate(lat=0, lon=0))

    uav.step(0.1)

    assert uav.status.wind is None


def test_extension_configures_wind():
    extension = VirtualUAVProviderExtension()
    driver = VirtualUAVDriver()

    extension.configure_driver(driver, VirtualUAVsConfig.model_validate({}))
    assert driver.wind is not None
    assert driver.wind.mean_speed == 4
    assert driver.wind.mean_direction == 270

    extension.configure_driver(
        driver,
        VirtualUAVsConfig.model_validate({"wind": {"speed": 10, "direction": 45}}),
    )
    assert driver.wind is not None
    assert driver.wind.mean_speed == 10
    assert driver.wind.mean_direction == 45

    extension.configure_driver(
        driver, VirtualUAVsConfig.model_validate({"wind": {"enabled": False}})
    )
    assert driver.wind is None

    extension.configure_driver(driver, VirtualUAVsConfig.model_validate({"wind": True}))
    assert driver.wind is not None
    assert driver.wind.mean_speed == 4

    extension.configure_driver(
        driver, VirtualUAVsConfig.model_validate({"wind": False})
    )
    assert driver.wind is None

    extension.configure_driver(driver, VirtualUAVsConfig.model_validate({"wind": None}))
    assert driver.wind is None
