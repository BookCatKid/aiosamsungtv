"""Optional token persistence.

The library never writes tokens to disk unless you pass a :class:`TokenStore`.
A store is keyed by service name: ``"remote"`` for the RemoteControl websocket
token, ``"ip_control"`` for the IP Control JSON-RPC token, ``"mac"`` for the
Wake-on-LAN address, and the discovered protocol ports (``rest_port``,
``remote_port``, ``mobilebff_port``, ``art_port``, ``ip_control_port``), plus the last
saved installed-app inventory (``app_inventory``). Use a separate store for each
TV.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Protocol, runtime_checkable

MAC_ADDRESS = "mac"
REMOTE_TOKEN = "remote"
IP_CONTROL_TOKEN = "ip_control"
REST_PORT = "rest_port"
REMOTE_PORT = "remote_port"
ART_PORT = "art_port"
MOBILEBFF_PORT = "mobilebff_port"
IP_CONTROL_PORT = "ip_control_port"
APP_INVENTORY = "app_inventory"


@runtime_checkable
class TokenStore(Protocol):
    """Minimal synchronous key/value store for pairing tokens."""

    def get(self, name: str) -> str | None:
        """Return the stored token for ``name`` or ``None``."""

    def set(self, name: str, token: str) -> None:
        """Store ``token`` for ``name``."""


class MemoryTokenStore:
    """In-memory token store, useful for tests and short-lived processes."""

    def __init__(self, tokens: dict[str, str] | None = None) -> None:
        self._tokens = dict(tokens or {})

    def get(self, name: str) -> str | None:
        return self._tokens.get(name)

    def set(self, name: str, token: str) -> None:
        self._tokens[name] = token


class FileTokenStore:
    """Store tokens in a JSON file readable only by the current user."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path).expanduser()

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(key): str(value) for key, value in data.items() if value}

    def get(self, name: str) -> str | None:
        return self._load().get(name)

    def set(self, name: str, token: str) -> None:
        data = self._load()
        data[name] = token
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent, delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            try:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.replace(tmp_path, self.path)
            finally:
                tmp_path.unlink(missing_ok=True)
