"""Extension that tracks whether the local server clock is synchronized to
real-world wall clock time based on timestamps reported by other extensions.
"""

from .config import TimeSyncConfig
from .extension import (
    TimeSource,
    TimeSyncExtension,
    TimeSyncExtensionAPI,
    TimeSyncSnapshot,
    TimeSyncState,
)

__all__ = (
    "TimeSource",
    "TimeSyncExtensionAPI",
    "TimeSyncSnapshot",
    "TimeSyncState",
    "construct",
    "description",
    "schema",
)

construct = TimeSyncExtension
description = "Wall clock synchronization state tracker for other extensions"
schema = TimeSyncConfig
