"""Configuration model of the `ssdp` extension."""

from typing import Any

from pydantic import Field

from flockwave.server.ports import OptionalPort, suggested_port_json_schema
from flockwave.server.utils.json_schema import FormSchemaModel

__all__ = ("SSDPConfig",)


def _label_json_schema(schema: dict[str, Any]) -> None:
    # The default label is the name of the running server. The schema is
    # generated on demand and shows the current name. The extension module
    # imports this module, which is why the import happens here.
    from .extension import app

    schema["default"] = app.config.get("SERVER_NAME") if app else ""
    schema["propertyOrder"] = 10


class SSDPConfig(FormSchemaModel):
    """Configuration model for the ssdp extension."""

    label: str | None = Field(
        default=None,
        title="Service name",
        description=(
            "Tick the checkbox to override the default service name used in "
            "UPnP/SSDP announcements"
        ),
        json_schema_extra=_label_json_schema,
    )
    """Service name in the UPnP/SSDP announcements; ``None`` means the name of
    the server. The ``SKYBRUSH_SSDP_LABEL`` environment variable overrides it.
    """

    multicast_group: str = Field(
        default="239.255.255.250",
        title="Multicast group",
        description=(
            "Multicast group to join when listening for UPnP/SSDP discovery "
            "requests. Tick the checkbox to override the default multicast "
            "group."
        ),
        json_schema_extra={"required": False, "propertyOrder": 20},
    )

    port: OptionalPort = Field(
        default=None,
        title="Port",
        description=(
            "Port that the server should listen on for incoming UPnP/SSDP "
            "discovery requests. Tick the checkbox to override the default "
            "UPnP/SSDP port."
        ),
        json_schema_extra=suggested_port_json_schema("ssdp", propertyOrder=30),
    )
