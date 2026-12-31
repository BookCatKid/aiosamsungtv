from __future__ import annotations

import asyncio

import click

from ..exceptions import SamsungTVError
from ..tv import SamsungTV
from .common import (
    CliOptions,
    _echo_json,
    _emit,
    _normalize_key,
    _open_tv,
    _run,
    _source_text,
)


@click.command("sources")
@click.pass_obj
def sources_command(opts: CliOptions) -> None:
    """List HDMI/TV/DLNA source tiles (get.extsources)."""

    rows = opts.call(lambda tv: tv.sources())
    if opts.json_output:
        _echo_json(rows)
        return
    if not rows:
        click.echo("(no sources)")
        return
    for source in rows:
        marker = "*" if source.current else " "
        click.echo(f"{marker} {source.input or '-':<8} {source.title or '(untitled)':<24} {source.id}")


@click.command("source")
@click.argument("input_name", required=False)
@click.option(
    "--wait",
    type=click.FloatRange(min=0),
    default=0,
    help="Wait until the TV reports this source as current.",
)
@click.pass_obj
def source_command(opts: CliOptions, input_name: str | None, wait: float) -> None:
    """Show the current source or switch input (for example HDMI2)."""

    if input_name is None:
        result = opts.call(lambda tv: tv.current_source())
    else:
        result = opts.call(lambda tv: tv.set_source(input_name, wait=wait))
    if input_name is None:
        _emit(opts, result, f"Current source: {_source_text(result)}")
    elif result is None:
        _emit(opts, {"source": input_name}, f"Source set to {input_name}")
    else:
        _emit(opts, result, f"Switched to {_source_text(result)}")


@click.command("key")
@click.argument("keys", nargs=-1, required=True)
@click.option(
    "--hold", type=click.FloatRange(min=0), default=None, help="Press and hold each key for SECONDS."
)
@click.option(
    "--repeat", type=click.IntRange(1, 100), default=1, show_default=True, help="Repeat each key N times."
)
@click.option(
    "--delay",
    type=click.FloatRange(min=0),
    default=0.15,
    show_default=True,
    help="Delay between repeated keys.",
)
@click.pass_obj
def key_command(
    opts: CliOptions,
    keys: tuple[str, ...],
    hold: float | None,
    repeat: int,
    delay: float,
) -> None:
    """Send remote keys (KEY_HOME or friendly aliases: home, up, enter, back...)."""

    async def run() -> list[str]:
        sent: list[str] = []
        total = len(keys) * repeat
        async with _open_tv(opts) as tv:
            for raw in keys:
                normalized = _normalize_key(raw)
                for _ in range(repeat):
                    if hold is not None:
                        await tv.hold_key(normalized, hold)
                    else:
                        await tv.send_key(normalized)
                    sent.append(normalized)
                    if delay and len(sent) < total:
                        await asyncio.sleep(delay)
        return sent

    sent = _run(opts, run())
    _emit(opts, {"sent": sent}, "Sent " + " ".join(sent))


@click.command("text")
@click.argument("text")
@click.option("--end/--no-end", default=True, help="Send SendInputEnd after the text.")
@click.pass_obj
def text_command(opts: CliOptions, text: str, end: bool) -> None:
    """Type text into the focused TV input field (requires an active IME field)."""

    opts.call(lambda tv: tv.send_text(text, end=end))
    _emit(opts, {"sent": text, "end": end}, f"Sent text ({len(text)} chars)")


async def _read_volume(tv: SamsungTV) -> tuple[int | None, bool | None]:
    try:
        if not tv.upnp.connected:
            await tv.upnp.connect()
        volume_result = await tv.upnp.invoke("RenderingControl", "GetVolume", Channel="Master")
        mute_result = await tv.upnp.invoke("RenderingControl", "GetMute", Channel="Master")
        volume = volume_result.get("CurrentVolume")
        muted = mute_result.get("CurrentMute")
        return (
            int(volume) if volume is not None else tv.volume,
            bool(muted) if muted is not None else tv.muted,
        )
    except SamsungTVError:
        state = await tv.state()
        return state.volume, state.muted


@click.command("volume")
@click.argument("level", type=click.IntRange(0, 100), required=False)
@click.pass_obj
def volume_command(opts: CliOptions, level: int | None) -> None:
    """Show TV internal-speaker volume, or set it to 0-100."""

    async def run() -> tuple[int | None, bool | None]:
        async with _open_tv(opts) as tv:
            if level is not None:
                await tv.set_volume(level)
            return await _read_volume(tv)

    volume, muted = _run(opts, run())
    muted_text = "unknown" if muted is None else ("muted" if muted else "unmuted")
    text = f"Volume: {volume if volume is not None else 'unknown'} ({muted_text})"
    _emit(opts, {"volume": volume, "muted": muted}, text)


@click.command("mute")
@click.argument(
    "state", type=click.Choice(["status", "on", "off", "toggle"], case_sensitive=False), default="status"
)
@click.pass_obj
def mute_command(opts: CliOptions, state: str) -> None:
    """Show or set TV internal-speaker mute (status, on, off, toggle)."""

    async def run() -> tuple[int | None, bool | None]:
        async with _open_tv(opts) as tv:
            state_lower = state.lower()
            if state_lower == "toggle":
                _, muted = await _read_volume(tv)
                if muted is None:
                    raise SamsungTVError("Mute state is unknown; specify on or off")
                await tv.set_muted(not muted)
            elif state_lower in ("on", "off"):
                await tv.set_muted(state_lower == "on")
            return await _read_volume(tv)

    volume, muted = _run(opts, run())
    muted_text = "unknown" if muted is None else ("muted" if muted else "unmuted")
    text = f"Volume: {volume if volume is not None else 'unknown'} ({muted_text})"
    _emit(opts, {"volume": volume, "muted": muted}, text)
