"""Configuration model of the `http_server` extension."""

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from flockwave.server.ports import OptionalPort, suggested_port_json_schema
from flockwave.server.utils.json_schema import FormSchemaModel

__all__ = ("HTTPServerConfig", "SERVICE")


SERVICE: str = "http"
"""Name of the service that we use to derive a default port number."""


class HTTPServerConfig(FormSchemaModel):
    """Configuration model for the http_server extension."""

    host: str = Field(
        default="localhost",
        title="Host",
        description=(
            "IP address of the host that the server should listen on. Use "
            "an empty string to listen on all interfaces, or 127.0.0.1 to "
            "listen on localhost only"
        ),
        json_schema_extra={"propertyOrder": 10},
    )

    port: OptionalPort = Field(
        default=None,
        title="Port",
        description=(
            "Port that the server should listen on. Untick the checkbox to "
            "let the server derive the port number from its own base port."
        ),
        json_schema_extra=suggested_port_json_schema(SERVICE, propertyOrder=20),
    )

    certfile: str | None = Field(
        default=None,
        title="Certificate file",
        description=(
            "Full path to the certificate file that the server should use for "
            "HTTPS connections"
        ),
    )

    keyfile: str | None = Field(
        default=None,
        title="Private key file",
        description=(
            "Full path to the private key file corresponding to the certificate"
        ),
    )

    websocket_max_message_size: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
        title="Max WebSocket message size",
        description=(
            "Maximum size of a single WebSocket message in bytes. Used only for "
            "clients that connect to the server via WebSocket."
        ),
        json_schema_extra={"required": False},
    )

    startup_delay: SkipJsonSchema[float] = Field(default=0, ge=0)
    """Number of seconds to wait before the server starts responding to
    requests. This is a workaround that the configuration form does not show;
    see `run()` for details.
    """
