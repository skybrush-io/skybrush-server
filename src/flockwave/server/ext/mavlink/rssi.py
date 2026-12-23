from enum import Enum
from typing import Any

__all__ = ("RSSIMode", "rtcm_counter_to_rssi")


class RSSIMode(Enum):
    """Specifies how a given MAVLink network will derive the RSSI (received
    signal strength indicator) value of its own drones.
    """

    # If you extend this enum, do not forget to update json_schema()

    NONE = "none"
    """No RSSI value will be derived."""

    RADIO_STATUS = "radio_status"
    """The RSSI value will be derived from the MAVLink RADIO_STATUS message."""

    RTCM_COUNTERS = "rtcm_counters"
    """The RSSI value will be derived from the RTCM message counters embedded
    in Skybrush-specific status packets. Works with a Skybrush firmware only.
    """

    @classmethod
    def json_schema(cls, **kwds: Any) -> dict[str, Any]:
        """Returns the JSON schema of a configuration value that selects an RSSI
        mode.

        Args:
            kwds: additional keys to add to the schema
        """
        return {
            "type": "string",
            "enum": [mode.value for mode in cls],
            "title": "RSSI mode",
            "default": cls.RADIO_STATUS.value,
            "options": {
                "enum_titles": [
                    "No RSSI values",
                    "From RADIO_STATUS messages",
                    "From RTCM counters (Skybrush only)",
                ]
            },
            **kwds,
        }


def rtcm_counter_to_rssi(value: int | None) -> int | None:
    """Converts an RTCM message counter to a simulated RSSI value.

    The conversion is done as follows:

    - ``None`` is left as is.
    - No RTCM messages are converted to 0%.
    - 10 RTCM messages or more are converted to 100%.
    - Values in between are linearly interpolated.
    """
    if value is None:
        return None
    elif value <= 0:
        return 0
    elif value >= 10:
        return 100
    else:
        return value * 10
