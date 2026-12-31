import asyncio
import json

import pytest
from samsungtvws.exceptions import UnauthorizedError
from websockets.exceptions import ConnectionClosed

from aiosamsungtv.exceptions import AuthenticationError, TVConnectionError
from aiosamsungtv.ipcontrol import IpControl
from aiosamsungtv.mobilebff import MobileBFF
from aiosamsungtv.remote import Remote


class FakeRemoteClient:
    def __init__(self, *, fail=None, token=None):
        self.fail = fail
        self.token = token
        self.connection = object()
        self.closed = False
        self.sent = []

    async def start_listening(self, callback):
        if self.fail is not None:
            raise self.fail

    async def send_command(self, command):
        self.sent.append(command)

    async def send_commands(self, commands):
        self.sent.append(commands)

    async def close(self):
        self.closed = True


async def test_remote_rejected_token_and_prompt_timeout_are_authentication_errors() -> None:
    for error in (UnauthorizedError("no"), TimeoutError("slow")):
        remote = Remote("127.0.0.1", token="old")
        client = FakeRemoteClient(fail=error)
        remote._build = lambda client=client: client  # type: ignore[method-assign]
        with pytest.raises(AuthenticationError):
            await remote.connect()
        assert client.closed


async def test_remote_pair_requires_token_and_saves_new_token() -> None:
    remote = Remote("127.0.0.1", token="old")
    client = FakeRemoteClient(token=None)
    remote._build = lambda: client  # type: ignore[method-assign]
    with pytest.raises(AuthenticationError, match="did not return"):
        await remote.pair(timeout=0.1)
    assert remote.token == "old"

    saved: list[str] = []
    remote = Remote("127.0.0.1", token="old", on_token=saved.append)
    client = FakeRemoteClient(token="new")
    remote._build = lambda: client  # type: ignore[method-assign]
    assert await remote.pair(timeout=0.1) == "new"
    assert saved == ["new"]


async def test_remote_send_reconnects_once_after_connection_closed() -> None:
    first = FakeRemoteClient()
    second = FakeRemoteClient()
    clients = [first, second]
    remote = Remote("127.0.0.1")
    remote._build = lambda: clients.pop(0)  # type: ignore[method-assign]

    async def fail_once(command):
        raise ConnectionClosed(None, None)

    first.send_command = fail_once  # type: ignore[method-assign]
    await remote._send("payload")
    assert first.closed
    assert second.sent == ["payload"]


async def test_mobilebff_rejects_unauthorized_and_fails_pending_on_close(monkeypatch) -> None:
    class FakeWS:
        def __init__(self, event):
            self.event = event

        async def recv(self):
            return json.dumps({"event": self.event})

        async def send(self, message):
            return None

        async def close(self):
            return None

        def __aiter__(self):
            async def empty():
                if False:
                    yield None

            return empty()

    async def fake_connect(url, **kwargs):
        return FakeWS("ms.channel.unauthorized")

    monkeypatch.setattr("aiosamsungtv._channel.connect", fake_connect)
    bff = MobileBFF("127.0.0.1", timeout=0.2)
    with pytest.raises(AuthenticationError, match="rejected"):
        await bff.connect()

    bff = MobileBFF("127.0.0.1")
    future = asyncio.get_running_loop().create_future()
    bff._pending["x"] = future
    await bff.close()
    assert isinstance(future.exception(), TVConnectionError)


async def test_ipcontrol_pair_missing_token_and_connection_error() -> None:
    ipc = IpControl("127.0.0.1")
    ipc.request = lambda *args, **kwargs: _immediate({})  # type: ignore[method-assign]
    with pytest.raises(AuthenticationError, match="did not return"):
        await ipc.pair()

    ipc = IpControl("127.0.0.1")
    ipc.request = lambda *args, **kwargs: _immediate(TVConnectionError("offline"))  # type: ignore[method-assign]
    with pytest.raises(TVConnectionError):
        await ipc.pair()


async def _immediate(value):
    if isinstance(value, Exception):
        raise value
    return value


async def test_remote_revoked_token_then_pair_clears_token_and_saves_new() -> None:
    saved: list[str] = []
    remote = Remote("127.0.0.1", token="revoked", on_token=saved.append)
    rejected = FakeRemoteClient(fail=UnauthorizedError("revoked"))
    remote._build = lambda: rejected  # type: ignore[method-assign]
    with pytest.raises(AuthenticationError):
        await remote.connect()
    assert remote.token == "revoked"
    assert rejected.closed

    seen_tokens: list[str | None] = []
    approved = FakeRemoteClient(token="new")

    def build() -> FakeRemoteClient:
        seen_tokens.append(remote.token)
        return approved

    remote._build = build  # type: ignore[method-assign]
    assert await remote.pair(timeout=0.1) == "new"
    assert seen_tokens == [None]
    assert remote.token == "new"
    assert saved == ["new"]
