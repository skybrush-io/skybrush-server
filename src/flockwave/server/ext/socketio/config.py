"""Configuration model of the `socketio` extension."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, WithJsonSchema

from flockwave.server.utils.json_schema import enum_json_schema

__all__ = ("DEFAULT_PROTOCOLS", "SocketIOConfig", "SocketIOProtocolCode")


SocketIOProtocolCode = Literal["socketio-v4", "socketio-v5"]
"""Type of the identifiers of the supported Socket.IO protocols in the
configuration.
"""


DEFAULT_PROTOCOLS: tuple[SocketIOProtocolCode, ...] = ("socketio-v4", "socketio-v5")
"""Socket.IO protocols that are enabled by default."""


class SocketIOConfig(BaseModel):
    """Configuration model for the socketio extension."""

    protocols: Annotated[
        list[SocketIOProtocolCode],
        WithJsonSchema(
            {
                "type": "array",
                "format": "checkbox",
                "uniqueItems": True,
                "items": enum_json_schema(
                    {"socketio-v4": "Socket.IO v4", "socketio-v5": "Socket.IO v5"}
                ),
            }
        ),
    ] = Field(
        default_factory=lambda: list(DEFAULT_PROTOCOLS),
        title="Enabled protocols",
        description="Socket.IO protocol versions that clients may connect with.",
        json_schema_extra={"default": list(DEFAULT_PROTOCOLS)},
    )
