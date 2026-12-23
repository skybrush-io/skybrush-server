"""Extension that allows the Skybrush server to be discoverable on the
local network with UPnP/SSDP.
"""

from .extension import description, exports, load, run, schema, unload

__all__ = ("description", "exports", "load", "run", "schema", "unload")
