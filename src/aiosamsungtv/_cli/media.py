from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import click

from ..models import (
    PlaybackState,
)
from .common import (
    CliOptions,
    _echo_json,
    _emit,
    _kv_lines,
    _open_tv,
    _parse_params,
    _playback_text,
    _run,
    _to_jsonable,
)


@click.group("playback")
def playback_group() -> None:
    """DLNA/DMR playback status and control (not app playback metadata)."""


@playback_group.command("status")
@click.pass_obj
def playback_status(opts: CliOptions) -> None:
    """Show DLNA/DMR playback status from the UPnP snapshot."""

    async def run() -> PlaybackState:
        async with _open_tv(opts) as tv:
            if not tv.upnp.connected:
                await tv.upnp.connect()
            return tv.playback

    playback = _run(opts, run())
    _emit(opts, playback, _playback_text(playback))


@playback_group.command("play")
@click.argument("url")
@click.option("--title", default=None, help="Media title (defaults to the URL filename).")
@click.option("--mime", "mime_type", default=None, help="Override MIME type.")
@click.option("--upnp-class", default=None, help="Override UPnP class.")
@click.pass_obj
def playback_play(
    opts: CliOptions, url: str, title: str | None, mime_type: str | None, upnp_class: str | None
) -> None:
    """Queue a URL on the DLNA renderer and play it."""

    opts.call(lambda tv: tv.play_url(url, title, mime_type=mime_type, upnp_class=upnp_class))
    _emit(opts, {"playing": url}, f"Playing {url}")


@playback_group.command("pause")
@click.pass_obj
def playback_pause(opts: CliOptions) -> None:
    """Pause DLNA playback."""

    opts.call(lambda tv: tv.pause_playback())
    _emit(opts, {"paused": True}, "Paused")


@playback_group.command("resume")
@click.pass_obj
def playback_resume(opts: CliOptions) -> None:
    """Resume DLNA playback."""

    opts.call(lambda tv: tv.resume_playback())
    _emit(opts, {"resumed": True}, "Resumed")


@playback_group.command("stop")
@click.pass_obj
def playback_stop(opts: CliOptions) -> None:
    """Stop DLNA playback."""

    opts.call(lambda tv: tv.stop_playback())
    _emit(opts, {"stopped": True}, "Stopped")


@playback_group.command("seek")
@click.argument("seconds", type=click.FloatRange(min=0))
@click.pass_obj
def playback_seek(opts: CliOptions, seconds: float) -> None:
    """Seek DLNA playback to an absolute position in seconds."""

    opts.call(lambda tv: tv.seek_playback(seconds))
    _emit(opts, {"position": seconds}, f"Seeked to {seconds:g}s")


@click.group("upnp")
def upnp_group() -> None:
    """Raw UPnP MediaRenderer SOAP actions (power-user escape hatch)."""


@upnp_group.command("call")
@click.argument("service")
@click.argument("action")
@click.argument("params", nargs=-1)
@click.pass_obj
def upnp_call(opts: CliOptions, service: str, action: str, params: tuple[str, ...]) -> None:
    """Call SERVICE ACTION with KEY=VALUE arguments (values parsed as JSON when possible)."""

    arguments = _parse_params(params)

    async def run() -> dict[str, Any]:
        async with _open_tv(opts) as tv:
            if not tv.upnp.connected:
                await tv.upnp.connect()
            return await tv.upnp.invoke(service, action, **arguments)

    result = _run(opts, run())
    _emit(opts, result, _kv_lines(result))


@click.group("bff")
def bff_group() -> None:
    """Raw MobileBFF handler calls (power-user escape hatch)."""


@bff_group.command("call")
@click.argument("handler")
@click.argument("params", nargs=-1)
@click.pass_obj
def bff_call(opts: CliOptions, handler: str, params: tuple[str, ...]) -> None:
    """Call a MobileBFF HANDLER with KEY=VALUE parameters."""

    arguments = _parse_params(params)

    result = opts.call(lambda tv: tv.mobilebff.call(handler, **arguments))
    if opts.json_output:
        _echo_json(result)
    elif isinstance(result, Mapping):
        click.echo(_kv_lines(result))
    else:
        click.echo(json.dumps(_to_jsonable(result), ensure_ascii=False, default=str))
