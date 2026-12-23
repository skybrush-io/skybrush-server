"""Configuration model of the `debug` extension."""

from pydantic import BaseModel, Field

__all__ = ("DebugConfig",)


class DebugConfig(BaseModel):
    """Configuration model for the debug extension."""

    host: str = Field(
        default="localhost",
        title="Host",
        description=(
            "Hostname or IP address where the debug port should be opened. "
            "Ignored if no debug port is configured."
        ),
    )
    port: int = Field(
        default=0,
        title="Debug port",
        description=(
            "Number of the TCP port to open for debugging purposes. Zero or negative "
            "numbers disable the debug port."
        ),
    )
