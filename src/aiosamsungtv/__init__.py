"""Local control and state for Samsung Tizen TVs over the LAN."""

from .discovery import DiscoveredTV, discover_tvs
from .tv import SamsungTV

__version__ = "0.1.0b1"
__all__ = ["DiscoveredTV", "SamsungTV", "discover_tvs"]
