"""Extension to impose limits on the number of concurrent connections and
on the maximum duration of a connection.
"""

from contextlib import ExitStack
from weakref import WeakKeyDictionary

from pydantic import BaseModel, Field
from trio import current_time, sleep
from trio_util import periodic

from flockwave.server.utils import overridden

app = None
deadlines = None
limits = None, None, None
log = None


async def check_client_auths_in_time(app, client_id: str, deadline: float) -> None:
    """Async task that checks whether the client with the given ID authenticates
    to the server in time.
    """
    global log

    try:
        await sleep(deadline)
        if not is_client_authenticated_or_gone(app, client_id):
            try:
                client = app.client_registry[client_id]
            except KeyError:
                # Client gone, this is okay.
                pass
            await disconnect_client_safely(
                app, client, "Failed to authenticate in time"
            )
    except Exception as ex:
        # Exceptions raised are caught and logged here; we do not let the main
        # task itself crash because of them
        if log is not None:
            log.exception(ex)


async def disconnect_client_safely(app, client, reason):
    """Disconnects the given client from the app safely, ensuring that
    exceptions do not propagate out from this function.
    """
    global log

    try:
        await app.disconnect_client(client, reason=reason)
    except Exception as ex:
        # Exceptions raised during disconnection are caught and logged here;
        # we do not let the main task itself crash because of them
        if log is not None:
            log.exception(ex)


def disconnect_clients_if_needed():
    """Iterates over all clients with a registered deadline and disconnects
    those that need to be disconnected.
    """
    global app
    assert app is not None

    now = current_time()
    to_disconnect = [client for client, deadline in deadlines.items() if deadline < now]
    for client in to_disconnect:
        app.run_in_background(disconnect_client_safely, app, client, "Session expired")


def is_client_authenticated_or_gone(app, client_id: str) -> bool:
    """Returns whether the client with the given ID is authenticated or gone."""
    try:
        client = app.client_registry[client_id]
    except KeyError:
        # Client gone, this is okay.
        return True
    return client.user is not None


def on_client_added(sender, client):
    global app, deadlines, limits

    if not client:
        return

    max_clients, max_duration, auth_deadline = limits

    if max_clients is not None and max_clients > 0 and sender.num_entries > max_clients:
        # Disconnect the client immediately as there are too many connected
        # clients
        app.run_in_background(
            disconnect_client_safely,
            app,
            client,
            "Too many connected clients; please try again later",
        )

    # Record the time when the client should be disconnected
    if max_duration is not None and max_duration > 0:
        deadlines[client] = current_time() + max_duration

    # If there is a deadline for authentication, run a separate task to test
    # whether the client authenticated in time
    if auth_deadline is not None and auth_deadline > 0:
        app.run_in_background(check_client_auths_in_time, app, client.id, auth_deadline)


def on_client_removed(sender, client):
    global deadlines

    if deadlines is None:
        return

    try:
        del deadlines[client]
    except KeyError:
        # Client had no deadline; this may happen if max_duration is None
        pass


class ConnectionLimitsConfig(BaseModel):
    """Configuration model for the connection_limits extension."""

    max_clients: int = Field(
        default=0,
        ge=0,
        title="Maximum number of clients",
        description=(
            "Maximum number of clients that may be connected at the same time. "
            "Zero means no limit."
        ),
    )

    max_duration: float = Field(
        default=0,
        ge=0,
        title="Maximum connection duration (seconds)",
        description=(
            "Maximum number of seconds that a single client may stay connected. "
            "Zero means no limit."
        ),
    )

    auth_deadline: float = Field(
        default=0,
        ge=0,
        title="Authentication deadline (seconds)",
        description=(
            "Number of seconds after connecting within which clients must "
            "authenticate. Zero means no deadline."
        ),
    )


async def run(app, configuration: ConnectionLimitsConfig, logger):
    auth_deadline = configuration.auth_deadline
    max_clients = configuration.max_clients
    max_duration = configuration.max_duration

    if max_clients > 0:
        logger.warn(f"Allowing {max_clients} concurrent client connection(s)")

    if max_duration > 0:
        logger.warn(
            f"A single client can be connected for at most {max_duration} second(s)"
        )

    if auth_deadline > 0:
        logger.warn(
            f"Clients must authenticate in {auth_deadline} second(s) after login"
        )

    if max_clients <= 0 and max_duration <= 0 and auth_deadline <= 0:
        return

    limits = max_clients, max_duration, auth_deadline
    deadlines = WeakKeyDictionary()
    check_period = 1 if max_duration < 60 else 10 if max_duration < 300 else 60

    with ExitStack() as stack:
        stack.enter_context(
            overridden(
                globals(), app=app, deadlines=deadlines, limits=limits, log=logger
            )
        )

        stack.enter_context(app.client_registry.added.connected_to(on_client_added))
        stack.enter_context(app.client_registry.removed.connected_to(on_client_removed))

        async for _ in periodic(check_period):
            try:
                disconnect_clients_if_needed()
            except Exception as ex:
                logger.exception(ex)


schema = ConnectionLimitsConfig
