"""Read-only discovery of Samsung television services advertised over SSDP."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from ipaddress import IPv4Address
from urllib.parse import urlsplit
from xml.etree import ElementTree

import aiohttp
from async_upnp_client.exceptions import UpnpError
from async_upnp_client.search import SsdpSearchListener
from async_upnp_client.utils import CaseInsensitiveDict

from .exceptions import TVConnectionError

_LOGGER = logging.getLogger(__name__)
_DEVICE_TYPES = (
    "urn:schemas-upnp-org:device:mediarenderer:",
    "urn:dial-multiscreen-org:device:dialreceiver:",
)
_SEARCH_TYPES = (*_DEVICE_TYPES, "urn:dial-multiscreen-org:service:dial:")


@dataclass(frozen=True, slots=True)
class DeviceAdvertisement:
    """A Samsung UPnP or DIAL device description reported on the local network."""

    location: str
    device_type: str
    name: str
    manufacturer: str
    model: str
    udn: str | None
    services: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiscoveredTV:
    """One network address and its advertised Samsung descriptions.

    This is a discovery candidate rather than proof of Tizen compatibility.
    Multiple services on one TV can advertise different UDNs; do not treat
    the address or any one UDN as a proven stable identifier.
    """

    host: str
    advertisements: tuple[DeviceAdvertisement, ...]

    @property
    def name(self) -> str:
        return next((item.name for item in self.advertisements if item.name), self.host)

    @property
    def model(self) -> str | None:
        return next((item.model for item in self.advertisements if item.model), None)

    @property
    def services(self) -> tuple[str, ...]:
        return tuple(sorted({service for item in self.advertisements for service in item.services}))


def _advertised_location(headers: CaseInsensitiveDict) -> tuple[str, str] | None:
    """Use only relevant, same-responder, direct HTTP description locations."""
    target = headers.get_lower("st")
    location = headers.get_lower("location")
    addr = headers.get_lower("_remote_addr")
    if (
        not isinstance(target, str)
        or not target.casefold().startswith(_SEARCH_TYPES)
        or not isinstance(location, str)
        or not isinstance(addr, tuple)
        or not addr
    ):
        return None
    try:
        host = IPv4Address(addr[0])
        url = urlsplit(location)
        if (
            url.scheme not in {"http", "https"}
            or url.username is not None
            or url.password is not None
            or url.fragment
            or IPv4Address(url.hostname or "") != host
            or url.port == 0
        ):
            return None
    except ValueError:
        return None
    return str(host), location


def _description(location: str, xml: bytes) -> DeviceAdvertisement | None:
    root = ElementTree.fromstring(xml)
    device = root.find("{*}device")
    if device is None:
        return None

    def value(name: str) -> str:
        return (device.findtext("{*}" + name) or "").strip()

    manufacturer = value("manufacturer")
    device_type = value("deviceType")
    if not manufacturer.casefold().startswith("samsung") or not device_type.casefold().startswith(
        _DEVICE_TYPES
    ):
        return None
    return DeviceAdvertisement(
        location=location,
        device_type=device_type,
        name=value("friendlyName"),
        manufacturer=manufacturer,
        model=value("modelName"),
        udn=value("UDN") or None,
        services=tuple(
            sorted({element.text.strip() for element in device.iterfind(".//{*}serviceType") if element.text})
        ),
    )


async def discover_tvs(
    *, timeout: int = 4, description_timeout: float = 5.0, source: str | None = None
) -> list[DiscoveredTV]:
    """Find Samsung MediaRenderer and DIAL candidates on the IPv4 LAN.

    Send a standard SSDP search and read only matching device descriptions
    advertised by their sender; do not pair or issue control requests.
    `timeout` is the SSDP response window in seconds, and
    `description_timeout` applies to each description request. Set `source`
    to a local IPv4 interface address on a multi-homed computer.
    Devices that do not answer SSDP, or whose descriptions cannot be read,
    are not included.
    """
    if timeout <= 0 or description_timeout <= 0:
        raise ValueError("Discovery timeouts must be positive")
    candidates: set[tuple[str, str]] = set()

    def collect(headers: CaseInsensitiveDict) -> None:
        if candidate := _advertised_location(headers):
            candidates.add(candidate)

    listener = SsdpSearchListener(
        callback=collect,
        timeout=timeout,
        source=(str(IPv4Address(source)), 0) if source is not None else None,
    )
    try:
        await listener.async_start()
        listener.async_search()
        await asyncio.sleep(timeout)
    except (UpnpError, OSError) as exc:
        raise TVConnectionError(f"Could not discover TVs: {exc}") from exc
    finally:
        listener.async_stop()

    async def read(
        session: aiohttp.ClientSession, host: str, location: str
    ) -> tuple[str, DeviceAdvertisement] | None:
        try:
            async with session.get(location, allow_redirects=False) as response:
                if response.status != 200:
                    return None
                advertisement = _description(location, await response.read())
        except (aiohttp.ClientError, TimeoutError, OSError, ElementTree.ParseError):
            _LOGGER.debug("Could not read advertised TV description on %s", host, exc_info=True)
            return None
        return (host, advertisement) if advertisement is not None else None

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=description_timeout)) as session:
        results = await asyncio.gather(
            *(read(session, host, location) for host, location in sorted(candidates))
        )
    grouped: dict[str, list[DeviceAdvertisement]] = defaultdict(list)
    for result in results:
        if result is not None:
            host, advertisement = result
            grouped[host].append(advertisement)
    return [DiscoveredTV(host, tuple(items)) for host, items in grouped.items()]
