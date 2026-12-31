"""Command-line interface for :mod:`aiosamsungtv`.

Run ``aiosamsungtv --help`` (or ``python -m aiosamsungtv --help``).
Tokens are stored in a JSON file: ``~/.config/aiosamsungtv/tokens.json``
by default; use ``--store`` or ``AIOSAMSUNGTV_STORE`` to choose another path.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import click

from . import __version__
from ._cli import apps, art, controls, device, ip, media, status
from ._cli.common import (
    APP_SCAN_ENV,
    DEFAULT_STORE_PATH,
    HOST_ENV,
    NAME_ENV,
    STORE_ENV,
    CliOptions,
    _load_config,
)
from .tokens import FileTokenStore

# ---------------------------------------------------------------------------- root group


@click.group(
    context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 110},
    invoke_without_command=False,
)
@click.version_option(__version__, prog_name="aiosamsungtv")
@click.option(
    "--host",
    "-H",
    envvar=HOST_ENV,
    help=f"TV IP address or hostname (env {HOST_ENV}; default from config).",
)
@click.option(
    "--store",
    type=click.Path(dir_okay=False, path_type=Path),
    envvar=STORE_ENV,
    help=f"Token store file (env {STORE_ENV}; default ~/.config/aiosamsungtv/tokens.json).",
)
@click.option(
    "--name",
    envvar=NAME_ENV,
    default=lambda: _load_config().get("name") or "aiosamsungtv",
    show_default="configured name or aiosamsungtv",
    help=f"Client name shown on the TV and bound to the remote token (env {NAME_ENV}).",
)
@click.option(
    "--app-scan",
    type=click.Choice(["standard", "extensive"]),
    default="standard",
    show_default=True,
    envvar=APP_SCAN_ENV,
    help="App discovery scan: standard scans the 153 core IDs; extensive scans the full store catalog.",
)
@click.option(
    "--ip-port",
    type=click.IntRange(1, 65535),
    default=None,
    help="Fixed IP Control port (default: auto 1516/1515).",
)
@click.option(
    "--rest-port",
    type=click.IntRange(1, 65535),
    default=None,
    help="Fixed REST port (default: auto 8001/8002).",
)
@click.option(
    "--remote-port",
    type=click.IntRange(1, 65535),
    default=None,
    help="Fixed remote websocket port (default: auto 8002/8001).",
)
@click.option(
    "--mobilebff-port",
    type=click.IntRange(1, 65535),
    default=None,
    help="Fixed MobileBFF port (default: auto 8002/8001).",
)
@click.option("--json", "json_output", is_flag=True, help="Emit JSON instead of text.")
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging and tracebacks.")
@click.pass_context
def cli(
    ctx: click.Context,
    host: str | None,
    store: Path | None,
    name: str,
    app_scan: str,
    ip_port: int | None,
    rest_port: int | None,
    remote_port: int | None,
    mobilebff_port: int | None,
    json_output: bool,
    verbose: bool,
) -> None:
    """Local control and state for Samsung Tizen TVs over the LAN.

    \b
    Common examples:
      aiosamsungtv --host 192.168.1.50 state
      aiosamsungtv --host 192.168.1.50 apps launch Netflix
      aiosamsungtv --host 192.168.1.50 source HDMI2
      aiosamsungtv --host 192.168.1.50 key home
      aiosamsungtv --host 192.168.1.50 watch
      aiosamsungtv config set-host 192.168.1.50
    """

    if verbose:
        logging.basicConfig(level=logging.DEBUG)
    store_path = (store or Path(os.environ.get(STORE_ENV, str(DEFAULT_STORE_PATH)))).expanduser()
    ctx.obj = CliOptions(
        host=host,
        store=FileTokenStore(store_path),
        store_path=store_path,
        json_output=json_output,
        verbose=verbose,
        name=name,
        app_scan=app_scan,
        ip_port=ip_port,
        rest_port=rest_port,
        remote_port=remote_port,
        mobilebff_port=mobilebff_port,
    )


cli.add_command(status.discover_command)
cli.add_command(status.info_command)
cli.add_command(status.state_command)
cli.add_command(status.watch_command)
cli.add_command(status.capabilities_command)
cli.add_command(apps.apps_group)
cli.add_command(controls.sources_command)
cli.add_command(controls.source_command)
cli.add_command(controls.key_command)
cli.add_command(controls.text_command)
cli.add_command(controls.volume_command)
cli.add_command(controls.mute_command)
cli.add_command(media.playback_group)
cli.add_command(media.upnp_group)
cli.add_command(media.bff_group)
cli.add_command(ip.ip_group)
cli.add_command(art.art_group)
cli.add_command(device.dial_group)
cli.add_command(device.power_group)
cli.add_command(device.pair_group)
cli.add_command(device.config_group)


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
