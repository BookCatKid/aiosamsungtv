"""Typed events emitted by :meth:`SamsungTV.watch`."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .models import AppInfo, PlaybackState, PowerState, SettingLayer, Source, TVState


@dataclass(frozen=True, slots=True, kw_only=True)
class TVEvent:
    """Base class for all state-change events."""

    timestamp: float = field(default_factory=time.time)


@dataclass(frozen=True, slots=True, kw_only=True)
class PowerChanged(TVEvent):
    """Polled: TV power state changed."""

    power: PowerState | None
    previous: PowerState | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceChanged(TVEvent):
    """Polled: current HDMI/TV/source changed."""

    source: Source | None
    previous: Source | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AppChanged(TVEvent):
    """Polled: foreground app changed."""

    app: AppInfo | None
    previous: AppInfo | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class VolumeChanged(TVEvent):
    """GENA push: TV internal-speaker volume changed (0-100)."""

    volume: int | None
    previous: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class MuteChanged(TVEvent):
    """GENA push: TV internal-speaker mute changed."""

    muted: bool | None
    previous: bool | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaybackChanged(TVEvent):
    """GENA push: DLNA/DMR playback state or metadata changed."""

    playback: PlaybackState | None
    previous: PlaybackState | None = None


def _source_key(source: Source | None) -> tuple[object, ...] | None:
    if source is None:
        return None
    return (source.id, source.title, source.current)


def _app_key(app: AppInfo | None) -> tuple[object, ...] | None:
    if app is None:
        return None
    return (app.id, app.name)


def _playback_key(playback: PlaybackState | None) -> tuple[object, ...] | None:
    if playback is None:
        return None
    # Position changes are intentionally excluded so progress updates do not
    # produce an event on every tick; the state snapshot still carries it.
    return (
        playback.transport_state,
        playback.title,
        playback.artist,
        playback.album,
        playback.uri,
        playback.duration,
    )


def diff_state(previous: TVState, current: TVState) -> list[TVEvent]:
    """Return the events that describe the difference between two snapshots."""

    events: list[TVEvent] = []
    if previous.power != current.power:
        events.append(PowerChanged(power=current.power, previous=previous.power))
    if _source_key(previous.source) != _source_key(current.source):
        events.append(SourceChanged(source=current.source, previous=previous.source))
    if _app_key(previous.app) != _app_key(current.app):
        events.append(AppChanged(app=current.app, previous=previous.app))
    if previous.volume != current.volume:
        events.append(VolumeChanged(volume=current.volume, previous=previous.volume))
    if previous.muted != current.muted:
        events.append(MuteChanged(muted=current.muted, previous=previous.muted))
    if _playback_key(previous.playback) != _playback_key(current.playback):
        events.append(PlaybackChanged(playback=current.playback, previous=previous.playback))
    return events


@dataclass(frozen=True, slots=True)
class ServiceStatusChanged:
    """MobileBFF broadcast: service status changed."""

    status: str | None


@dataclass(frozen=True, slots=True)
class NotifyUpdate:
    """MobileBFF broadcast: request message hinted for refresh."""

    req_message: str


@dataclass(frozen=True, slots=True)
class SettingUpdate:
    """MobileBFF broadcast: changed quick-setting layers."""

    layers: tuple[SettingLayer, ...]


@dataclass(frozen=True, slots=True)
class VconfUpdate:
    """MobileBFF broadcast/initial read: one vconf key changed."""

    key: str
    value: object
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class MsfEvent:
    """Generic MSF channel event."""

    name: str
    raw: object = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class MsfChannelLifecycle(MsfEvent):
    """MSF channel lifecycle event with optional client metadata."""

    client_id: str | None = None


@dataclass(frozen=True, slots=True)
class MsfRemoteTouch(MsfEvent):
    available: bool = False


@dataclass(frozen=True, slots=True)
class MsfRemoteIme(MsfEvent):
    """IME event with typed ``ImeState`` and done-enabled flag."""

    state: object = None
    done_enabled: bool | None = None


@dataclass(frozen=True, slots=True)
class MsfRemoteOverlay(MsfEvent):
    """Remote UI overlay state (``mbrlayout`` / ``numberpad``)."""

    data: object = None


@dataclass(frozen=True, slots=True)
class MsfVoiceEvent(MsfEvent):
    state: str = ""


@dataclass(frozen=True, slots=True)
class MsfEdenUpdate(MsfEvent):
    data: object = None
