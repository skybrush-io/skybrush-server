"""Configuration model of the MAVLink extension."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    NonNegativeInt,
    WithJsonSchema,
    field_validator,
    model_validator,
)
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode, SkipJsonSchema

from flockwave.server.utils.json_schema import inline_json_schema_refs

from .autopilots import (
    PX4,
    ArduCopter,
    ArduCopterWithSkybrush,
    ArduPlane,
    ArduRover,
)
from .file_upload import (
    DEFAULT_MAX_FILE_UPLOAD_SIZE,
    DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS,
)
from .rssi import RSSIMode
from .types import (
    MAVLinkMessageRoute,
    MAVLinkNetworkSpecification,
    MAVLinkStatusTextTargetSpecification,
)

__all__ = ("AutopilotType", "MAVLinkConfig")


AutopilotType = Literal[
    "auto", "arducopter", "arduplane", "ardurover", "skybrush", "px4", "ardupilot"
]
"""Type of the values that select the flight controller firmware. ``ardupilot``
is deprecated and means the same as ``auto``. The configuration form does not
offer it.
"""

_AUTOPILOT_TYPE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "enum": ["auto", "arducopter", "arduplane", "ardurover", "skybrush", "px4"],
    "options": {
        "enum_titles": [
            "Autodetected",
            ArduCopter.name,
            ArduPlane.name,
            ArduRover.name,
            ArduCopterWithSkybrush.name,
            PX4.name,
        ]
    },
}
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


class MAVLinkConfig(BaseModel):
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

    @classmethod
    def model_json_schema(
        cls,
        by_alias: bool | None = None,
        ref_template: str = "#/$defs/{model}",
        schema_generator: type[GenerateJsonSchema] = GenerateJsonSchema,
        mode: JsonSchemaMode = "validation",
        *,
        union_format: Literal["any_of", "primitive_type_array"] = "any_of",
    ) -> dict[str, Any]:
        # The configuration forms of Skybrush clients need every subschema
        # inline. Pydantic would place the network model in $defs.
        schema = super().model_json_schema(
            by_alias=by_alias,
            ref_template=ref_template,
            schema_generator=schema_generator,
            mode=mode,
            union_format=union_format,
        )
        return inline_json_schema_refs(schema)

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
