"""Types commonly used throughout the MAVLink module."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from functools import partial
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    ContextManager,
    Literal,
    Protocol,
    TypeAlias,
    overload,
)

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    PlainSerializer,
    WithJsonSchema,
    field_validator,
)
from pydantic.json_schema import SkipJsonSchema

from flockwave.server.utils.json_schema import omit_model_title_and_description

from .enums import MAVSeverity
from .rssi import RSSIMode
from .signing import MAVLinkSigningConfiguration

if TYPE_CHECKING:
    from .channel import MAVLinkMessageChannelFactory
    from .driver import MAVLinkUAV
    from .network import MAVLinkNetwork


__all__ = (
    "CONNECTION_PRESETS",
    "DEFAULT_ROUTING",
    "MAVLinkFlightModeNumbers",
    "MAVLinkMessage",
    "MAVLinkMessageMatcher",
    "MAVLinkMessageRoute",
    "MAVLinkMessageRoutingTable",
    "MAVLinkMessageSpecification",
    "MAVLinkNetworkSpecification",
    "MAVLinkStatusTextTargetSpecification",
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


def _severity_from_json(value: Any) -> Any:
    """Converts the name of a MAVLink severity level to its numeric value and
    leaves any other value intact.
    """
    if isinstance(value, str):
        try:
            return int(MAVSeverity[value.upper()])
        except KeyError:
            raise ValueError(f"Unknown MAVLink severity: {value!r}") from None
    return value


def _severity_to_json(value: int) -> int | str:
    """Converts a numeric MAVLink severity level to its lowercase name if it has
    one.
    """
    try:
        return MAVSeverity(value).name.lower()
    except ValueError:
        return value


_Severity: TypeAlias = Annotated[
    int,
    BeforeValidator(_severity_from_json),
    PlainSerializer(_severity_to_json),
    WithJsonSchema(MAVSeverity.json_schema()),
]
"""Type of a MAVLink severity level in the configuration. Accepts the numeric
value or the name of the level, and serializes it as its lowercase name.
"""


class MAVLinkStatusTextTargetSpecification(BaseModel):
    """Object that specifies where to send MAVLink STATUSTEXT messages
    originating from a MAVLink network.
    """

    model_config = ConfigDict(
        frozen=True, json_schema_extra=omit_model_title_and_description
    )

    client: _Severity = Field(
        default=int(MAVSeverity.DEBUG),
        title="Forward to Skybrush clients above this severity",
        json_schema_extra={"default": "debug"},
    )
    """Maximum MAVLink severity level of messages to be forwarded to the
    client. MAVLink messages with a severity smaller than or equal to this
    value will be forwarded to connected clients. Set to -1 to turn off the
    forwarding of MAVLink messages to the connected clients.
    """

    server: _Severity = Field(
        default=int(MAVSeverity.NOTICE),
        title="Log in the server log above this severity",
        json_schema_extra={"default": "notice"},
    )
    """Maximum MAVLink severity level of messages to be forwarded to the
    server. MAVLink messages with a severity smaller than or equal to this
    value will be printed on the server console. Set to -1 to turn off the
    forwarding of MAVLink messages to the server console.
    """

    log_prearm: bool = Field(
        default=False,
        title="Log pre-arm messages",
        description=(
            "If enabled, the extension will log all pre-arm check errors "
            "received from the drones in this network. These messages are "
            "hidden by default as they are fairly common and can be inspected "
            "by other means."
        ),
        json_schema_extra={"format": "checkbox", "propertyOrder": 10000},
    )
    """Whether to log STATUSTEXT messages that represent the result of a failing
    pre-arm check. These messages are quite common and can be inspected by
    other means because they are stored in the appropriate UAV object. They are
    hidden by default.
    """

    DEFAULT: ClassVar[MAVLinkStatusTextTargetSpecification]
    """Special instance to denote the default settings."""


MAVLinkStatusTextTargetSpecification.DEFAULT = MAVLinkStatusTextTargetSpecification()


CONNECTION_PRESETS: dict[str, str] = {
    "default": "udp-listen://:14550?broadcast_port=14555",
    "apm-sitl": "tcp://localhost:5760",
}
"""Dictionary that resolves common connection preset aliases used in
the configuration file."""


DEFAULT_ROUTING: dict[MAVLinkMessageRoute, list[int]] = {
    "rtk": [0],
    "rc": [0],
    "show": [0],
}
"""Default routing configuration for networks."""


def _routing_entry_schema(title: str, description: str) -> dict[str, Any]:
    """Returns the JSON schema of a single entry of the routing table."""
    return {
        "type": "array",
        "format": "table",
        "title": title,
        "description": description,
        "default": [0],
        "items": {"type": "integer", "default": 0, "minimum": 0},
    }


_ROUTING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rc": _routing_entry_schema(
            "RC override",
            "Indices of the connections where RC override messages are routed "
            "to (zero-based)",
        ),
        "rtk": _routing_entry_schema(
            "RTK messages",
            "Indices of the connection where RTK correction messages are routed "
            "to (zero-based)",
        ),
        "show": _routing_entry_schema(
            "Drone show related messages",
            "Indices of the connections where drone show related messages are "
            "routed to (zero-based)",
        ),
    },
}
"""JSON schema of the routing table of a network."""


class MAVLinkNetworkSpecification(BaseModel):
    """Parameter specification for a single MAVLink network."""

    model_config = ConfigDict(
        frozen=True, json_schema_extra=omit_model_title_and_description
    )

    connections: list[str] = Field(
        default_factory=list,
        title="Connection URLs",
        description=(
            "URLs describing the connections where the server needs to listen "
            "for incoming MAVLink packets in this network. 'default' means that "
            "incoming MAVLink packets are expected on UDP port 14550 and "
            "outbound MAVLink packets are sent to UDP port 14555."
        ),
        json_schema_extra={"format": "table", "default": []},
    )
    """The connections that the MAVLink network will consist of. A MAVLink
    network may have one or more connections where MAVLink messages are
    received and sent, but a system ID appearing on one of the networks
    identifies the _same_ device as the same system ID on another network.
    In most cases, one link is the primary one and the rest are used as
    "backups".

    The list may contain any values that are accepted by the
    `create_connection()` function. Aliases from `CONNECTION_PRESETS` are
    resolved during validation.
    """

    id_format: str = Field(
        default="{0}",
        title="ID format",
        description=(
            "Python format string that determines the format of the IDs of the "
            "drones created in this network. Overrides the global ID format "
            "defined at the top level."
        ),
        # An empty override in the configuration form means that the network
        # uses the global ID format
        json_schema_extra={"default": ""},
    )
    """Python format string that receives the MAVLink system ID of a drone
    and the network ID, and returns its preferred formatted identifier that
    is used when the drone is registered in the server.
    """

    id_offset: int = Field(
        default=0,
        title="ID offset",
        description=(
            "Offset to add to the numeric ID of each drone within the network "
            "to derive its final ID. You can use it to map multiple networks "
            "with the same MAVLink ID range to different Skybrush ID ranges. "
            "Leave it at zero if you only have one MAVLink network."
        ),
    )
    """Offset to add to the system IDs of drones in the same network before
    they are sent to the ID formatter function.
    """

    network_size: int = Field(
        default=250,
        title="Network size",
        description=(
            "The number of drones that can be connected to this network. "
            "System IDs from 1 to this number (inclusive) will be allocated to "
            "drones within the network."
        ),
    )
    """Number of system IDs reserved for drones in this network. The server
    will treat system IDs from 1 to ``network_size`` (inclusive) as drones in
    this network.
    """

    system_id: int = Field(
        default=254,
        ge=1,
        le=255,
        title="System ID",
        description=(
            "MAVLink system ID of the server in this network; typically IDs "
            "from 251 to 254 are reserved for ground stations."
        ),
    )
    """MAVLink system ID reserved for the ground station (the Skybrush server)."""

    routing: Annotated[
        dict[MAVLinkMessageRoute, list[NonNegativeInt]],
        WithJsonSchema(_ROUTING_SCHEMA),
    ] = Field(
        default_factory=lambda: deepcopy(DEFAULT_ROUTING),
        title="Message routing",
    )
    """Specifies where certain types of packets should be routed if the
    network has multiple connections. Routes missing from the table are
    assigned by the network itself.
    """

    rssi_mode: Annotated[RSSIMode, WithJsonSchema(RSSIMode.json_schema())] = Field(
        default=RSSIMode.RADIO_STATUS,
        description=(
            "Specifies how RSSI values are derived for the drones in this network"
        ),
    )
    """Specifies how the network will derive the RSSI (received signal strength
    indicator) value of its own drones.
    """

    signing: MAVLinkSigningConfiguration = Field(
        default=MAVLinkSigningConfiguration.DISABLED,
        title="Message signing",
    )
    """Specifies whether MAVLink packets should be signed and whether the
    connection should accept unsigned MAVLink packets.
    """

    statustext_targets: MAVLinkStatusTextTargetSpecification = Field(
        default=MAVLinkStatusTextTargetSpecification.DEFAULT,
        title="STATUSTEXT message handling",
    )
    """Specifies the severity levels of MAVLink status text messages that are
    forwarded to the server log and to the connected clients.
    """

    use_broadcast_rate_limiting: bool = Field(
        default=False,
        title="Apply rate limiting on broadcast messages",
        description=(
            "This is a workaround that should be enabled only if you have a "
            "connection without flow control and you are experiencing issues "
            "with packet loss, especially for bursty packet streams like RTK "
            "corrections."
        ),
        json_schema_extra={"format": "checkbox"},
    )
    """Whether to apply a small delay between consecutive broadcast packets
    to work around packet loss issues on links without proper flow control in
    the chain. Typically you can leave this at ``False``. Set it to ``True``
    only if you have packet loss problems and you suspect that they are caused
    by the lack of flow control. Slowing down the packet sending rate in bursts
    may help in this case.
    """

    packet_loss: SkipJsonSchema[float] = 0.0
    """Whether to simulate packet loss in this network by randomly dropping
    received and sent messages. Zero means the normal behaviour, otherwise
    it is interpreted as the probability of a lost MAVLink message. This is an
    advanced setting that the configuration form does not show.
    """

    @field_validator("connections", mode="after")
    @classmethod
    def _resolve_connection_presets(cls, value: list[str]) -> list[str]:
        return [CONNECTION_PRESETS.get(item, item) for item in value]


class MAVLinkExtensionAPI(Protocol):
    """Interface specification of the API exposed by the `mavlink` extension."""

    async def broadcast_packet(self, spec: MAVLinkMessageSpecification) -> None: ...
    def find_network_by_id(self, id: str) -> MAVLinkNetwork | None: ...
    def use_mavlink_message_channel_factory(
        self,
        factory: MAVLinkMessageChannelFactory,
    ) -> ContextManager[None]: ...
