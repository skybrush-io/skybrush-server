"""Configuration model of the `events` extension."""

from pydantic import BaseModel, Field

__all__ = ("DEFAULT_COALESCING_DELAY", "EventsConfig")


DEFAULT_COALESCING_DELAY = 0.1
"""Default number of seconds to wait after an event was dispatched before
sending the `EVT-INF` notifications to the subscribers.
"""


class EventsConfig(BaseModel):
    """Configuration model for the events extension."""

    coalescing_delay: float = Field(
        default=DEFAULT_COALESCING_DELAY,
        ge=0,
        title="Coalescing delay (seconds)",
        description=(
            "Number of seconds to wait after an event was dispatched before "
            "sending it to the subscribed clients. Events of the same type "
            "that are dispatched within this window are merged according to "
            "the merging policy of the event type."
        ),
    )
