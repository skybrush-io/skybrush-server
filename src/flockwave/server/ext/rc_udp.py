"""Extension that accepts UDP packets on a specific port and treats them as
RC channel values for a (virtual or real) RC transmitter.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from logging import Logger
from typing import TYPE_CHECKING, Annotated, Any, Literal

from flockwave.connections import create_connection
from flockwave.connections.socket import UDPListenerConnection
from flockwave.networking import format_socket_address
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema
from trio import TooSlowError, fail_after

from flockwave.server.ports import (
    OptionalPort,
    suggest_port_number_for_service,
    suggested_port_json_schema,
    use_port,
)
from flockwave.server.utils.json_schema import enum_json_schema

if TYPE_CHECKING:
    from flockwave.server.app import SkybrushServer

Decoder = Callable[[bytes], Sequence[int]]
"""Type specification for decoder functions that take a raw packet and return a
list of RC channel values
"""

SERVICE: str = "rcin"
"""Name of the service that we use to derive a default port number."""


def _lowercase(value: Any) -> Any:
    """Converts strings to lowercase and leaves other values intact."""
    return value.lower() if isinstance(value, str) else value


def _make_optional_without_default(schema: dict[str, Any]) -> None:
    """Marks a field as optional in the configuration form and removes its
    ``null`` default value, which the array widget of the form cannot show.
    """
    schema.pop("default", None)
    schema["required"] = False


class RCUDPConfig(BaseModel):
    """Configuration model for the rc_udp extension."""

    model_config = ConfigDict(validate_by_name=True)

    host: str = Field(
        default="127.0.0.1",
        title="Host",
        description=(
            "IP address of the host that the server should listen for incoming "
            "UDP datagrams. Use an empty string to listen on all interfaces, or "
            "127.0.0.1 to listen on localhost only"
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

    bytes_per_channel: Annotated[
        Literal[1, 2], WithJsonSchema({"type": "integer", "minimum": 1, "maximum": 2})
    ] = Field(
        default=2,
        alias="bytesPerChannel",
        title="Bytes per channel",
        description="Number of bytes per channel in each UDP packet",
    )

    endianness: Annotated[
        Literal["big", "little"],
        BeforeValidator(_lowercase),
        WithJsonSchema(
            enum_json_schema(
                {
                    "big": "Big endian (network byte order, MSB first)",
                    "little": "Little endian (LSB first)",
                }
            )
        ),
    ] = Field(
        default="little",
        title="Endianness",
        description="Endianness of each incoming packet",
    )

    range: Annotated[
        tuple[int, int] | None,
        WithJsonSchema(
            {
                "type": "array",
                "format": "table",
                "minItems": 2,
                "maxItems": 2,
                "items": {"type": "integer"},
            }
        ),
    ] = Field(
        default=None,
        title="Override channel range",
        json_schema_extra=_make_optional_without_default,
    )
    """Lower and upper bound of each channel in the incoming packets; the upper
    bound is exclusive. ``None`` means the full range of the channel width.
    """

    timeout: float = Field(
        default=1,
        ge=0,
        title="Timeout",
        description=(
            "Number of seconds that must pass without receiving a UDP "
            "packet to consider the RC connection as lost. Zero means "
            "to disable the timeout."
        ),
    )


async def run(app: SkybrushServer, configuration: RCUDPConfig, log):
    host = configuration.host
    port = configuration.port
    if port is None:
        port = suggest_port_number_for_service(SERVICE)
    formatted_address = format_socket_address((host, port))

    endianness = configuration.endianness
    bytes_per_channel = configuration.bytes_per_channel

    timeout = configuration.timeout
    if timeout == 0:
        timeout = float("inf")

    value_range = configuration.range

    decoder = (
        decode_one_byte_per_channel
        if bytes_per_channel == 1
        else (
            decode_two_bytes_per_channel_big_endian
            if endianness == "big"
            else decode_two_bytes_per_channel_little_endian
        )
    )

    if value_range is not None:
        decoder = rescale(decoder, value_range)

    rc = app.import_api("rc")
    connection = create_connection(f"udp-listen://{host}:{port}")

    async def handler(connection):
        await handle_udp_datagrams(
            connection,
            log=log,
            address=formatted_address,
            decoder=decoder,
            on_changed=rc.notify,
            on_lost=rc.notify_lost,
            timeout=timeout,
        )

    with (
        use_port(SERVICE, port),
        app.connection_registry.use(connection, name="UDP RC input"),
    ):
        await app.supervise(connection, task=handler)


def decode_one_byte_per_channel(data: bytes) -> Sequence[int]:
    """Decoder function for incoming datagrams when we have one byte per channel."""
    return [x * 257 for x in data]


def decode_two_bytes_per_channel_big_endian(data: bytes) -> Sequence[int]:
    """Decoder function for incoming datagrams when we have two bytes per channel
    and each channel is big endian.
    """
    num_channels = len(data) // 2
    result = [0] * num_channels
    for i in range(num_channels):
        result[i] = (data[2 * i] << 8) + data[2 * i + 1]
    return result


def decode_two_bytes_per_channel_little_endian(data: bytes) -> Sequence[int]:
    """Decoder function for incoming datagrams when we have two bytes per channel
    and each channel is little endian.
    """
    num_channels = len(data) // 2
    result = [0] * num_channels
    for i in range(num_channels):
        result[i] = (data[2 * i + 1] << 8) + data[2 * i]
    return result


def rescale(decoder: Decoder, bounds: tuple[int, int]) -> Decoder:
    min_value, max_value = bounds
    ratio = 65535.0 / (max_value - min_value)

    def scaled_decoder(data: bytes) -> Sequence[int]:
        return [
            (
                0
                if value < min_value
                else (
                    65535
                    if value > max_value
                    else int(round(value - min_value) * ratio)
                )
            )
            for value in decoder(data)
        ]

    return scaled_decoder


async def handle_udp_datagrams(
    connection: UDPListenerConnection,
    log: Logger,
    address: str,
    decoder: Decoder,
    on_changed: Callable[[Sequence[int]], None],
    on_lost: Callable[[], None],
    timeout: float = 1,
) -> None:
    log.info(f"Listening for UDP RC input on {address}")

    connected = False

    try:
        while True:
            if connected:
                try:
                    with fail_after(timeout):
                        data, _ = await connection.read()
                except TooSlowError:
                    connected = False
                    log.warning("UDP RC input lost")
                    on_lost()
                    data = None
            else:
                data, _ = await connection.read()
                connected = True
                log.info("UDP RC connection established")

            if data:
                try:
                    channels = decoder(data)
                except Exception:
                    # probably dropping malformed packet
                    pass
                else:
                    on_changed(channels)
    finally:
        if connected:
            on_lost()
        log.info(f"UDP RC input closed on {address}")


dependencies = ("rc",)
description = "RC input source using UDP datagrams"
tags = "experimental"
schema = RCUDPConfig
