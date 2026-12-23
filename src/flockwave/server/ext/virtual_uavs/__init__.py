"""Extension that creates one or more virtual UAVs in the server.

Useful primarily for debugging purposes and for testing the server without
having access to real hardware that provides UAV position and velocity data.
"""

from .config import VirtualUAVsConfig
from .extension import construct, dependencies, description, enhancers

__all__ = ("construct", "dependencies", "description", "enhancers", "schema")

schema = VirtualUAVsConfig
