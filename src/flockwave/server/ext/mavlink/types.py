"""Types commonly used throughout the MAVLink module."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
    ContextManager,
    Literal,
    Protocol,
    TypeAlias,
    overload,
)

if TYPE_CHECKING:
    from .channel import MAVLinkMessageChannelFactory
    from .driver import MAVLinkUAV
    from .network import MAVLinkNetwork


__all__ = (
    "MAVLinkFlightModeNumbers",
    "MAVLinkMessage",
    "MAVLinkMessageMatcher",
    "MAVLinkMessageRoute",
    "MAVLinkMessageRoutingTable",
    "MAVLinkMessageSpecification",
    "PacketBroadcasterFn",
    "PacketSenderFn",
    "UAVBoundPacketSenderFn",
    "spec",
)


MAVLinkFlightModeNumbers: TypeAlias = tuple[int, int, int]
"""Type specification for a (base mode, main mode, submode) flight mode triplet
used in MAVLink.
"""

MAVLinkMessage: TypeAlias = Any
"""Type specification for messages parsed by the MAVLink parser. Unfortunately
we cannot refer to an exact Python class here because that depends on the
dialect that we will be parsing.
"""

MAVLinkMessageMatcher: TypeAlias = (
    dict[str, Any] | Callable[[MAVLinkMessage], bool] | None
)
"""Type specification for MAVLink message matchers. A message matcher is either
`None` (meaning to match all messages), a dictionary containing the required
field name-value pairs in a message that we need to consider the message to
be a match, or a callable that takes a MAVLinkMessage and returns `True` if
the message is a match.
"""

MAVLinkMessageRoute: TypeAlias = Literal["rtk", "rc", "show"]
"""Type alias for the different routes that a message can be sent to (if the message is
not sent directly to a specific connection. `rtk` is the route for RTK corrections;
`rc` is the route for RC override messages; `show` is the route for messages that are
related to the start time, authorization state or time axis configuration of the drones
in a drone light show.
"""

MAVLinkMessageRoutingTable: TypeAlias = Mapping[MAVLinkMessageRoute, Sequence[int]]
"""Type alias for the routing table that specifies where the individual message routes
should be directed to. Each entry in the routing table is either the index of a single
connection or a sequence of connection indices.
"""

MAVLinkMessageSpecification: TypeAlias = tuple[str, dict[str, Any]]
"""Type specification for MAVLink message specifications. A message specification
is a tuple containing the message type and a dictionary of field name-value
pairs. These are used to construct new MAVLink messages.
"""

PacketBroadcasterFn: TypeAlias = Callable[..., Awaitable[None]]
"""Type specification for the broadcast_packet() function of a MAVLinkNetwork object."""


class PacketSenderFn(Protocol):
    """Type specification for the send_packet() function of a MAVLinkNetwork_
    bject.

    See the documentation in `MAVLinkNetwork.send_packet()` for more details.
    """

    @overload
    def __call__(
        self,
        spec: MAVLinkMessageSpecification,
        target: MAVLinkUAV,
        *,
        channel: str | None = None,
    ) -> Awaitable[None]: ...

    @overload
    def __call__(
        self,
        spec: MAVLinkMessageSpecification,
        target: MAVLinkUAV,
        *,
        wait_for_response: tuple[str, MAVLinkMessageMatcher],
        channel: str | None = None,
    ) -> Awaitable[MAVLinkMessage]: ...

    @overload
    def __call__(
        self,
        spec: MAVLinkMessageSpecification,
        target: MAVLinkUAV,
        *,
        wait_for_one_of: dict[str, MAVLinkMessageSpecification],
        channel: str | None = None,
    ) -> Awaitable[tuple[str, MAVLinkMessage]]: ...


class UAVBoundPacketSenderFn(Protocol):
    """Type specification for the send_packet() function of a MAVLinkUAV_
    object.

    See the documentation in `MAVLinkUAV.send_packet()` for more details.
    """

    @overload
    def __call__(
        self,
        spec: MAVLinkMessageSpecification,
        *,
        channel: str | None = None,
    ) -> Awaitable[None]: ...

    @overload
    def __call__(
        self,
        spec: MAVLinkMessageSpecification | None,
        *,
        wait_for_response: tuple[str, MAVLinkMessageMatcher],
        channel: str | None = None,
    ) -> Awaitable[MAVLinkMessage]: ...

    @overload
    def __call__(
        self,
        spec: MAVLinkMessageSpecification | None,
        *,
        wait_for_one_of: dict[str, MAVLinkMessageSpecification],
        channel: str | None = None,
    ) -> Awaitable[tuple[str, MAVLinkMessage]]: ...


class _MAVLinkMessageSpecificationFactory:
    """Convenience constructor for MAVLink message specifications."""

    def __init__(self):
        self._cache = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError

        name = name.upper()
        func = self._cache.get(name)
        if not func:
            self._cache[name] = func = partial(self._match, name)
        return func

    @staticmethod
    def _match(name, *args, **kwds):
        if args:
            if kwds:
                raise RuntimeError(
                    "mixing function matchers with keyword arguments not supported"
                )
            if len(args) > 1:
                raise RuntimeError("only one matcher function is supported")
            return (name, args[0])
        else:
            return (name, kwds)


spec = _MAVLinkMessageSpecificationFactory()


class MAVLinkExtensionAPI(Protocol):
    """Interface specification of the API exposed by the `mavlink` extension."""

    async def broadcast_packet(self, spec: MAVLinkMessageSpecification) -> None: ...
    def find_network_by_id(self, id: str) -> MAVLinkNetwork | None: ...
    def use_mavlink_message_channel_factory(
        self,
        factory: MAVLinkMessageChannelFactory,
    ) -> ContextManager[None]: ...
