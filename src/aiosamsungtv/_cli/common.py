from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

import click

from ..exceptions import SamsungTVError
from ..models import (
    AppInfo,
    PlaybackState,
    Source,
    Tile,
    TVState,
)
from ..tokens import FileTokenStore
from ..tv import SamsungTV

_T = TypeVar("_T")

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "aiosamsungtv"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"
DEFAULT_STORE_PATH = DEFAULT_CONFIG_DIR / "tokens.json"

CONFIG_ENV = "AIOSAMSUNGTV_CONFIG"
STORE_ENV = "AIOSAMSUNGTV_STORE"
HOST_ENV = "AIOSAMSUNGTV_HOST"
NAME_ENV = "AIOSAMSUNGTV_NAME"
APP_SCAN_ENV = "AIOSAMSUNGTV_APP_SCAN"

_KEY_ALIASES = {
    "home": "KEY_HOME",
    "up": "KEY_UP",
    "down": "KEY_DOWN",
    "left": "KEY_LEFT",
    "right": "KEY_RIGHT",
    "enter": "KEY_ENTER",
    "ok": "KEY_ENTER",
    "back": "KEY_RETURN",
    "return": "KEY_RETURN",
    "menu": "KEY_MENU",
    "source": "KEY_SOURCE",
    "guide": "KEY_GUIDE",
    "info": "KEY_INFO",
    "exit": "KEY_EXIT",
    "power": "KEY_POWER",
    "volup": "KEY_VOLUP",
    "volumeup": "KEY_VOLUP",
    "voldown": "KEY_VOLDOWN",
    "volumedown": "KEY_VOLDOWN",
    "mute": "KEY_MUTE",
    "channelup": "KEY_CHUP",
    "channeldown": "KEY_CHDOWN",
    "play": "KEY_PLAY",
    "pause": "KEY_PAUSE",
    "stop": "KEY_STOP",
    "rewind": "KEY_REWIND",
    "ff": "KEY_FF",
    "fastforward": "KEY_FF",
}


@dataclass
class CliOptions:
    host: str | None
    store: FileTokenStore
    store_path: Path
    json_output: bool
    verbose: bool
    name: str = "aiosamsungtv"
    app_scan: str = "standard"
    ip_port: int | None = None
    rest_port: int | None = None
    remote_port: int | None = None
    mobilebff_port: int | None = None

    def call(self, operation: Callable[[SamsungTV], Awaitable[_T]]) -> _T:
        """Run one command with a scoped client and consistent errors."""

        async def run() -> _T:
            async with _open_tv(self) as tv:
                return await operation(tv)

        return _run(self, run())

    def resolve_host(self) -> str:
        host = self.host or os.environ.get(HOST_ENV) or _load_config().get("host")
        if not host:
            raise click.UsageError(
                "No TV host configured. Pass --host, set AIOSAMSUNGTV_HOST, or run: "
                "aiosamsungtv config set-host <ip>"
            )
        return str(host)


# ---------------------------------------------------------------------------- config / output helpers


def _config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV, str(DEFAULT_CONFIG_PATH))).expanduser()


def _load_config() -> dict[str, Any]:
    try:
        data = json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_config(data: Mapping[str, Any]) -> Path:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(data), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        result: dict[str, Any] = {}
        for field in fields(value):
            if not field.repr:
                continue
            result[field.name] = _to_jsonable(getattr(value, field.name))
        return result
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _echo_json(value: Any) -> None:
    click.echo(json.dumps(_to_jsonable(value), indent=2, ensure_ascii=False, default=str))


def _emit(opts: CliOptions, value: Any, text: str) -> None:
    if opts.json_output:
        _echo_json(value)
    else:
        click.echo(text)


def _run(opts: CliOptions, coro: Any) -> Any:
    try:
        return asyncio.run(coro)
    except click.ClickException:
        raise
    except TimeoutError as exc:
        raise click.ClickException("Timed out waiting for the TV") from exc
    except (SamsungTVError, ValueError) as exc:
        if opts.verbose:
            raise click.ClickException(f"{type(exc).__name__}: {exc}") from exc
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:
        if opts.verbose:
            raise
        raise click.ClickException(f"{type(exc).__name__}: {exc}") from exc


@contextlib.asynccontextmanager
async def _open_tv(opts: CliOptions, **kwargs: Any) -> AsyncIterator[SamsungTV]:
    tv = SamsungTV(
        opts.resolve_host(),
        token_store=opts.store,
        name=opts.name,
        app_scan=opts.app_scan,
        ip_port=opts.ip_port,
        rest_port=opts.rest_port,
        remote_port=opts.remote_port,
        mobilebff_port=opts.mobilebff_port,
        **kwargs,
    )
    try:
        yield tv
    finally:
        await tv.close()


def _state_text(state: TVState) -> str:
    power = state.power.value if state.power else "unknown"
    if state.source is not None:
        source = (
            f"{state.source.title} ({state.source.input or state.source.id})"
            if state.source.title
            else (state.source.input or state.source.id)
        )
    else:
        source = "none"
    app = f"{state.app.name or state.app.id} ({state.app.id})" if state.app is not None else "none"
    volume = "unknown" if state.volume is None else str(state.volume)
    muted = "unknown" if state.muted is None else ("yes" if state.muted else "no")
    lines = [
        f"Power: {power}",
        f"Source: {source}",
        f"App: {app}",
        f"Volume: {volume}  Muted: {muted}",
    ]
    playback = state.playback
    if playback is not None and (playback.transport_state or playback.title or playback.uri):
        parts = [
            playback.transport_state.value if playback.transport_state is not None else "",
            playback.title or "",
            playback.artist or "",
            playback.uri or "",
        ]
        lines.append("Playback: " + " - ".join(part for part in parts if part))
    else:
        lines.append("Playback: idle")
    return "\n".join(lines)


def _source_text(source: Source | None) -> str:
    if source is None:
        return "none"
    title = f" - {source.title}" if source.title else ""
    return f"{source.input or source.id}{title}"


def _app_text(app: AppInfo | None) -> str:
    if app is None:
        return "none"
    return f"{app.name or app.id} ({app.id})"


def _playback_text(playback: PlaybackState) -> str:
    parts = [
        playback.transport_state.value if playback.transport_state is not None else "UNKNOWN",
        playback.title or "",
        playback.artist or "",
        playback.album or "",
        f"duration={playback.duration}s" if playback.duration is not None else "",
        f"position={playback.position}s" if playback.position is not None else "",
        playback.uri or "",
    ]
    return " - ".join(part for part in parts if part)


def _format_event(event: Any) -> str:
    stamp = datetime.fromtimestamp(event.timestamp).strftime("%H:%M:%S.%f")[:-3]
    name = type(event).__name__
    if hasattr(event, "power"):
        detail = str(_to_jsonable(event.power))
    elif hasattr(event, "source"):
        detail = f"{_source_text(event.source)} (was {_source_text(event.previous)})"
    elif hasattr(event, "app"):
        detail = f"{_app_text(event.app)} (was {_app_text(event.previous)})"
    elif hasattr(event, "volume"):
        detail = f"{event.volume} (was {event.previous})"
    elif hasattr(event, "muted"):
        detail = f"{event.muted} (was {event.previous})"
    elif hasattr(event, "playback"):
        detail = _playback_text(event.playback) if event.playback else "none"
    else:
        detail = json.dumps(_to_jsonable(event), default=str)
    return f"{stamp} {name}: {detail}"


def _tile_lines(tiles: list[Tile]) -> str:
    if not tiles:
        return "(no tiles)"
    widths = [
        max(len("ID"), max((len(tile.id) for tile in tiles), default=0)),
        max(len("TITLE"), max((len(tile.title) for tile in tiles), default=0)),
    ]
    lines = [f"{'ID':<{widths[0]}}  {'TITLE':<{widths[1]}}  ICON"]
    for tile in tiles:
        lines.append(f"{tile.id:<{widths[0]}}  {tile.title:<{widths[1]}}  {tile.icon_path or ''}")
    return "\n".join(lines)


def _app_lines(apps: list[AppInfo]) -> str:
    if not apps:
        return "(no installed apps found)"
    widths = [
        max(len("ID"), max((len(app.id) for app in apps), default=0)),
        max(len("NAME"), max((len(app.name) for app in apps), default=0)),
        max(len("VERSION"), max((len(app.version or "") for app in apps), default=0)),
    ]
    lines = [f"{'ID':<{widths[0]}}  {'NAME':<{widths[1]}}  {'VERSION':<{widths[2]}}  STATE"]
    for app in apps:
        state = "foreground" if app.visible else "running" if app.running else ""
        lines.append(
            f"{app.id:<{widths[0]}}  {app.name:<{widths[1]}}  {(app.version or ''):<{widths[2]}}  {state}"
        )
    return "\n".join(lines)


def _kv_lines(data: Mapping[str, Any]) -> str:
    return "\n".join(f"{key}: {value}" for key, value in data.items())


def _parse_value(value: str) -> Any:
    try:
        return json.loads(value)
    except ValueError:
        return value


def _parse_params(tokens: tuple[str, ...]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for token in tokens:
        if "=" not in token:
            raise click.BadParameter(f"expected KEY=VALUE, got {token!r}")
        key, raw = token.split("=", 1)
        key = key.strip()
        if not key:
            raise click.BadParameter(f"empty parameter key in {token!r}")
        params[key] = _parse_value(raw)
    return params


def _normalize_key(key: str) -> str:
    key = key.strip()
    return _KEY_ALIASES.get(key.lower(), key)
