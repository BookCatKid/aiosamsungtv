from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import click

from ..ipcontrol import IP_COMMANDS, ip_command
from .common import (
    CliOptions,
    _echo_json,
    _emit,
    _kv_lines,
    _parse_params,
    _parse_value,
    _to_jsonable,
)


@click.group("ip")
def ip_group() -> None:
    """IP Control (HTTPS JSON-RPC, port 1516) commands and settings."""


@ip_group.command("states")
@click.pass_obj
def ip_states(opts: CliOptions) -> None:
    """Show IP Control getTVStates."""

    result = opts.call(lambda tv: tv.ip_control.get_tv_states())
    _emit(opts, result, _kv_lines(result))


@ip_group.command("video")
@click.pass_obj
def ip_video(opts: CliOptions) -> None:
    """Show IP Control getVideoStates."""

    result = opts.call(lambda tv: tv.ip_control.get_video_states())
    _emit(opts, result, _kv_lines(result))


@ip_group.command("list")
@click.pass_obj
def ip_list(opts: CliOptions) -> None:
    """List documented IP Control commands and Q80T binary map entries."""

    rows = [
        {
            "name": command.name,
            "property_type": command.property_type,
            "group": command.group,
            "unconfirmed": command.unconfirmed,
            "helper": command.helper,
            "keys": list(command.keys),
            "value_type": command.value_type,
            "choices": list(command.choices),
        }
        for command in IP_COMMANDS.values()
    ]
    if opts.json_output:
        _echo_json(rows)
        return
    width = max(len(str(row["name"])) for row in rows)
    click.echo(f"{'COMMAND':<{width}}  {'ENUM':>5}  {'GROUP':<14}  KEYS")
    for row in rows:
        keys_text = "unconfirmed" if row["unconfirmed"] else ", ".join(row["keys"])
        enum_text = "-" if row["property_type"] is None else f"{row['property_type']:#05x}"
        click.echo(f"{row['name']:<{width}}  {enum_text:>5}  {row['group']:<14}  {keys_text}")


@ip_group.command("call")
@click.argument("method")
@click.argument("params", nargs=-1)
@click.pass_obj
def ip_call(opts: CliOptions, method: str, params: tuple[str, ...]) -> None:
    """Call any IP Control method with KEY=VALUE parameters (raw JSON-RPC escape hatch)."""

    arguments = _parse_params(params)

    result = opts.call(lambda tv: tv.ip_control.request(method, **arguments))
    if opts.json_output:
        _echo_json(result)
    elif isinstance(result, Mapping):
        click.echo(_kv_lines(result))
    else:
        click.echo(json.dumps(_to_jsonable(result), ensure_ascii=False))


@ip_group.command("get")
@click.argument("command")
@click.pass_obj
def ip_get(opts: CliOptions, command: str) -> None:
    """Call a registered IP Control command as a getter."""

    try:
        ip_command(command)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    result = opts.call(lambda tv: tv.ip_control.call(command))
    if opts.json_output:
        _echo_json(result)
    elif isinstance(result, Mapping):
        click.echo(_kv_lines(result))
    else:
        click.echo(json.dumps(_to_jsonable(result), ensure_ascii=False))


@ip_group.command("set")
@click.argument("command")
@click.argument("values", nargs=-1, required=True)
@click.pass_obj
def ip_set(opts: CliOptions, command: str, values: tuple[str, ...]) -> None:
    """Call a registered IP Control command as a setter.

    Use KEY=VALUE pairs, or a single VALUE when the command has one known key.
    Examples: ip set brightnessControl 20
              ip set inputSourceControl inputSource=HDMI2
              ip set powerControl on
    """

    try:
        spec = ip_command(command)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if len(values) == 1 and "=" not in values[0]:
        if spec.key is None:
            raise click.UsageError(
                f"{command} has no single parameter key; pass KEY=VALUE pairs: {list(spec.keys)}"
            )
        params: dict[str, Any] = {spec.key: _parse_value(values[0])}
    else:
        params = _parse_params(values)

    result = opts.call(lambda tv: tv.ip_control.call(command, **params))
    if opts.json_output:
        _echo_json(result)
    elif isinstance(result, Mapping):
        click.echo(_kv_lines(result))
    else:
        click.echo(json.dumps(_to_jsonable(result), ensure_ascii=False))


@ip_group.command("apps")
@click.pass_obj
def ip_apps(opts: CliOptions) -> None:
    """List first-screen app names known to IP Control."""

    names = opts.call(lambda tv: tv.ip_control.first_screen_apps())
    _emit(opts, names, "\n".join(names) if names else "(none)")


@ip_group.command("launch")
@click.argument("application_name")
@click.pass_obj
def ip_launch(opts: CliOptions, application_name: str) -> None:
    """Launch a first-screen app by name through IP Control."""

    opts.call(lambda tv: tv.ip_control.launch_app_by_name(application_name))
    _emit(opts, {"launched": application_name}, f"Launched {application_name}")


@ip_group.command("key")
@click.argument("remote_key")
@click.pass_obj
def ip_key(opts: CliOptions, remote_key: str) -> None:
    """Send a friendly IP Control remoteKey (for example firstScreen or power)."""

    opts.call(lambda tv: tv.ip_control.send_key(remote_key))
    _emit(opts, {"remote_key": remote_key}, f"Sent {remote_key}")
