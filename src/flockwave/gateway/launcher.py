"""Command line launcher for the Skybrush gateway server."""

import logging
import sys

import click
import dotenv
import trio
from flockwave.logger import log

from flockwave import logger

from .version import __version__


@click.command()
@click.option(
    "-c",
    "--config",
    type=click.Path(resolve_path=True),
    multiple=True,
    help="Name of a configuration file to load. May be given multiple times; "
    "later files take precedence over earlier ones.",
)
@click.option(
    "-d", "--debug/--no-debug", default=False, help="Start the gateway in debug mode"
)
@click.option(
    "-q", "--quiet/--no-quiet", default=False, help="Start the gateway in quiet mode"
)
@click.option(
    "--log-style",
    type=click.Choice(["fancy", "plain"]),
    default="fancy",
    help="Specify the style of the logging output",
)
@click.version_option(version=__version__)
def start(config, debug, quiet, log_style):
    """Start the Skybrush gateway server."""
    # Set up the logging format
    logger.install(
        level=logging.DEBUG if debug else logging.WARN if quiet else logging.INFO,
        style=log_style,
    )

    # Load environment variables from .env
    dotenv.load_dotenv(verbose=debug)

    # Note the lazy import; this is to ensure that the logging is set up by the
    # time we start configuring the app.
    from flockwave.gateway.app import app

    # Log what we are doing
    log.info(f"Starting Skybrush gateway server {__version__}")

    # Configure the application
    retval = app.prepare(config, debug=debug)
    if retval is not None:
        return retval

    # Now start the server
    trio.run(app.run)

    # Log that we have stopped cleanly.
    log.info("Shutdown finished")


if __name__ == "__main__":
    sys.exit(start(prog_name="skybrush-gatewayd"))
