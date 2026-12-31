"""Read-only SSDP discovery against synthetic responders on loopback."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from async_upnp_client.search import SsdpSearchListener
from click.testing import CliRunner

from aiosamsungtv import discover_tvs, discovery
from aiosamsungtv.cli import cli
from aiosamsungtv.discovery import DeviceAdvertisement, DiscoveredTV

RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
DIAL = "urn:dial-multiscreen-org:device:dialreceiver:1"
RENDERING = "urn:schemas-upnp-org:service:RenderingControl:1"
DIAL_SERVICE = "urn:dial-multiscreen-org:service:dial:1"


def description(kind, service, *, manufacturer="Samsung Electronics", name="TV"):
    return f"""
    <root xmlns="urn:schemas-upnp-org:device-1-0"><device>
      <manufacturer>{manufacturer}</manufacturer>
      <deviceType>{kind}</deviceType><friendlyName>{name}</friendlyName>
      <modelName>TestTV</modelName><UDN>uuid:synthetic-{name}</UDN>
      <serviceList><service><serviceType>{service}</serviceType></service></serviceList>
    </device></root>
    """


async def test_discovery_reads_same_responders_and_merges_descriptions(monkeypatch):
    requests = []
    search_packets = []

    async def response(request):
        requests.append((request.method, request.path))
        if request.path == "/bad":
            return web.Response(text="<not XML")
        if request.path == "/redirect":
            raise web.HTTPFound("/unexpected")
        return web.Response(
            text={
                "/renderer": description(RENDERER, RENDERING),
                "/dial": description(DIAL, DIAL_SERVICE),
                "/other": description(RENDERER, RENDERING, manufacturer="OtherCo"),
            }[request.path],
            content_type="text/xml",
        )

    server = web.Application()
    server.router.add_get("/{path}", response)
    runner = web.AppRunner(server)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    origin = f"http://127.0.0.1:{port}"

    class Responder(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            search_packets.append(data)
            for target, location in (
                (RENDERER, origin + "/renderer"),
                (RENDERER, origin + "/renderer"),
                (DIAL, origin + "/dial"),
                (RENDERER, origin + "/other"),
                (RENDERER, origin + "/bad"),
                (RENDERER, origin + "/redirect"),
                (RENDERER, f"http://127.0.0.2:{port}/not-the-sender"),
                (RENDERER, f"http://user:pass@127.0.0.1:{port}/userinfo"),
                ("ssdp:irrelevant", origin + "/unexpected"),
            ):
                packet = (
                    "HTTP/1.1 200 OK\r\n"
                    f"ST: {target}\r\n"
                    f"LOCATION: {location}\r\n"
                    f"USN: uuid:synthetic::{target}\r\n"
                    "CACHE-CONTROL: max-age=120\r\n\r\n"
                )
                self.transport.sendto(packet.encode(), addr)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(Responder, local_addr=("127.0.0.1", 0))
    address = transport.get_extra_info("sockname")

    def listener(**kwargs):
        kwargs.update(source=("127.0.0.1", 0), target=address)
        return SsdpSearchListener(**kwargs)

    monkeypatch.setattr(discovery, "SsdpSearchListener", listener)
    try:
        devices = await discover_tvs(timeout=1)
    finally:
        transport.close()
        await runner.cleanup()

    assert len(search_packets) == 1 and b"M-SEARCH" in search_packets[0]
    assert sorted(requests) == [
        ("GET", path) for path in ("/bad", "/dial", "/other", "/redirect", "/renderer")
    ]
    assert len(devices) == 1
    device = devices[0]
    assert device.host == "127.0.0.1"
    assert device.name == "TV"
    assert device.model == "TestTV"
    assert device.services == tuple(sorted((RENDERING, DIAL_SERVICE)))
    assert {item.device_type for item in device.advertisements} == {RENDERER, DIAL}


async def test_discovery_stops_listener_when_cancelled(monkeypatch):
    started = asyncio.Event()

    class Listener:
        stopped = False

        async def async_start(self):
            started.set()

        def async_search(self):
            pass

        def async_stop(self):
            self.stopped = True

    listener = Listener()
    monkeypatch.setattr(discovery, "SsdpSearchListener", lambda **kwargs: listener)
    task = asyncio.create_task(discover_tvs())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert listener.stopped


def test_discover_cli_does_not_need_host(monkeypatch, tmp_path):
    from aiosamsungtv._cli import status

    tv = DiscoveredTV(
        host="127.0.0.1",
        advertisements=(
            DeviceAdvertisement(
                "http://127.0.0.1/dmr", RENDERER, "TV", "Samsung", "TestTV", "uuid:sample", (RENDERING,)
            ),
        ),
    )
    discover = AsyncMock(return_value=[tv])
    monkeypatch.setattr(status, "discover_tvs", discover)
    monkeypatch.setenv("AIOSAMSUNGTV_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.delenv("AIOSAMSUNGTV_HOST", raising=False)
    runner = CliRunner()
    result = runner.invoke(cli, ["--json", "discover", "--timeout", "2", "--source", "127.0.0.1"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)[0]["advertisements"][0]["model"] == "TestTV"
    discover.assert_awaited_once_with(timeout=2, source="127.0.0.1")
    result = runner.invoke(cli, ["discover"])
    assert result.exit_code == 0 and "127.0.0.1  TV  TestTV" in result.output
    discover.return_value = []
    assert runner.invoke(cli, ["discover"]).output == "No Samsung TV candidates found.\n"
