from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import ExitStack, contextmanager
from math import inf
from typing import Any

from flockwave.concurrency import CancellableTaskGroup
from trio import Nursery, TooSlowError, fail_after, open_nursery, sleep_forever
from trio_util import periodic

from flockwave.server.ext.base import Extension
from flockwave.server.ext.clocks import ClocksExtensionAPI
from flockwave.server.ext.events import Dispatcher, EventsExtensionAPI
from flockwave.server.ext.signals import SignalsExtensionAPI
from flockwave.server.model.clock import Clock
from flockwave.server.show import ShowSpecification, SkybrushBinaryShowFile
from flockwave.server.tasks import wait_for_dict_items, wait_until

from .clock import ClockSynchronizationHandler, ShowClock, ShowEndClock
from .config import DroneShowConfiguration, LightConfiguration, StartMethod
from .encoding import ShowEncodingHook, encode_show
from .logging import ShowUploadLoggingMiddleware

__all__ = ("construct", "dependencies", "description")


class DroneShowExtension(Extension):
    """Extension that prepares the server to be able to manage drone shows.

    The extension provides three signals via the `signals` extension; `show:start`
    is emitted when the show starts, `show:config_updated` is emitted when
    the configuration of the show startup changes, and `show:lights_updated` is
    emitted when the configuration of the LED lights on the drones changes. The
    latter two receive a keyword argument named `config` that contains the new
    configuration.

    The extension also dispatches a `show:config` event via the `events`
    extension when the configuration of the show startup changes and a
    `show:lights` event when the configuration of the LED lights changes.
    Clients subscribed to these events with `EVT-SUB` receive them in `EVT-INF`
    notifications and may then query the new state with `SHOW-CFG` or
    `SHOW-LIGHTS`.
    """

    _clock: ShowClock | None
    _clock_sync: ClockSynchronizationHandler
    _clock_sync_deferred: bool
    """Whether a change of the clock settings of the show was deferred because
    the show clock was beyond the point of no return.
    """
    _end_clock: ShowEndClock | None
    _end_clock_sync: ClockSynchronizationHandler

    _encoding_hooks: list[ShowEncodingHook]
    _log_middleware: ShowUploadLoggingMiddleware | None

    _nursery: Nursery | None
    _show_tasks: CancellableTaskGroup | None

    _config_events: Dispatcher | None
    """Dispatcher for the `show:config` event."""

    _lights_events: Dispatcher | None
    """Dispatcher for the `show:lights` event."""

    def __init__(self):
        super().__init__()

        self._clock = None
        self._clock_sync = ClockSynchronizationHandler()
        self._clock_sync_deferred = False

        self._end_clock = None
        self._end_clock_sync = ClockSynchronizationHandler()

        self._encoding_hooks = []
        self._log_middleware = None

        self._nursery = None
        self._show_tasks = None

        self._config = DroneShowConfiguration()
        self._lights = LightConfiguration()

        self._config_events = None
        self._lights_events = None

    def exports(self) -> dict[str, Any]:
        return {
            "encode_show": self._encode_show,
            "get_clock": self._get_clock,
            "get_configuration": self._get_configuration,
            "get_last_uploaded_show_metadata": self._get_last_uploaded_show_metadata,
            "get_light_configuration": self._get_light_configuration,
            "use_encoding_hook": self._use_encoding_hook,
        }

    def handle_SHOW_CFG(self, message, sender, hub):
        return hub.create_response_or_notification(
            body={"configuration": self._config.json}, in_response_to=message
        )

    def handle_SHOW_LIGHTS(self, message, sender, hub):
        return hub.create_response_or_notification(
            body={"configuration": self._lights.json}, in_response_to=message
        )

    def handle_SHOW_SETCFG(self, message, sender, hub):
        try:
            config = message.body.get("configuration", {})

            # If the "config" object contains a key named "start", and it has
            # no sub-key named "clock", it means that we are working with an
            # older version of Skybrush Live that did not have support for
            # MIDI timecode. In this case, we assume that the clock is explicitly
            # set to None.
            #
            # Similarly, if the "start" object contains a key named "authorized"
            # but no key named "authorizationScope", it means that we are working
            # with an older version of Skybrush Live that did not have support for
            # authorization scopes. In this case, we assume that the authorization
            # scope is set to "live" if the show is authorized to start and
            # "none" otherwise.
            if (
                isinstance(config, dict)
                and "start" in config
                and isinstance(config["start"], dict)
            ):
                start_settings = config["start"]
                if "clock" not in start_settings:
                    config["start"]["clock"] = None
                if (
                    "authorized" in start_settings
                    and "authorizationScope" not in start_settings
                ):
                    authorized = bool(start_settings["authorized"])
                    config["start"]["authorizationScope"] = (
                        "live" if authorized else "none"
                    )

            self._config.update_from_json(config)
            return hub.acknowledge(message)
        except Exception as ex:
            return hub.acknowledge(message, outcome=False, reason=str(ex))

    def handle_SHOW_SETLIGHTS(self, message, sender, hub):
        try:
            self._lights.update_from_json(message.body.get("configuration", {}))
            return hub.acknowledge(message)
        except Exception as ex:
            return hub.acknowledge(message, outcome=False, reason=str(ex))

    async def run(self, app, configuration, logger):
        assert self.log is not None

        self._clock = ShowClock()
        self._end_clock = ShowEndClock()

        self._clock_sync.log = logger
        self._end_clock_sync.log = logger

        handlers = {
            "SHOW-CFG": self.handle_SHOW_CFG,
            "SHOW-LIGHTS": self.handle_SHOW_LIGHTS,
            "SHOW-SETCFG": self.handle_SHOW_SETCFG,
            "SHOW-SETLIGHTS": self.handle_SHOW_SETLIGHTS,
        }

        self._config.start_method = StartMethod(
            configuration.get("default_start_method", "rc")
        )

        try:
            point_of_no_return_seconds = int(
                configuration.get("point_of_no_return_seconds", -10)
            )
        except ValueError:
            self.log.warning(
                "Invalid value for 'point_of_no_return_seconds' in configuration, "
                "using default value of -10 seconds"
            )
            point_of_no_return_seconds = -10

        self._clock_sync.point_of_no_return_seconds = point_of_no_return_seconds

        self.log.info(
            "Default show start method: %s", self._config.start_method.describe()
        )
        self.log.info(
            "Timecode synchronization suspends at T = %d seconds while the show "
            "is authorized to start",
            point_of_no_return_seconds,
        )

        async with open_nursery() as self._nursery:
            assert self._nursery is not None

            self._log_middleware = ShowUploadLoggingMiddleware(self.log)
            self._show_tasks = CancellableTaskGroup(self._nursery)

            with ExitStack() as stack:
                events = app.import_api("events", EventsExtensionAPI)
                self._config_events = stack.enter_context(events.use("show:config"))
                self._lights_events = stack.enter_context(events.use("show:lights"))
                stack.enter_context(
                    self._config.updated_v2.connected_to(
                        self._on_config_updated,
                        sender=self._config,
                    )
                )
                stack.enter_context(
                    self._lights.updated.connected_to(
                        self._on_lights_updated,
                        sender=self._lights,
                    )
                )
                stack.enter_context(
                    self._clock.started.connected_to(
                        self._on_show_clock_changed,
                        sender=self._clock,
                    )
                )
                stack.enter_context(
                    self._clock.stopped.connected_to(
                        self._on_show_clock_changed,
                        sender=self._clock,
                    )
                )
                stack.enter_context(
                    self._clock.changed.connected_to(
                        self._on_show_clock_changed,
                        sender=self._clock,
                    )
                )
                clocks = app.import_api("clocks", ClocksExtensionAPI)
                stack.enter_context(clocks.use_clock(self._clock))
                stack.enter_context(clocks.use_clock(self._end_clock))
                stack.enter_context(app.message_hub.use_message_handlers(handlers))
                stack.enter_context(
                    app.message_hub.use_request_middleware(self._log_middleware)
                )
                stack.enter_context(self._clock_sync.use_secondary_clock(self._clock))
                stack.enter_context(
                    self._end_clock_sync.use_secondary_clock(self._end_clock)
                )
                await sleep_forever()

    async def _encode_show(self, show: ShowSpecification) -> SkybrushBinaryShowFile:
        """Encodes a show specification into Skybrush binary format.

        Args:
            show: the show specification to encode.

        Returns:
            the encoded show file
        """
        return await encode_show(show, hooks=self._encoding_hooks)

    def _get_clock(self) -> ShowClock | None:
        """Returns a reference to the show clock."""
        return self._clock

    def _get_configuration(self) -> DroneShowConfiguration:
        """Returns a copy of the current drone show configuration."""
        return self._config.clone()

    def _get_last_uploaded_show_metadata(self):
        """Returns the metadata of the last uploaded show."""
        return self._log_middleware.last_show_metadata if self._log_middleware else None

    def _get_light_configuration(self) -> LightConfiguration:
        """Returns a copy of the current LED lgiht configuration."""
        return self._lights.clone()

    @contextmanager
    def _use_encoding_hook(self, hook: ShowEncodingHook) -> Generator[None, None, None]:
        """Context manager that registers a hook function to be called during the show
        encoding process when the context is entered and unregisters it when the context
        is exited.

        Args:
            hook: the hook function to register.
        """
        self._encoding_hooks.append(hook)
        try:
            yield
        finally:
            try:
                self._encoding_hooks.remove(hook)
            except ValueError:
                # should not happen but is not a problem
                pass

    def _on_config_updated(self, sender, changed: Sequence[str]) -> None:
        """Handler that is called when the configuration of the start settings
        of the show was updated from any source.

        Args:
            changed: set of strings representing the member variables of the
                show config object which has been actually updated
        """
        assert self.app is not None
        assert self.log is not None

        # Deauthorization releases the latch at the point of no return. This
        # must happen before the clock settings below are applied: a single
        # update may deauthorize the show and change its start time.
        self._clock_sync.armed = self._config.authorized_to_start

        clock_settings_changed = any(
            prop in changed for prop in ("clock", "start_time_on_clock", "duration")
        )
        if clock_settings_changed or self._clock_sync_deferred:
            self._sync_show_clocks_to(
                self._config.clock,
                self._config.start_time_on_clock,
                self._config.duration,
            )

        # The show may have been authorized with the show clock already beyond
        # the point of no return
        self._clock_sync.check_latch()

        if self._show_tasks is not None:
            self._show_tasks.cancel_all()

            if self._should_watch_point_of_no_return:
                self._show_tasks.start_soon(self._latch_at_point_of_no_return)

            if self._should_run_countdown:
                self._show_tasks.start_soon(self._start_show_when_needed)
                self._show_tasks.start_soon(self._manage_countdown_before_start)

        self.log.info(self._config.format())

        if self._config_events:
            self._config_events.dispatch()

        assert self.app is not None
        updated_signal = self.app.import_api("signals", SignalsExtensionAPI).get(
            "show:config_updated"
        )
        updated_signal.send(self, config=self._config.clone())

    def _on_lights_updated(self, sender) -> None:
        """Handler that is called when the configuration of the LED lights was
        updated from any source.
        """
        if self._lights_events:
            self._lights_events.dispatch()

        assert self.app is not None
        updated_signal = self.app.import_api("signals", SignalsExtensionAPI).get(
            "show:lights_updated"
        )
        updated_signal.send(self, config=self._lights.clone())

    def _on_show_clock_changed(self, sender, *, delta: float | None = None) -> None:
        """Handler that is called when the show clock is started, stopped or
        adjusted.
        """
        assert self.app is not None
        changed_signal = self.app.import_api("signals", SignalsExtensionAPI).get(
            "show:clock_changed"
        )
        changed_signal.send(self)

    @property
    def _should_run_countdown(self) -> bool:
        """Returns whether the extension should run the clock countdown, given
        its current configuration.
        """
        return (
            self._config.authorized_to_start
            and self._clock is not None
            and self._clock.start_time is not None
            and self._config.start_method is StartMethod.AUTO
        )

    @property
    def _should_watch_point_of_no_return(self) -> bool:
        """Returns whether the show clock is slaved to another clock and a
        point of no return is configured for the synchronization.
        """
        return (
            self._clock is not None
            and self._clock_sync.enabled
            and self._clock_sync.primary_clock is not None
            and self._clock_sync.point_of_no_return_seconds is not None
        )

    async def _latch_at_point_of_no_return(self) -> None:
        """Latches the clock synchronization handler when the show clock runs
        past the point of no return.

        The handler also checks the latch when the primary clock changes. This
        task covers the case when the show clock simply runs past the point of
        no return without any change of the primary clock.

        The task is restarted whenever the show configuration changes. This
        also covers changes of the primary clock and of the authorization.
        """
        assert self._clock is not None

        point_of_no_return = self._clock_sync.point_of_no_return_seconds
        if point_of_no_return is None:
            return

        while True:
            # Edge-triggered waiting returns only when the clock moves from
            # before the point of no return to beyond it.
            await wait_until(
                self._clock, seconds=point_of_no_return, edge_triggered=True
            )
            self._clock_sync.check_latch()

    def _sync_show_clocks_to(
        self, clock_id: str | None, time: float | None, duration: float | None
    ) -> None:
        """Configures the clock synchronization handler such that it syncs the
        show clock to the clock with the given ID, assuming that the show clock
        must reach zero when the clock with the given ID reaches the given
        time, in seconds.

        When the clock ID is ``None``, assumes that the given time is an absolute
        start time expressed as the number of seconds since the UNIX epoch.

        Args:
            clock_id: ID of the clock to synchronize the show clock to, or
                ``None`` if we must synchronize to absolute time
            time: timestamp to synchronize the start to
            duration: expected duration of the show, in seconds
        """
        primary_clock: Clock | None

        if self._clock_sync.latched:
            # The show may be running already. The change takes effect after
            # the show is deauthorized.
            if not self._clock_sync_deferred and self.log:
                self.log.warning(
                    "Show clock is beyond the point of no return, the new start "
                    "time takes effect after the show is deauthorized"
                )
            self._clock_sync_deferred = True
            return

        self._clock_sync_deferred = False

        end_time = time if time is not None else None
        if end_time is not None and duration is not None:
            end_time += duration

        if self.app is None:
            self._clock_sync.disable_and_stop()
            self._end_clock_sync.disable_and_stop()

        elif clock_id is None:
            self._clock_sync.disable()
            self._end_clock_sync.disable()
            if self._clock is not None:
                self._clock.reference_time = time
            if self._end_clock is not None:
                self._end_clock.reference_time = end_time

        else:
            clocks = self.app.import_api("clocks", ClocksExtensionAPI)
            registry = clocks.registry
            try:
                primary_clock = registry.find_by_id(clock_id)
            except KeyError:
                primary_clock = None
                if self.log:
                    self.log.warning(
                        f"Show clock follows clock {clock_id!r}, which is not "
                        "registered. The show clock stays stopped until the "
                        "show configuration is sent again."
                    )

            if primary_clock and time is not None:
                self._clock_sync.synchronize_to(primary_clock, time)
                if end_time is not None:
                    self._end_clock_sync.synchronize_to(primary_clock, end_time)
                else:
                    self._end_clock_sync.disable_and_stop()
            else:
                self._clock_sync.disable_and_stop()
                self._end_clock_sync.disable_and_stop()

    async def _start_show_when_needed(self) -> None:
        assert self.app is not None
        assert self.log is not None
        start_signal = self.app.import_api("signals", SignalsExtensionAPI).get(
            "show:start"
        )

        assert self._clock is not None
        await wait_until(self._clock, seconds=0, edge_triggered=True)

        self._start_uavs_if_needed()
        start_signal.send(self)

        delay = int(self._clock.seconds * 1000)
        if delay >= 1:
            self.log.warning(f"Started show with a delay of {delay} ms")
        else:
            self.log.info("Started show accurately")

    async def _manage_countdown_before_start(self) -> None:
        assert self._clock is not None
        await wait_until(self._clock, seconds=-11, edge_triggered=False)

        last_seconds = -inf
        try:
            async for _ in periodic(1):
                seconds = self._clock.seconds
                if not self._should_run_countdown:
                    break
                elif last_seconds > seconds:
                    self._notify_uavs_about_countdown_state(cancelled=True)
                elif seconds > -0.5:
                    break
                else:
                    self._notify_uavs_about_countdown_state(seconds_left=-seconds)
                    last_seconds = seconds
        finally:
            # Cancel any countdowns that we may have started if the clock was
            # stopped or the authorization was revoked
            if not self._should_run_countdown:
                self._notify_uavs_about_countdown_state(cancelled=True)

    def _notify_uavs_about_countdown_state(
        self, seconds_left: float = 0, cancelled: bool = False
    ) -> None:
        assert self.app is not None
        countdown_signal = self.app.import_api("signals").get("show:countdown")
        countdown_signal.send(self, delay=seconds_left if not cancelled else None)

    def _start_uavs_if_needed(self) -> None:
        assert self.app is not None
        assert self._nursery is not None

        self._notify_uavs_about_countdown_state(seconds_left=0)

        uav_ids = (uav_id for uav_id in self._config.uav_ids if uav_id is not None)
        uavs_by_drivers = self.app.sort_uavs_by_drivers(uav_ids)
        for driver, uavs in uavs_by_drivers.items():
            results = driver.send_takeoff_signal(uavs, scheduled=True)
            self._nursery.start_soon(
                self._process_command_results_in_background, results, "start signals"
            )

    async def _process_command_results_in_background(
        self, results, what: str = "commands"
    ) -> None:
        assert self.log is not None

        try:
            with fail_after(5):
                results = await wait_for_dict_items(results)
        except TooSlowError:
            self.log.warning(
                f"Failed to send {what} to {len(results)} UAVs in 5 seconds"
            )
            return

        failed = [key for key, value in results.items() if isinstance(value, Exception)]
        if failed:
            failed = ", ".join([getattr(uav, "id", "-no-id-") for uav in failed])
            self.log.warning(f"Failed to send {what} to {failed}")


construct = DroneShowExtension
dependencies = ("clocks", "events", "signals")
description = "Support for managing drone shows"
schema = {
    "properties": {
        "default_start_method": {
            "type": "string",
            "title": "Default start method for shows",
            "enum": [StartMethod.RC.value, StartMethod.AUTO.value],
            "default": StartMethod.RC.value,
            "options": {
                "enum_titles": [StartMethod.RC.describe(), StartMethod.AUTO.describe()],
            },
        },
        "point_of_no_return_seconds": {
            "type": "number",
            "title": "Point of no return for clock synchronization (seconds)",
            "description": (
                "The number of seconds elapsed on the show clock that acts as "
                'a "point of no return" threshold. When the show is authorized '
                "to start and the show clock runs beyond this time (in seconds), "
                "the show clock stops following the external timecode. "
                "Adjusting, stopping or restarting the external timecode does "
                "not affect the show clock any more, and neither do changes of "
                "the start time. Deauthorizing the show restores the "
                "synchronization. Typically you want to set this to a negative "
                "value."
            ),
            "default": -10,
        },
    }
}
