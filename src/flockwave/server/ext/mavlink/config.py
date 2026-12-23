"""Configuration model of the MAVLink extension."""

from __future__ import annotations

from base64 import b64decode
from copy import deepcopy
from re import match, sub
from typing import Annotated, Any, ClassVar, Literal, TypeAlias

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    PlainSerializer,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from flockwave.server.utils.json_schema import (
    FormSchemaModel,
    enum_json_schema,
    omit_model_title_and_description,
)

from .autopilots import (
    PX4,
    ArduCopter,
    ArduCopterWithSkybrush,
    ArduPlane,
    ArduRover,
)
from .enums import MAVSeverity
from .errors import InvalidSigningKeyError
from .file_upload import (
    DEFAULT_MAX_FILE_UPLOAD_SIZE,
    DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS,
)
from .rssi import RSSIMode
from .types import MAVLinkMessageRoute

__all__ = (
    "AutopilotType",
    "CONNECTION_PRESETS",
    "DEFAULT_ROUTING",
    "MAVLinkConfig",
    "MAVLinkNetworkSpecification",
    "MAVLinkSigningConfiguration",
    "MAVLinkStatusTextTargetSpecification",
    "parse_signing_key",
)


def parse_signing_key(spec: str | bytes) -> bytes:
    """Parses a MAVLink signing key.

    Args:
        spec: the key as raw bytes, or as a hexadecimal or base64-encoded string.
            Spaces, dashes and colons are ignored in strings.

    Returns:
        the key as a bytes object of length 32

    Raises:
        InvalidSigningKeyError: if the key cannot be decoded or it does not
            have the right length
    """
    if isinstance(spec, bytes):
        key = spec
    else:
        stripped = sub("[- :]", "", spec.strip())
        try:
            if len(stripped) == 64 and match("^[0-9a-fA-F]*$", stripped):
                key = bytes.fromhex(stripped)
            else:
                key = b64decode(stripped)
        except Exception:
            raise InvalidSigningKeyError(
                f"Signing key {spec!r} is not a valid base64-encoded or "
                f"hexadecimal string"
            ) from None

    if len(key) != 32:
        raise InvalidSigningKeyError(
            f"MAVLink signing keys must be 32 bytes long, got {len(key)}"
        )

    return key


class MAVLinkSigningConfiguration(BaseModel):
    """Configuration of MAVLink signing on a single MAVLink network."""

    model_config = ConfigDict(
        frozen=True, json_schema_extra=omit_model_title_and_description
    )

    enabled: bool = Field(
        default=False,
        title="Enable MAVLink message signing",
        json_schema_extra={"format": "checkbox", "propertyOrder": -1000},
    )
    """Whether signing is enabled in general."""

    key: Annotated[bytes, WithJsonSchema({"type": "string"})] = Field(
        default=b"",
        title="Signing key",
        description=(
            "The key must be exactly 32 bytes long. It can be provided in "
            "hexadecimal format or as a base64-encoded string, which is "
            "identical to the format being used in Mission Planner."
        ),
        json_schema_extra={"propertyOrder": -500},
    )
    """Signing key; a bytes object of length 32 if signing is enabled, an empty
    bytes object otherwise.
    """

    sign_outbound: bool = Field(
        default=True,
        title="Sign outbound MAVLink messages if signing is enabled",
        json_schema_extra={"format": "checkbox"},
    )
    """Whether to sign outbound MAVLink messages."""

    allow_unsigned: bool = Field(
        default=False,
        title="Accept unsigned incoming messages",
        json_schema_extra={"format": "checkbox"},
    )
    """Whether to accept unsigned incoming MAVLink messages."""

    DISABLED: ClassVar[MAVLinkSigningConfiguration]
    """Special instance to denote the case when MAVLink signing is disabled."""

    @field_validator("key", mode="before")
    @classmethod
    def _parse_key(cls, value: Any, info: ValidationInfo) -> Any:
        # The key matters only when signing is enabled. An invalid key of a
        # disabled configuration is replaced with an empty key.
        if not isinstance(value, str | bytes):
            return value

        if info.data.get("enabled"):
            return parse_signing_key(value)

        try:
            return parse_signing_key(value)
        except InvalidSigningKeyError:
            return b""


MAVLinkSigningConfiguration.DISABLED = MAVLinkSigningConfiguration()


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


AutopilotType = Literal[
    "auto", "arducopter", "arduplane", "ardurover", "skybrush", "px4", "ardupilot"
]
"""Type of the values that select the flight controller firmware. ``ardupilot``
is deprecated and means the same as ``auto``. The configuration form does not
offer it.
"""

_AUTOPILOT_TYPE_SCHEMA: dict[str, Any] = enum_json_schema(
    {
        "auto": "Autodetected",
        "arducopter": ArduCopter.name,
        "arduplane": ArduPlane.name,
        "ardurover": ArduRover.name,
        "skybrush": ArduCopterWithSkybrush.name,
        "px4": PX4.name,
    }
)
"""JSON schema of the flight controller firmware setting, without the
deprecated values.
"""

_NETWORK_DEFAULT_KEYS = (
    "packet_loss",
    "routing",
    "rssi_mode",
    "statustext_targets",
    "system_id",
)
"""Top-level configuration keys that provide default values for the networks
that do not set them.
"""


class MAVLinkConfig(FormSchemaModel):
    """Configuration model for the MAVLink extension."""

    networks: dict[str, MAVLinkNetworkSpecification] = Field(
        default_factory=dict,
        title="MAVLink networks",
        json_schema_extra={
            "propertyOrder": 2000,
            "options": {"disable_properties": False},
        },
    )
    """The MAVLink networks managed by the extension, keyed by their IDs and
    sorted by the IDs. A ``null`` value in the configuration removes a network
    defined in the default configuration.
    """

    id_format: str = Field(
        default="",
        title="ID format",
        description=(
            "Python format string that determines the format of the IDs of the "
            "drones created by the extension. May be overridden in each network."
        ),
        json_schema_extra={"propertyOrder": 0},
    )
    """Default ID format of the networks that do not set their own. An empty
    string means ``{0}`` for a single network and ``{1}:{0}`` for multiple
    networks.
    """

    custom_mode: Annotated[
        Annotated[int, Field(ge=0, le=255)] | None,
        WithJsonSchema({"type": "integer", "minimum": 0, "maximum": 255}),
    ] = Field(
        default=None,
        title="Enforce MAVLink custom flight mode",
        description=(
            "MAVLink custom flight mode number to switch drones to when they "
            "are discovered the first time. 127 is the mode number of the drone "
            "show mode for Skybrush-compatible MAVLink-based drones. Refer to "
            "the documentation of your autopilot for more details."
        ),
        # The configuration form offers 127 when the user switches the setting on
        json_schema_extra={"required": False, "default": 127, "propertyOrder": 10000},
    )
    """MAVLink custom flight mode number to switch drones to when they are
    discovered the first time; ``None`` leaves the flight mode intact.
    """

    rssi_mode: Annotated[
        RSSIMode,
        WithJsonSchema(
            RSSIMode.json_schema(
                description=(
                    "Specifies how RSSI values are derived for the drones. May be "
                    "overridden in each network."
                ),
                propertyOrder=11000,
            )
        ),
    ] = RSSIMode.RADIO_STATUS
    """Default RSSI mode of the networks that do not set their own."""

    assume_data_streams_configured: bool = Field(
        default=False,
        title="Assume that MAVLink packet streams are configured",
        description=(
            "If enabled, the driver will assume that the MAVLink data streams "
            "are already configured and will not attempt to configure them "
            "automatically. This speeds up the initialization sequence when you "
            "have thousands of drones."
        ),
        json_schema_extra={"format": "checkbox", "propertyOrder": 12000},
    )
    """Whether the driver may skip the configuration of the MAVLink data
    streams of the drones.
    """

    autopilot_type: Annotated[AutopilotType, WithJsonSchema(_AUTOPILOT_TYPE_SCHEMA)] = (
        Field(
            default="auto",
            title="Flight controller firmware",
            json_schema_extra={"propertyOrder": 13000},
        )
    )
    """The flight controller firmware of the drones; ``auto`` detects it from
    the heartbeats of the drones.
    """

    use_bulk_parameter_uploads: bool = Field(
        default=False,
        title="Use bulk parameter uploads",
        description=(
            "If enabled, the driver will use bulk parameter uploads instead of "
            "individual parameter uploads. This can speed up the parameter "
            "upload process, especially for large numbers of parameters. "
            "Requires support from the flight controller; currently supported "
            "by ArduPilot only."
        ),
        json_schema_extra={"format": "checkbox", "propertyOrder": 14000},
    )
    """Whether to upload parameters in bulk instead of one by one."""

    max_file_upload_size: NonNegativeInt = Field(
        default=DEFAULT_MAX_FILE_UPLOAD_SIZE,
        title="Maximum file upload size",
        description=(
            "Maximum size of a file that can be uploaded to a drone via MAVFTP, "
            "in bytes."
        ),
        json_schema_extra={"propertyOrder": 15000},
    )
    """Maximum size of a file that can be uploaded to a drone via MAVFTP, in
    bytes.
    """

    max_pending_file_upload_operations: int = Field(
        default=DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS,
        ge=1,
        le=64,
        title="Maximum MAVFTP upload packets in flight",
        description=(
            "Maximum number of unacknowledged upload packets per drone. The "
            "window adapts gradually to smoothed RADIO_STATUS.txbuf (free "
            "transmit-buffer percentage) values if these packets are provided "
            "by the primary communication channel of the drone."
        ),
        json_schema_extra={"propertyOrder": 16000},
    )
    """Maximum number of unacknowledged MAVFTP upload packets per drone."""

    packet_loss: SkipJsonSchema[float | None] = None
    """Default simulated packet loss of the networks that do not set their own.
    This is an advanced setting that the configuration form does not show.
    """

    routing: SkipJsonSchema[dict[MAVLinkMessageRoute, list[NonNegativeInt]] | None] = (
        None
    )
    """Default routing table of the networks that do not set their own. The
    configuration form does not show it.
    """

    statustext_targets: SkipJsonSchema[MAVLinkStatusTextTargetSpecification | None] = (
        None
    )
    """Default STATUSTEXT message handling of the networks that do not set their
    own. The configuration form does not show it.
    """

    system_id: SkipJsonSchema[Annotated[int, Field(ge=1, le=255)] | None] = None
    """Default MAVLink system ID of the server in the networks that do not set
    their own. The configuration form does not show it.
    """

    @model_validator(mode="before")
    @classmethod
    def _apply_network_defaults(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        if "connections" in data:
            raise ValueError(
                "The top-level 'connections' key is not supported any more; "
                "move it under 'networks.mav'"
            )

        networks = data.get("networks")
        if not isinstance(networks, dict):
            return data

        networks = {key: spec for key, spec in networks.items() if spec is not None}
        default_id_format = data.get("id_format") or (
            "{1}:{0}" if len(networks) > 1 else "{0}"
        )

        for key, spec in networks.items():
            if not isinstance(spec, dict):
                continue

            spec = dict(spec)

            # The configuration form submits an empty string for an unset
            # override. It means the same as a missing value.
            if not spec.get("id_format"):
                spec["id_format"] = default_id_format

            for default_key in _NETWORK_DEFAULT_KEYS:
                value = data.get(default_key)
                if default_key not in spec and value is not None:
                    spec[default_key] = value

            networks[key] = spec

        return {**data, "networks": networks}

    @field_validator("networks", mode="after")
    @classmethod
    def _sort_networks(
        cls, value: dict[str, MAVLinkNetworkSpecification]
    ) -> dict[str, MAVLinkNetworkSpecification]:
        # Networks get their integer indices in this order. Sorting keeps the
        # indices stable across restarts.
        return dict(sorted(value.items()))
