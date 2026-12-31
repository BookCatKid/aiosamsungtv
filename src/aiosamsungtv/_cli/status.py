from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any

import click

from ..discovery import discover_tvs
from ..models import (
    TVState,
)
from .common import (
    CliOptions,
    _echo_json,
    _emit,
    _format_event,
    _open_tv,
    _run,
    _state_text,
    _to_jsonable,
)


@click.command("info")
@click.pass_obj
def info_command(opts: CliOptions) -> None:
    """Show TV model, network information and current state."""

    async def run() -> tuple[Any, TVState]:
        async with _open_tv(opts) as tv:
            device = await tv.device_info()
            state = await tv.state()
            return device, state

    device, state = _run(opts, run())
    if opts.json_output:
        _echo_json({"device": device, "state": state})
        return
    click.echo(f"Name: {device.name}")
    click.echo(f"Model: {device.model_name} ({device.model})")
    click.echo(f"OS: {device.os}  Firmware: {device.firmware_version or 'unknown'}")
    click.echo(f"Network: {device.network_type or 'unknown'}  MAC: {device.wifi_mac or 'unknown'}")
    click.echo(
        f"Token auth: {'yes' if device.token_auth_support else 'no'}  "
        f"Frame TV: {'yes' if device.frame_tv_support else 'no'}"
    )
    click.echo(_state_text(state))


@click.command("state")
@click.pass_obj
def state_command(opts: CliOptions) -> None:
    """Show the current TV state snapshot (power, source, app, volume, playback)."""

    state = opts.call(lambda tv: tv.state())
    _emit(opts, state, _state_text(state))


@click.command("watch")
@click.option("--count", type=click.IntRange(min=0), default=0, help="Stop after N events (0 = unlimited).")
@click.option(
    "--duration", type=click.FloatRange(min=0), default=0, help="Stop after SECONDS (0 = unlimited)."
)
@click.option("--app-interval", type=click.FloatRange(min=0.05), default=1.5, show_default=True)
@click.option("--source-interval", type=click.FloatRange(min=0.05), default=0.5, show_default=True)
@click.option("--power-interval", type=click.FloatRange(min=0.05), default=0.5, show_default=True)
@click.pass_obj
def watch_command(
    opts: CliOptions,
    count: int,
    duration: float,
    app_interval: float,
    source_interval: float,
    power_interval: float,
) -> None:
    """Stream state-change events (GENA push + polling fallback)."""

    async def run() -> None:
        async with (
            _open_tv(opts) as tv,
            contextlib.aclosing(
                tv.watch(
                    app_interval=app_interval,
                    source_interval=source_interval,
                    power_interval=power_interval,
                )
            ) as events,
        ):
            deadline = time.monotonic() + duration if duration > 0 else None
            seen = 0
            while True:
                timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
                if timeout is not None and timeout <= 0:
                    break
                try:
                    event = (
                        await anext(events)
                        if timeout is None
                        else await asyncio.wait_for(anext(events), timeout)
                    )
                except (TimeoutError, StopAsyncIteration):
                    break
                seen += 1
                if opts.json_output:
                    payload = _to_jsonable(event)
                    payload["event"] = type(event).__name__
                    click.echo(json.dumps(payload, ensure_ascii=False, default=str))
                else:
                    click.echo(_format_event(event), flush=True)
                if count and seen >= count:
                    break

    _run(opts, run())


@click.command("capabilities")
@click.pass_obj
def capabilities_command(opts: CliOptions) -> None:
    """List TV flags, UPnP actions and DIAL capabilities without pairing."""

    report = opts.call(lambda tv: tv.capabilities())
    if opts.json_output:
        _echo_json(report)
    else:
        for name, entries in (("Samsung", report.flags), ("UPnP", report.upnp), ("DIAL", report.dial)):
            click.echo(name)
            if entries is None:
                click.echo("  unavailable")
            elif not entries:
                click.echo("  none advertised")
            else:
                for key, value in sorted(entries.items()):
                    text = ", ".join(value) if isinstance(value, tuple) else str(value)
                    click.echo(f"  {key}: {text}")
        for protocol, error in report.errors.items():
            click.echo(f"{protocol}: {error}", err=True)
    if len(report.errors) == 3:
        raise click.exceptions.Exit(1)


@click.command("discover")
@click.option("--timeout", type=click.IntRange(min=1), default=4, show_default=True)
@click.option("--source", help="Local IPv4 interface address.")
@click.pass_obj
def discover_command(opts: CliOptions, timeout: int, source: str | None) -> None:
    """Discover Samsung TV candidates on the local network without pairing."""

    devices = _run(opts, discover_tvs(timeout=timeout, source=source))
    if opts.json_output:
        _echo_json(devices)
    elif not devices:
        click.echo("No Samsung TV candidates found.")
    else:
        for device in devices:
            click.echo(f"{device.host}  {device.name}  {device.model or 'unknown model'}")
            for advertisement in device.advertisements:
                click.echo(f"  {advertisement.device_type}")
                for service in advertisement.services:
                    click.echo(f"    {service}")
