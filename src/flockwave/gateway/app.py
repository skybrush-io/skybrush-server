"""Application object for the Skybrush gateway server."""

import logging
from copy import deepcopy
from typing import Any
from urllib.parse import urlparse, urlunparse

from flockwave.app_framework import DaemonApp
from flockwave.app_framework.configurator import AppConfigurator, Configuration
from flockwave.networking import format_socket_address
from hypercorn.config import Config as HyperConfig
from hypercorn.trio import serve
from jwt import decode
from trio import current_time, sleep

from flockwave.server.utils.packaging import get_system_config_dirs, is_packaged

from .asgi_app import app as asgi_app
from .asgi_app import update_api
from .logger import log
from .workers import WorkerManager

__all__ = ("app",)

PACKAGE_NAME = __name__.rpartition(".")[0]

APP_FULL_NAME = "Skybrush Gateway"
"""Full name of the application. Also used as the name of its configuration
and data directories.
"""

ORGANIZATION = "CollMot Robotics"
"""Name of the organization that publishes the application."""


class SkybrushGatewayServer(DaemonApp):
    """Main application object for the Skybrush gateway server."""

    def _create_components(self) -> None:
        self.worker_manager = WorkerManager()

    @property
    def base_port(self) -> int | None:
        """The base port that the gateway is listening on."""
        base_port = self.config.get("PORT")
        if base_port is not None:
            return int(base_port)
        else:
            return base_port

    def get_public_url_of_worker(self, index: int) -> str:
        """Returns the public URL where a worker is accessible, given the index
        of the worker.

        Defaults to the same host where the server listens on, with an offset
        from the base port. The configuration
        may specify an alternative URL template to use.
        """
        if self._worker_url_template:
            return self._worker_url_template.format(index=index + 1)
        elif self._public_url_parts:
            host, sep, port = self._public_url_parts.netloc.partition(":")
            if sep:
                port = self._get_port_for_worker(index, base=port)
            else:
                port = self._get_port_for_worker(index)
            parts = self._public_url_parts._replace(netloc=f"{host}:{port}")
            return urlunparse(parts)
        else:
            host, _ = self._get_listening_address()  # type: ignore
            port = self._get_port_for_worker(index)
            scheme = "https" if self._is_listening_securely() else "http"
            return f"{scheme}://{host}:{port}"

    async def ready(self) -> None:
        self.run_in_background(self.worker_manager.run)
        self.run_in_background(self._serve)

    def validate_jwt_token(self, token: str) -> dict[str, Any]:
        secret = self.config.get("JWT_SECRET")
        if not secret:
            raise ValueError("no JWT secret was configured")
        else:
            return decode(token, secret, algorithms=["HS256"])

    def _create_worker_config(self, index: int) -> Any:
        config = deepcopy(self.config.get("WORKER_CONFIG", {}))
        port = self._get_port_for_worker(index)
        if "EXTENSIONS" in config:
            if "http_server" in config["EXTENSIONS"]:
                config["EXTENSIONS"]["http_server"]["port"] = port
        return config

    def _get_listening_address(self) -> tuple[str, int] | None:
        """Returns the hostname and port where the server is listening, or
        `None` if the address is not configured in the configuration file.
        """
        host, port = self.config.get("HOST"), self.base_port
        if (not host and host != "") or not port:
            return None

        port = int(port)
        return host, port

    def _get_port_for_worker(self, index: int, base: int | str | None = None) -> int:
        if base is None:
            base = self.base_port
            if base is None:
                raise ValueError("base port not configured")
        return int(base) + index + 1

    def _is_listening_securely(self) -> bool:
        """Returns whether the application is listening on a secure socket."""
        return bool(self.config.get("certfile")) and bool(self.config.get("keyfile"))

    def _process_configuration(self, config: Configuration) -> int | None:
        self._public_url_parts = (
            urlparse(config["PUBLIC_URL"]) if config.get("PUBLIC_URL") else None
        )

        self._worker_url_template = (
            config["WORKER_URL"] if config.get("WORKER_URL") else None
        )

        self.worker_manager.max_count = config.get("MAX_WORKERS", 1)
        self.worker_manager.worker_config_factory = self._create_worker_config

    async def _serve(self) -> None:
        address = self._get_listening_address()
        if address is None:
            log.warning("HTTP server address is not specified in configuration")
            return

        host, port = address

        # Don't show info messages by default (unless the app is in debug mode),
        # show warnings and errors only
        server_log = log.getChild("hypercorn")
        if not self.debug:
            server_log.setLevel(logging.WARNING)

        # Create configuration for Hypercorn
        config = HyperConfig()
        config.accesslog = server_log
        config.bind = [f"{host}:{port}"]
        # config.certfile = self.config.get("certfile")
        config.errorlog = server_log
        # config.keyfile = self.config.get("keyfile")
        config.use_reloader = False

        secure = bool(config.ssl_enabled)

        retries = 0
        max_retries = 3

        update_api(self)

        while True:
            log.info(
                "Starting {1} server on {0}...".format(
                    format_socket_address(address), "HTTPS" if secure else "HTTP"
                )
            )

            started_at = current_time()

            try:
                await serve(asgi_app, config)
            except Exception:
                # Server crashed -- maybe a change in IP address? Let's try
                # again if we have not reached the maximum retry count.
                if current_time() - started_at >= 5:
                    retries = 0

                if retries < max_retries:
                    log.error(
                        "Server stopped unexpectedly, retrying...",
                        extra={"telemetry": "ignore"},
                    )
                    await sleep(1)
                    retries += 1
                else:
                    # Re-raise the exception
                    raise
            else:
                break

    def _get_system_config_dirs(self) -> list[str]:
        return get_system_config_dirs(super()._get_system_config_dirs())

    def _setup_app_configurator(self, configurator: AppConfigurator) -> None:
        configurator.safe = is_packaged()


############################################################################

app = SkybrushGatewayServer(
    "skybrush-gateway", PACKAGE_NAME, full_name=APP_FULL_NAME, organization=ORGANIZATION
)
