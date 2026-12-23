from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from wrapt import ObjectProxy

if TYPE_CHECKING:
    from flockwave.protocols.mavlink.types import (
        MAVLinkSigningInterface,
        MinimalMAVLinkInterface,
    )

__all__ = ("SignatureTimestampSynchronizer",)


class SignatureTimestampSynchronizer:
    """Helper object to synchronize MAVLink signing timestamps between
    multiple MAVLinkSigning_ objects.

    This object keeps track of a common timestamp that is only ever allowed to
    move forward. MAVLinkSigning_ objects can be wrapped by a special-purpose
    object proxy instance that overrides the `timestamp` property with a getter
    and setter that returns and updates the common timestamp instead of the
    individual timestamp of the MAVLinkSigning_ object.
    """

    _timestamp: int
    """Common timestamp for each of the MAVLinkSigning_ objects wrapped by
    this synchronizer instance.
    """

    class TimestampProxy(ObjectProxy):
        def __init__(
            self,
            wrapped: MAVLinkSigningInterface,
            getter: Callable[[], int],
            updater: Callable[[int], None],
        ):
            self._self_getter = getter
            self._self_updater = updater
            super().__init__(wrapped)

        @property
        def timestamp(self) -> int:
            return self._self_getter()

        @timestamp.setter
        def timestamp(self, value: int) -> None:
            return self._self_updater(value)

    def __init__(self, initial: int = 0):
        """Constructor.

        Arguments:
            initial: the initial timestamp to use by the synchronizer
        """
        self._timestamp = initial

    def _get_timestamp(self) -> int:
        """Returns the timestamp in this object."""
        return self._timestamp

    def _update_timestamp(self, value: int) -> None:
        """Updates the timestamp in this object if it is smaller than the given
        value. Leaves the timestamp intact otherwise.
        """
        if self._timestamp < value:
            self._timestamp = value

    @property
    def timestamp(self) -> int:
        return self._get_timestamp()

    def patch(self, mavlink: MinimalMAVLinkInterface) -> None:
        """Patches a MAVLink object to use a synchronized signature timestamp."""
        mavlink.signing = self.wrap(mavlink.signing)

    def wrap(self, signing_state: MAVLinkSigningInterface) -> MAVLinkSigningInterface:
        """Wraps an existing MAVLinkSigning_ object with an object proxy that
        overrides the timestamp to correspond to the common timestamp in this
        timestamp synchronizer class.
        """
        self._update_timestamp(signing_state.timestamp)
        proxy = self.TimestampProxy(
            signing_state, self._get_timestamp, self._update_timestamp
        )
        return cast("MAVLinkSigningInterface", proxy)
