"""Application object for the Skybrush proxy server."""

from http.client import parse_headers
from io import BytesIO
from typing import Callable

from flockwave.app_framework import DaemonApp
from flockwave.app_framework.configurator import AppConfigurator
from flockwave.connections import (
    RWConnection,
    StreamConnection,
    create_connection,
    create_connection_factory,
)
from flockwave.networking import format_socket_address
from trio import open_nursery, sleep_forever

from flockwave.server.utils.packaging import get_system_config_dirs, is_packaged

from .logger import log

__all__ = ("app",)

PACKAGE_NAME = __name__.rpartition(".")[0]

APP_FULL_NAME = "Skybrush Proxy"
"""Full name of the application. Also used as the name of its configuration
and data directories.
"""

ORGANIZATION = "CollMot Robotics"
"""Name of the organization that publishes the application."""

CRLF = b"\r\n"
CRLFCRLF = b"\r\n\r\n"


def parse_content_length(headers: bytes) -> int:
    """Parses the value of the Content-Length header from the given raw HTTP
    headers.
    """
    parsed_headers = parse_headers(BytesIO(headers))
    if parsed_headers.get("transfer-encoding") == "chunked":
        raise RuntimeError("Chunked requests or responses are not supported")

    body_length = parsed_headers.get("content-length")
    return int(body_length) if body_length else 0


async def parse_http_headers_from_connection(
    conn: RWConnection[bytes, bytes],
) -> tuple[bytes, bytes, bytes] | None:
    """Parses the status line and the HTTP headers from the given connection.

    Returns:
        the status line, the raw headers and the initial fragment of the body
        that was also read, or `None` if the connection was closed prematurely
    """
    headers = []

    # Read headers first
    while True:
        data = await conn.read()
        if not data:
            return None

        headers.append(data)
        if CRLFCRLF in data:
            headers, _, body = b"".join(headers).partition(CRLFCRLF)
            status_line, _, headers = headers.partition(CRLF)
            return status_line, headers, body


async def copy_stream(source: StreamConnection, target: StreamConnection) -> None:
    while True:
        data = await source.read()
        if not data:
            break

        await target.write(data)


class SkybrushProxyServer(DaemonApp):
    """Main application object for the Skybrush proxy server."""

    local_connection_factory: Callable[[], RWConnection[bytes, bytes]]

    async def ready(self) -> None:
        self.local_connection_factory = create_connection_factory(
            self.config.get("LOCAL_SERVER")
        )
        remote_connection = create_connection(self.config.get("REMOTE_SERVER"))

        self.run_in_background(self.supervise_remote_connection, remote_connection)

    async def run_local_connection(self, conn: RWConnection) -> None:
        while True:
            await sleep_forever()

    async def run_remote_connection(self, conn: RWConnection) -> None:
        address = getattr(conn, "address", None)
        assert address is not None

        try:
            log.info(f"Opened connection to {format_socket_address(address)}")
            async with conn:
                while True:
                    should_close = (
                        await self.handle_single_request_from_remote_connection(conn)
                    )
                    if should_close:
                        break

        except Exception:
            log.exception("Unhandled exception")
        finally:
            log.info(f"Closed connection to {format_socket_address(address)}")

    async def run_remote_connection_new(self, conn: RWConnection) -> None:
        # TODO(ntamas): this should be conceptually simpler and not dependent
        # on HTTP, but it does not work yet for some reason. Investigate.
        address = getattr(conn, "address", None)
        assert address is not None

        try:
            log.info(f"Opened connection to {format_socket_address(address)}")
            async with conn:
                local_conn = self.local_connection_factory()
                async with local_conn:
                    async with open_nursery() as nursery:
                        nursery.start_soon(copy_stream, conn, local_conn)
                        nursery.start_soon(copy_stream, local_conn, conn)
        except Exception:
            log.exception("Unhandled exception")
        finally:
            log.info(f"Closed connection to {format_socket_address(address)}")

    async def handle_single_request_from_remote_connection(
        self, conn: RWConnection[bytes, bytes]
    ) -> bool:
        """Handles a single request from a remote connection. Returns whether
        the connection should be closed after processing the request.
        """
        parsed_stuff = await parse_http_headers_from_connection(conn)
        if parsed_stuff is None:
            return True

        # Parse the status line
        status_line, headers, body = parsed_stuff
        parts = status_line.split(b" ")
        if len(parts) < 3 or parts[2] != b"HTTP/1.0":
            raise RuntimeError("Only HTTP/1.0 requests are supported")

        log.info(parts[1].decode("ascii"), extra={"id": parts[0].decode("ascii")})

        # Parse the headers
        body_length = parse_content_length(headers)
        body_length -= len(body)

        # Read the body
        if body_length > 0:
            body = body + (await conn.read(body_length))  # ty:ignore[too-many-positional-arguments]

        # Forward the whole shebang to the local connection
        local_connection = self.local_connection_factory()
        async with local_connection:
            preamble = status_line + CRLF + headers + CRLFCRLF + body
            await local_connection.write(preamble)

            # Read the response so we know how many bytes to expect
            parsed_stuff = await parse_http_headers_from_connection(local_connection)
            if parsed_stuff is None:
                return True
            response_status_line, response_headers, response_body = parsed_stuff

            await conn.write(response_status_line + CRLF + response_headers + CRLFCRLF)
            await conn.write(response_body)

            response_length = parse_content_length(response_headers)
            bytes_read = len(response_body)

            while True:
                chunk = await local_connection.read()
                if chunk:
                    await conn.write(chunk)

                bytes_read += len(chunk)
                if not chunk or bytes_read >= response_length:
                    break

        return False

    async def supervise_local_connection(
        self, conn: RWConnection[bytes, bytes]
    ) -> None:
        assert self.connection_supervisor is not None
        await self.connection_supervisor.supervise(
            conn, task=self.run_local_connection, policy=None
        )

    async def supervise_remote_connection(
        self, conn: RWConnection[bytes, bytes]
    ) -> None:
        assert self.connection_supervisor is not None
        await self.connection_supervisor.supervise(
            conn, task=self.run_remote_connection, policy=None
        )

    def _get_system_config_dirs(self) -> list[str]:
        return get_system_config_dirs(super()._get_system_config_dirs())

    def _setup_app_configurator(self, configurator: AppConfigurator) -> None:
        configurator.safe = is_packaged()


############################################################################

app = SkybrushProxyServer(
    "skybrush-proxy", PACKAGE_NAME, full_name=APP_FULL_NAME, organization=ORGANIZATION
)
