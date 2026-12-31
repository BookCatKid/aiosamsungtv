from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import click

from ..exceptions import SamsungTVError
from ..models import (
    AppInfo,
)
from .common import (
    CliOptions,
    _app_lines,
    _app_text,
    _echo_json,
    _emit,
    _open_tv,
    _run,
    _source_text,
    _tile_lines,
)


@click.group("apps")
def apps_group() -> None:
    """Inspect and control SmartHub apps."""


@apps_group.command("list")
@click.option("--refresh", is_flag=True, help="Ignore the saved inventory and rescan the TV.")
@click.option(
    "--allow-partial",
    is_flag=True,
    help="Return answered apps when some IDs miss the scan and report the missed IDs.",
)
@click.pass_obj
def apps_list(opts: CliOptions, refresh: bool, allow_partial: bool) -> None:
    """List installed SmartHub apps (scans the bundled catalog)."""

    async def run(tv: Any) -> tuple[list[AppInfo], tuple[str, ...]]:
        apps = await tv.installed_apps(refresh=refresh, allow_partial=allow_partial)
        return apps, tv.app_scan_missing

    apps, missing = opts.call(run)
    if missing:
        click.echo(f"Warning: {len(missing)} app IDs did not reply: {', '.join(missing)}", err=True)
    _emit(opts, apps, _app_lines(apps))


@apps_group.command("current")
@click.pass_obj
def apps_current(opts: CliOptions) -> None:
    """Show the foreground app."""

    async def run() -> AppInfo | None:
        async with _open_tv(opts) as tv:
            app = await tv.foreground_app()
            if app is None:
                try:
                    source = await tv.current_source()
                except SamsungTVError:
                    source = None
                if not opts.json_output:
                    if source is not None:
                        click.echo(f"No foreground app (current source: {_source_text(source)})")
                    else:
                        click.echo("No foreground app")
                return None
            return app

    app = _run(opts, run())
    if opts.json_output:
        _echo_json(app)
    elif app is not None:
        click.echo(_app_text(app))


@apps_group.command("launch")
@click.argument("target")
@click.option(
    "--wait", type=click.FloatRange(min=0), default=0, help="Wait until the app is visible for up to SECONDS."
)
@click.pass_obj
def apps_launch(opts: CliOptions, target: str, wait: float) -> None:
    """Launch an app by numeric SmartHub ID or installed app name."""

    async def run() -> dict[str, Any]:
        async with _open_tv(opts) as tv:
            app_id = await tv.resolve_app_id(target)
            started = time.monotonic()
            try:
                app = await tv.launch_app(app_id, wait=wait)
            except TimeoutError as exc:
                raise click.ClickException(f"{target!r} was not visible after {wait:.1f}s") from exc
            elapsed = time.monotonic() - started if wait else None
            if app is None:
                app = await tv.app_status(app_id)
            return {"id": app_id, "app": app, "visible_after": elapsed}

    result = _run(opts, run())
    if opts.json_output:
        _echo_json(result)
    else:
        suffix = (
            f" - visible after {result['visible_after']:.2f}s" if result["visible_after"] is not None else ""
        )
        click.echo(f"Launched {_app_text(result['app'])}{suffix}")


@apps_group.command("stop")
@click.argument("target")
@click.pass_obj
def apps_stop(opts: CliOptions, target: str) -> None:
    """Stop an app by numeric SmartHub ID or installed app name."""

    async def run() -> str:
        async with _open_tv(opts) as tv:
            app_id = await tv.resolve_app_id(target)
            await tv.stop_app(app_id)
            return app_id

    app_id = _run(opts, run())
    _emit(opts, {"id": app_id, "stopped": True}, f"Stopped {target} ({app_id})")


@apps_group.command("status")
@click.argument("target")
@click.pass_obj
def apps_status(opts: CliOptions, target: str) -> None:
    """Show installation/running/visible status for an app."""

    async def run() -> tuple[str, AppInfo | None]:
        async with _open_tv(opts) as tv:
            app_id = await tv.resolve_app_id(target)
            return app_id, await tv.app_status(app_id)

    app_id, app = _run(opts, run())
    if opts.json_output:
        _echo_json({"id": app_id, "app": app})
    elif app is None:
        click.echo(f"{target} ({app_id}) is not installed")
    else:
        click.echo(
            f"{_app_text(app)}  version={app.version or 'unknown'}  "
            f"running={'yes' if app.running else 'no'}  visible={'yes' if app.visible else 'no'}"
        )


@apps_group.command("recent")
@click.pass_obj
def apps_recent(opts: CliOptions) -> None:
    """List recent app tiles from MobileBFF."""

    tiles = opts.call(lambda tv: tv.mobilebff.recent_tiles())
    _emit(opts, tiles, _tile_lines(tiles))


@apps_group.command("recommended")
@click.pass_obj
def apps_recommended(opts: CliOptions) -> None:
    """List recommended app tiles from MobileBFF."""

    tiles = opts.call(lambda tv: tv.mobilebff.recommended_tiles())
    _emit(opts, tiles, _tile_lines(tiles))


@apps_group.command("previews")
@click.argument("request_id")
@click.pass_obj
def apps_previews(opts: CliOptions, request_id: str) -> None:
    """Show preview sections for an app tile id (for example d/webapp@3201907018807)."""

    sections = opts.call(lambda tv: tv.mobilebff.app_tile_previews(request_id))
    if opts.json_output:
        _echo_json(sections)
        return
    if not sections:
        click.echo("(no preview sections)")
        return
    for section in sections:
        click.echo(
            f"{section.get('sectionTitle', '')} [{section.get('sectionId', '')}]: "
            f"{len(section.get('previewTiles', []))} preview(s)"
        )
        for tile in section.get("previewTiles", []):
            click.echo(f"  {tile.get('previewId', '')}  {tile.get('title', '')}")


@apps_group.command("functions")
@click.argument("request_id")
@click.pass_obj
def apps_functions(opts: CliOptions, request_id: str) -> None:
    """Show function sections for an app tile id."""

    sections = opts.call(lambda tv: tv.mobilebff.app_tile_functions(request_id))
    if opts.json_output:
        _echo_json(sections)
        return
    if not sections:
        click.echo("(no function sections)")
        return
    for section in sections:
        click.echo(
            f"{section.get('sectionTitle', '')} [{section.get('sectionId', '')}]: "
            f"{len(section.get('functionTiles', []))} function(s)"
        )
        for tile in section.get("functionTiles", []):
            click.echo(f"  {tile.get('functionId', '')}  {tile.get('title', '')}")


@apps_group.command("icon")
@click.argument("icon_path")
@click.option(
    "--output",
    "-o",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write decoded image bytes to this file.",
)
@click.pass_obj
def apps_icon(opts: CliOptions, icon_path: str, output: Path | None) -> None:
    """Fetch an icon (get.icon) and optionally save it to a file."""

    icon = opts.call(lambda tv: tv.mobilebff.icon(icon_path))
    if icon is None:
        raise click.ClickException("No icon returned")
    if output is not None:
        data = base64.b64decode(icon.base64)
        output.write_bytes(data)
        _emit(opts, {"path": str(output), "bytes": len(data)}, f"Saved {len(data)} bytes to {output}")
    elif opts.json_output:
        _echo_json(icon)
    else:
        click.echo(icon.base64)
