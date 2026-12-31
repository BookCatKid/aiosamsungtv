from __future__ import annotations

import os

import click

from ..models import (
    DialAction,
    DialDescription,
)
from .common import (
    HOST_ENV,
    CliOptions,
    _config_path,
    _echo_json,
    _emit,
    _load_config,
    _open_tv,
    _run,
    _save_config,
)


@click.group("dial")
def dial_group() -> None:
    """DIAL app state/launch and description (ports 8080 / 7678)."""


@dial_group.command("state")
@click.argument("app")
@click.pass_obj
def dial_state(opts: CliOptions, app: str) -> None:
    """Show DIAL state for APP (for example Netflix)."""

    result = opts.call(lambda tv: tv.dial.app_state(app))
    if opts.json_output:
        _echo_json(result)
    elif result is None:
        click.echo(f"{app}: unknown to DIAL")
    else:
        click.echo(
            f"{result.name}: {result.state}"
            + (f" (version {result.version})" if result.version else "")
            + (" [allowStop]" if result.allow_stop else "")
        )


@dial_group.command("launch")
@click.argument("app")
@click.pass_obj
def dial_launch(opts: CliOptions, app: str) -> None:
    """Launch a DIAL app by name (for example Netflix)."""

    location = opts.call(lambda tv: tv.dial.launch(app))
    if location is None:
        raise click.ClickException(f"DIAL app {app!r} was not found")
    _emit(opts, {"app": app, "location": location}, f"Launched {app} ({location})")


@dial_group.command("info")
@click.pass_obj
def dial_info(opts: CliOptions) -> None:
    """Show DIAL description and SCPD actions."""

    async def run() -> tuple[DialDescription, list[DialAction]]:
        async with _open_tv(opts) as tv:
            description = await tv.dial.description()
            actions = await tv.dial.actions()
            return description, actions

    description, actions = _run(opts, run())
    if opts.json_output:
        _echo_json({"description": description, "actions": actions})
        return
    click.echo(f"Friendly name: {description.friendly_name}")
    click.echo(f"Model: {description.model_name} ({description.model_description})")
    click.echo(f"Application URL: {description.application_url}")
    click.echo(
        f"Service: {description.service_type} control={description.control_url} "
        f"event={description.event_sub_url} scpd={description.scpd_url}"
    )
    for action in actions:
        args = ", ".join(
            f"{arg.direction}:{arg.name}:{arg.related_state_variable}" for arg in action.arguments
        )
        click.echo(f"Action: {action.name}({args})")


@click.group("power")
def power_group() -> None:
    """Check power, wake via IP Control or Wake-on-LAN, or switch off."""


@power_group.command("status")
@click.pass_obj
def power_status(opts: CliOptions) -> None:
    """Show power state from /api/v2/."""

    state = opts.call(lambda tv: tv.power_state())
    _emit(opts, state, state.value)


@power_group.command("on")
@click.option("--timeout", type=click.FloatRange(min=1), default=30.0, show_default=True)
@click.option("--method", type=click.Choice(["auto", "ip", "wol"]), default="auto", show_default=True)
@click.option("--mac", help="TV MAC address for Wake-on-LAN when the TV is offline.")
@click.pass_obj
def power_on(opts: CliOptions, timeout: float, method: str, mac: str | None) -> None:
    """Wake with paired IP Control or Wake-on-LAN and confirm power."""

    async def run() -> bool:
        async with _open_tv(opts, mac=mac) as tv:
            return await tv.power_on(timeout=timeout, method=method)

    ok = _run(opts, run())
    if not ok:
        raise click.ClickException(f"TV did not report power on within {timeout:.0f}s")
    _emit(opts, {"power": "on"}, "TV is on")


@power_group.command("off")
@click.option("--method", type=click.Choice(["auto", "ip", "remote"]), default="auto", show_default=True)
@click.option("--timeout", type=click.FloatRange(min=0.1), default=15.0, show_default=True)
@click.pass_obj
def power_off(opts: CliOptions, method: str, timeout: float) -> None:
    """Turn off with paired IP Control or the remote key and confirm."""

    async def run() -> bool | None:
        async with _open_tv(opts) as tv:
            return await tv.power_off(method=method, timeout=timeout)

    result = _run(opts, run())
    if result is True:
        _emit(opts, {"power": "off"}, "TV is off")
    elif result is False:
        raise click.ClickException(f"TV still reports on after {timeout:.1f}s")
    else:
        raise click.ClickException("TV power state is unknown after shutdown request")


@click.group("pair")
def pair_group() -> None:
    """Pair the remote channel or IP Control with the TV."""


@pair_group.command("remote")
@click.option("--timeout", type=click.FloatRange(min=1), default=45.0, show_default=True)
@click.pass_obj
def pair_remote(opts: CliOptions, timeout: float) -> None:
    """Pair the remote channel; accept the prompt on the TV."""

    click.echo("Approve the remote-control prompt on the TV...", err=True)

    opts.call(lambda tv: tv.pair_remote(timeout=timeout))
    _emit(
        opts,
        {"paired": "remote", "store": str(opts.store_path)},
        f"Remote paired; token saved to {opts.store_path}",
    )


@pair_group.command("ip")
@click.option("--timeout", type=click.FloatRange(min=1), default=45.0, show_default=True)
@click.pass_obj
def pair_ip(opts: CliOptions, timeout: float) -> None:
    """Pair IP Control; accept the prompt on the TV."""

    click.echo("Approve the IP Control prompt on the TV...", err=True)

    opts.call(lambda tv: tv.pair_ip_control(timeout=timeout))
    _emit(
        opts,
        {"paired": "ip_control", "store": str(opts.store_path)},
        f"IP Control paired; token saved to {opts.store_path}",
    )


@click.group("config")
def config_group() -> None:
    """Show or change CLI configuration."""


@config_group.command("set-host")
@click.argument("host")
def config_set_host(host: str) -> None:
    """Save the default TV host in the config file."""

    config = _load_config()
    config["host"] = host
    path = _save_config(config)
    click.echo(f"Saved host {host} to {path}")


@config_group.command("show")
@click.pass_obj
def config_show(opts: CliOptions) -> None:
    """Show config/state paths and the configured host."""

    config = _load_config()
    data = {
        "config_path": str(_config_path()),
        "name": opts.name,
        "store_path": str(opts.store_path),
        "host": config.get("host") or opts.host or os.environ.get(HOST_ENV) or None,
    }
    text = (
        f"Config: {data['config_path']}\n"
        f"Host: {data['host'] or '(not set)'}\n"
        f"Client name: {opts.name}\n"
        f"Token store: {data['store_path']}"
    )
    _emit(opts, data, text)
