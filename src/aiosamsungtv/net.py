"""Small network helpers used by the protocol adapters."""

from __future__ import annotations

import socket

from wakeonlan import wake


def local_ip_for(host: str) -> str:
    """Return the local IPv4 address used to reach ``host``.

    UDP ``connect`` only selects a route; no packet is sent.
    """

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((host, 9))
        return str(sock.getsockname()[0])
    except OSError as exc:
        raise OSError(f"cannot determine local IPv4 address for {host}: {exc}") from exc
    finally:
        sock.close()


def wake_on_lan(
    mac: str,
    *,
    broadcast: str = "255.255.255.255",
    port: int = 9,
) -> None:
    """Send a Wake-on-LAN magic packet for ``mac``.

    Uses the ``wakeonlan`` package. Pass the network's directed broadcast
    address (for example ``192.168.1.255``) if limited broadcast is filtered.
    """

    wake(mac, host=broadcast, port=port)
