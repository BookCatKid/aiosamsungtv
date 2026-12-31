"""Art Mode channel commands."""

from __future__ import annotations

from typing import Any

import click

from ..art import ART_REQUESTS, ArtRequestName
from .common import CliOptions, _echo_json, _emit, _kv_lines, _parse_params


@click.group("art")
def art_group() -> None:
    """Art Mode app channel requests and settings."""


@art_group.command("status")
@click.pass_obj
def art_status(opts: CliOptions) -> None:
    """Show Art Mode UI status (off, nav or on)."""

    status = opts.call(lambda tv: tv.art.get_artmode_status())
    _emit(opts, {"status": status}, f"Art Mode: {status}")


@art_group.command("mode")
@click.argument("value", type=click.Choice(["on", "off"]))
@click.pass_obj
def art_mode(opts: CliOptions, value: str) -> None:
    """Set Art Mode on or off (redundant writes return without waiting)."""

    result = opts.call(lambda tv: tv.art.set_artmode_status(value))
    _emit(opts, {"value": value, "response": result}, f"Art Mode: {value}")


@art_group.command("settings")
@click.pass_obj
def art_settings(opts: CliOptions) -> None:
    """Show Art Mode setting ranges reported by the Art app."""

    settings = opts.call(lambda tv: tv.art.get_artmode_settings())
    if opts.json_output:
        _echo_json(settings)
        return
    for setting in settings:
        detail = f"{setting.item}: {setting.value}"
        if setting.minimum is not None and setting.maximum is not None:
            detail += f" ({setting.minimum}..{setting.maximum})"
        if setting.valid_values:
            detail += f" valid={','.join(setting.valid_values)}"
        click.echo(detail)


@art_group.command("info")
@click.pass_obj
def art_info(opts: CliOptions) -> None:
    """Show Art app device capability information."""

    info = opts.call(lambda tv: tv.art.get_device_info())
    if opts.json_output:
        _echo_json(info)
    else:
        click.echo(f"Rotation: {info.current_rotation_status}")
        click.echo(
            f"Brightness sensor: {info.support_brightness_sensor}  "
            f"Motion sensor: {info.support_motion_sensor}  Color tone: {info.support_color_tone}"
        )


@art_group.command("content")
@click.argument("category_id", default="")
@click.pass_obj
def art_content(opts: CliOptions, category_id: str) -> None:
    """List content ids in one Art category (empty lists all built-in groups)."""

    items = opts.call(lambda tv: tv.art.get_content_list(category_id))
    if opts.json_output:
        _echo_json(items)
        return
    for item in items:
        click.echo(f"{item.content_id} [{item.category_id}]")


@art_group.command("request")
@click.argument("name", type=click.Choice(ART_REQUESTS))
@click.argument("params", nargs=-1)
@click.pass_obj
def art_request(opts: CliOptions, name: ArtRequestName, params: tuple[str, ...]) -> None:
    """Send one documented Art request with KEY=VALUE parameters."""

    arguments: dict[str, Any] = _parse_params(params)
    result = opts.call(lambda tv: tv.art.request(name, **arguments))
    if opts.json_output:
        _echo_json(result)
    elif isinstance(result, dict):
        click.echo(_kv_lines(result))
    else:
        click.echo(result)
