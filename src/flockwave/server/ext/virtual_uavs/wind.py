"""Simulated wind for virtual drones.

The simulation has two layers. `SimulatedWind` models the wind of the
environment, shared by all virtual drones of the extension. Its speed and
direction drift randomly around a configured mean. `VirtualWindSensor` models
the wind estimate of a single drone. It adds a small, slowly changing error to
the shared wind so that the drones do not all report the same value.

Both layers use Ornstein-Uhlenbeck processes. Such a process is a random walk
that keeps getting pulled back to its mean, so the simulated values change
smoothly, stay near the mean, and never drift away permanently.
"""

from __future__ import annotations

from math import atan2, cos, degrees, exp, hypot, radians, sin, sqrt
from random import Random

from flockwave.server.model.wind import WindEstimate

__all__ = ("OrnsteinUhlenbeckProcess", "SimulatedWind", "VirtualWindSensor")


class OrnsteinUhlenbeckProcess:
    """A scalar Ornstein-Uhlenbeck process.

    The process has a mean, a standard deviation and a time constant. The
    standard deviation is that of the stationary distribution, so the value
    stays within two standard deviations of the mean about 95% of the time.
    The time constant is the time it takes for a deviation from the mean to
    decay to about 37% of its original size if no new noise arrives.
    """

    mean: float
    """The value that the process keeps returning to."""

    sigma: float
    """The standard deviation of the stationary distribution of the process."""

    tau: float
    """The time constant of the process, in seconds."""

    value: float
    """The current value of the process."""

    _rng: Random

    def __init__(
        self,
        mean: float,
        sigma: float,
        tau: float,
        *,
        rng: Random,
        value: float | None = None,
    ):
        """Constructor.

        Args:
            mean: the value that the process keeps returning to
            sigma: the standard deviation of the stationary distribution
            tau: the time constant of the process, in seconds; must be positive
            rng: the random number generator to use
            value: the initial value of the process. `None` draws it from the
                stationary distribution.
        """
        if tau <= 0:
            raise ValueError("time constant must be positive")

        self.mean = float(mean)
        self.sigma = max(float(sigma), 0.0)
        self.tau = float(tau)
        self._rng = rng
        self.value = (
            float(value) if value is not None else rng.gauss(self.mean, self.sigma)
        )

    def advance(self, dt: float) -> float:
        """Advances the process by the given amount of time.

        The update uses the exact solution of the process, so the result does
        not depend on how a time interval is split into steps.

        Args:
            dt: the time to advance by, in seconds. Non-positive values leave
                the process unchanged.

        Returns:
            the new value of the process
        """
        if dt > 0:
            decay = exp(-dt / self.tau)
            noise = self.sigma * sqrt(1 - decay * decay) * self._rng.gauss(0, 1)
            self.value = self.mean + (self.value - self.mean) * decay + noise
        return self.value


class _Clock:
    """Helper that turns absolute timestamps into elapsed times."""

    _last: float | None = None

    def elapsed(self, now: float) -> float:
        """Returns the time elapsed since the latest timestamp seen so far.

        Args:
            now: the current time, in seconds

        Returns:
            the elapsed time in seconds. Zero for the first call and when `now`
            is not later than the latest timestamp seen so far; the clock does
            not move backwards in this case.
        """
        last = self._last
        if last is None or now > last:
            self._last = now
        return now - last if last is not None and now > last else 0.0


class SimulatedWind:
    """The wind in the environment of the virtual drones.

    The wind speed and the wind direction are two independent
    Ornstein-Uhlenbeck processes. The speed changes faster than the direction.
    The model advances lazily: each call to `sample()` moves it forward to the
    given timestamp, so any number of drones can read it at their own pace.
    """

    _clock: _Clock
    _direction_offset: OrnsteinUhlenbeckProcess
    _speed: OrnsteinUhlenbeckProcess

    def __init__(
        self,
        speed: float = 4.0,
        direction: float = 270.0,
        *,
        speed_sigma: float | None = None,
        speed_tau: float = 20.0,
        direction_sigma: float = 15.0,
        direction_tau: float = 60.0,
        rng: Random | None = None,
    ):
        """Constructor.

        Args:
            speed: the mean horizontal wind speed, in [m/s]
            direction: the mean direction where the wind blows from, in [deg],
                clockwise from North
            speed_sigma: the standard deviation of the wind speed, in [m/s].
                `None` means 20% of the mean speed, but at least 0.5 m/s.
            speed_tau: the time constant of the wind speed, in seconds
            direction_sigma: the standard deviation of the wind direction, in
                [deg]
            direction_tau: the time constant of the wind direction, in seconds
            rng: the random number generator to use. `None` creates a new one.
        """
        if rng is None:
            rng = Random()

        speed = max(float(speed), 0.0)
        if speed_sigma is None:
            speed_sigma = max(0.2 * speed, 0.5)

        self._clock = _Clock()
        self._mean_direction = float(direction) % 360
        self._speed = OrnsteinUhlenbeckProcess(speed, speed_sigma, speed_tau, rng=rng)
        self._direction_offset = OrnsteinUhlenbeckProcess(
            0.0, direction_sigma, direction_tau, rng=rng
        )

    @property
    def mean_direction(self) -> float:
        """The mean direction where the wind blows from, in [deg], clockwise
        from North.
        """
        return self._mean_direction

    @property
    def mean_speed(self) -> float:
        """The mean horizontal wind speed, in [m/s]."""
        return self._speed.mean

    def sample(self, now: float) -> tuple[float, float]:
        """Advances the model to the given time and returns the current wind.

        Args:
            now: the current time, in seconds. It must use the same clock for
                all calls, e.g. `time.monotonic()`.

        Returns:
            the horizontal wind speed in [m/s] and the direction where the
            wind blows from in [deg], clockwise from North
        """
        dt = self._clock.elapsed(now)
        speed = max(self._speed.advance(dt), 0.0)
        direction = (self._mean_direction + self._direction_offset.advance(dt)) % 360
        return speed, direction


class VirtualWindSensor:
    """The wind estimator of a single virtual drone.

    The sensor reads the shared wind and adds an error to its North and East
    components. Each component of the error is an Ornstein-Uhlenbeck process
    with zero mean, so the error changes smoothly over time.
    """

    _clock: _Clock
    _error_east: OrnsteinUhlenbeckProcess
    _error_north: OrnsteinUhlenbeckProcess
    _wind: SimulatedWind

    def __init__(
        self,
        wind: SimulatedWind,
        *,
        error_sigma: float = 0.3,
        error_tau: float = 5.0,
        rng: Random | None = None,
    ):
        """Constructor.

        Args:
            wind: the shared wind that the sensor measures
            error_sigma: the standard deviation of the error of the sensor,
                along the North and East axes, in [m/s]
            error_tau: the time constant of the error of the sensor, in seconds
            rng: the random number generator to use. `None` creates a new one.
        """
        if rng is None:
            rng = Random()

        self._clock = _Clock()
        self._wind = wind
        self._error_north = OrnsteinUhlenbeckProcess(
            0.0, error_sigma, error_tau, rng=rng
        )
        self._error_east = OrnsteinUhlenbeckProcess(
            0.0, error_sigma, error_tau, rng=rng
        )

    def measure(self, now: float) -> WindEstimate:
        """Returns the wind estimate of the drone at the given time.

        Args:
            now: the current time, in seconds. It must use the same clock as
                all other calls to this sensor and to the shared wind.

        Returns:
            the estimated wind speed and direction
        """
        speed, direction = self._wind.sample(now)

        # Add the error in vector form. Adding it to the speed and the direction
        # separately would distort the estimate when the wind is weak.
        dt = self._clock.elapsed(now)
        angle = radians(direction)
        north = speed * cos(angle) + self._error_north.advance(dt)
        east = speed * sin(angle) + self._error_east.advance(dt)

        return WindEstimate(
            speed=hypot(north, east), direction=degrees(atan2(east, north)) % 360
        )
