# aiosamsungtv

Control Samsung Tizen TVs over the local network with Python 3.11+ or the
`aiosamsungtv` command. The client opens connections on demand. Reading
device capabilities does not pair a remote or open an event listener.

Protocol research includes [potatosalad’s Samsung firmware notes](https://github.com/TheFab21/ha-samsungtv-smart/tree/576e7f069d75da38b3a77823e2df3fa397f3fba3/notes/QN55LS03FAFXZA).

[Source code](https://github.com/BookCatKid/aiosamsungtv) · [Report a bug](https://github.com/BookCatKid/aiosamsungtv/issues/new?template=bug.md) · [Changelog](https://github.com/BookCatKid/aiosamsungtv/blob/main/CHANGELOG.md)

## Installation

Install the [first beta from PyPI](https://pypi.org/project/aiosamsungtv/0.1.0b1/) with Python 3.11 or newer.

```sh
python -m pip install aiosamsungtv==0.1.0b1
aiosamsungtv --version
```

For development, clone the [repository](https://github.com/BookCatKid/aiosamsungtv) and run
`python -m pip install -e ".[dev]"` from its root.

## Compatibility

This is an early beta for Tizen TVs. Hardware validation covers
one model so far. Start with `capabilities` and check each protocol independently.

| Feature | Coverage and limits |
|---|---|
| IP Control | 57 Q80T firmware-map commands plus documented newer TV/AV/HTV commands (111 total catalogue entries), typed helpers (including `get_power()`, individual picture getters, `get_art_mode()` and orientation/channel helpers), required-parameter validation, error classification and state-scoped refusal caching. Pairing and command availability vary. HTTPS tries 1516 then 1515 and remembers the working port; fix it with `ip_port`. |
| Remote | Secure WebSocket keys and text. Legacy encrypted Orsay and port 55000 remotes are outside this client. |
| Apps and inputs | Standard 153-ID scan by default or extensive full-catalog scan; REST app status/launch fallback and REST best-effort close; DIAL and MobileBFF launches. Installed-app coverage depends on the selected scan and TV app set. |
| The Frame | IP Control Art Mode command plus documented Art app channel client (`tv.art`, all 54 request names, typed settings/device-info/content/broadcast models, matte/category enums, COSS request helpers, `tv.art_feature_flags()`). Hardware unverified on the test TV (`FrameTVSupport=false`); D2D byte transport is blocked pending Frame art-app binaries/wire capture. |
| MediaRenderer | Advertised UPnP actions and GENA events. Available actions depend on output and playback state. |
| Ex-Link / RS-232 | Evaluated separately: physical One Connect UART/root automation service, not a stock LAN protocol; no runtime support in this client. |
| Cloud | No SmartThings dependency or cloud fallback. |

## Quick start

```sh
aiosamsungtv --host 192.168.1.50 capabilities
aiosamsungtv --host 192.168.1.50 state
```

```python
import asyncio

from aiosamsungtv import SamsungTV


async def main() -> None:
    async with SamsungTV("192.168.1.50") as tv:
        state = await tv.state()
        if state.source:
            print(state.source.title)
        elif state.app:
            print(state.app.name)

        # Optional controls. A timeout means the change was not confirmed.
        await tv.launch_app("Netflix", wait=15)
        await tv.set_source("HDMI1", wait=5)


asyncio.run(main())
```

App controls accept installed names, numeric SmartHub IDs and `AppInfo` objects.
Names must match a single installed app, ignoring case. The inventory combines
the bundled catalog and TV tiles. By default `installed_apps()` scans the 153
standard IDs; pass `app_scan="extensive"` to `SamsungTV` or
`installed_apps(scan="extensive")` to scan the full store catalog. The latest
inventory is saved in the configured token store, so new clients skip the first
scan; call `installed_apps(refresh=True)` to rescan. `app_scan_missing` lists
IDs that missed the latest scan, and `allow_partial=True` returns answered apps
instead of raising. Call `invalidate_app_inventory()`, `app_installed()` or
`app_removed()` after changing installed apps. Unknown IDs outside the selected
scan set may be missed.

Source controls accept an input name, a unique title, a full tile ID or a
`Source`. HDMI names use IP Control when paired. Otherwise the client resolves
the TV's MobileBFF tile and selects it without IP pairing. Without `wait`,
both controls return after acknowledgement. With a positive timeout they return
the confirmed app or source, or raise `TimeoutError`.

## Waking a TV

Enable Power On with Mobile. Both `pair_remote()` and `pair_ip_control()`
save the reported Wi-Fi MAC in the configured token store. New clients load
it automatically. For existing pairings, run `info` or call `device_info()`
once while the TV is on. If the TV uses Ethernet or omits its Wi-Fi MAC,
supply the active address with `mac=` during pairing or `--mac` at wake time.
For optional IP Control, enable IP Remote and pair once with the TV on.
Use a separate token store per TV.

```sh
aiosamsungtv --host 192.168.1.50 pair ip
aiosamsungtv --host 192.168.1.50 power on --method ip
aiosamsungtv --host 192.168.1.50 power on
```

```python
from aiosamsungtv import SamsungTV
from aiosamsungtv.tokens import FileTokenStore


async def turn_on(host: str) -> bool:
    store = FileTokenStore("~/.config/aiosamsungtv/tokens.json")
    async with SamsungTV(host, token_store=store) as tv:
        return await tv.power_on()
```

The default `auto` method starts Wake-on-LAN immediately. When paired it
also sends `powerControl(power="powerOn")` concurrently. This follows
[Samsung’s IP Control guidance](https://image-us.samsung.com/SamsungUS/samsungbusiness/tv-ci-resources/Samsung-IP-Control.pdf#page=3).
The IP server can stop responding shortly after standby. Both paths use
REST to confirm power. Use `method="ip"` to prohibit broadcasts
or `method="wol"` to skip IP Control. IP-only transport errors propagate.
A confirmation timeout returns `False`. The low-level `wake()` sends packets
without checking the result.

`power_off()` uses paired discrete IP Control `powerOff` when available and
otherwise sends the remote `KEY_POWER` toggle after confirming the TV is on.
It waits for REST to report standby or off: `True` confirms off, `False` means
the TV is still on at the timeout, and `None` means the state is unknown. Use
`method="ip"` or `method="remote"` to force one path. The CLI exposes
`--method` and `--timeout`.

```sh
aiosamsungtv --host 192.168.1.50 power off --method ip
```

## Capabilities

```python
async with SamsungTV(host) as tv:
    report = await tv.capabilities()
    print(report.supports("FrameTVSupport"))
    print(report.has_action("RenderingControl", "SetVolume"))
    print(report.dial)
    print(report.errors)
    flags = await tv.model_flags()
    art_flags = await tv.art_feature_flags()
    gate = await tv.picture_setting_gate("localDimmingControl")
```

| Field | Source | Meaning |
|---|---|---|
| `flags` | Samsung HTTP `/api/v2/` | Boolean support flags and decoded `isSupport` entries |
| `upnp` | MediaRenderer description and service XML | Advertised SOAP action names by service |
| `dial` | DIAL device description | Capability names and locations |
| `errors` | Per-protocol failures | Other successful results remain usable |

A missing flag or unavailable service description gives `None`. An explicit
`False` flag is different. Advertised actions still depend on device state.
For example, volume control may be unavailable on optical output. Use
`tv.upnp.get_current_transport_actions()` after connecting the renderer for
current DLNA playback actions. There is no known complete IP Control or
MobileBFF capability list. The bundled command registry describes candidate
commands across devices. The `ip list` command marks 16 names found only
in firmware string lists as `unconfirmed`. Use `tv.ip_control.call(name)` to
try a registered getter on a model that supports it. A missing method on one
TV says little about other models.

Use `await tv.mobilebff.is_app_installed(app_id)` for a three-way result.
An explicit answer gives `True` or `False`. A reply with no installation
state gives `None`. A timeout raises an exception. For a raw handler reply,
use `tv.mobilebff.call(handler, **params)`.

`await tv.art.get_content_list(category_id)` returns `ArtContent` objects.
Each object retains the TV's original fields in `.raw`.

## Watching changes

```python
from contextlib import aclosing

async with SamsungTV(host) as tv:
    async with aclosing(tv.watch()) as events:
        async for event in events:
            print(event, tv.snapshot)
```

`state()` reads the TV. `snapshot` reads the last observed state without I/O.
The watch stream takes a baseline and emits changes. An active source skips
foreground app scans. For eager MobileBFF and UPnP setup use `await tv.connect()`
inside the context.

### Command line

Installing the package adds the `aiosamsungtv` command (also runnable as
`python -m aiosamsungtv`). Global options come before the command:

```sh
aiosamsungtv --host 192.168.1.50 state
aiosamsungtv --host 192.168.1.50 apps launch Netflix --wait 10
aiosamsungtv --host 192.168.1.50 source HDMI2 --wait 3
aiosamsungtv --host 192.168.1.50 key home down enter
aiosamsungtv --host 192.168.1.50 volume 20
aiosamsungtv --host 192.168.1.50 --json watch
aiosamsungtv --host 192.168.1.50 ip states
aiosamsungtv --host 192.168.1.50 ip set pictureModeControl Standard
aiosamsungtv --host 192.168.1.50 dial launch Netflix
aiosamsungtv --host 192.168.1.50 upnp call AVTransport GetTransportInfo
```

Run `aiosamsungtv --help` or `aiosamsungtv <command> --help` for details.
Place global options before the command.

| Option | Behavior |
|---|---|
| `-H`, `--host` | TV address. Also accepts `AIOSAMSUNGTV_HOST`. |
| `--store` | Token file. Defaults to `~/.config/aiosamsungtv/tokens.json`. Override with `AIOSAMSUNGTV_STORE`. |
| `--name` | Client name bound to the remote token. Defaults to `name` in `~/.config/aiosamsungtv/config.json` or `aiosamsungtv`. Override with `AIOSAMSUNGTV_NAME`. |
| `--app-scan` | Choose `standard` for 153 core IDs or `extensive` for the full catalog. Defaults to `standard`. Also accepts `AIOSAMSUNGTV_APP_SCAN`. |
| `--ip-port`, `--rest-port`, `--remote-port`, `--mobilebff-port` | Fix a port or omit it for automatic selection. |
| `--json` | Print JSON. The `watch` command emits JSON Lines. |
| `-v`, `--verbose` | Show debug logs and tracebacks. |

| Command | What it does |
|---|---|
| `capabilities` | Read advertised features with partial results per protocol |
| `info`, `state` | Device metadata and state snapshot (power, source, app, volume, playback) |
| `watch` | Stream typed change events (`--count`, `--duration`, interval options) |
| `apps list / current / launch / stop / status` | Installed app scan (saved in the token store; `--refresh`, `--allow-partial`), foreground app, launch/stop by ID or name |
| `apps recent / recommended / previews / functions / icon` | MobileBFF tile extras and icon download |
| `sources`, `source [INPUT]` | List source tiles; show or switch input (`--wait` to poll until current) |
| `key`, `text` | Remote keys with aliases (`home`, `up`, `enter`, `back`...), repeat/hold, and IME text |
| `volume [LEVEL]`, `mute [status|on|off|toggle]` | TV internal-speaker volume/mute (RenderingControl) |
| `playback status|play URL|pause|resume|stop|seek` | DLNA/DMR playback |
| `upnp call SERVICE ACTION KEY=VALUE...` | Raw MediaRenderer SOAP action escape hatch |
| `bff call HANDLER KEY=VALUE...` | Raw MobileBFF request escape hatch |
| `ip states|video|list|call|get|set|apps|launch|key` | IP Control command registry and calls |
| `art status|mode|settings|info|content|request` | Art app channel status/settings/info/content and documented raw requests |
| `dial state|launch|info` | DIAL app state/launch, description and SCPD actions |
| `power status|on|off` | Power state, IP Control or Wake-on-LAN power on, confirmed IP or remote power off |
| `pair remote|ip` | Pair the remote channel or IP Control (accept the TV prompt) |
| `config set-host HOST`, `config show` | Save the default host; show config/token paths |

Examples:

```sh
# One-time host setup (then omit --host)
aiosamsungtv config set-host 192.168.1.50

# Pair once; tokens are saved in the store file
aiosamsungtv pair remote
aiosamsungtv pair ip

# Human output or JSON
aiosamsungtv state
aiosamsungtv --json state
aiosamsungtv info
```

Use a separate store path per TV. Tokens are stored in a single JSON file by `FileTokenStore` with `0600`
permissions; point `--store` / `AIOSAMSUNGTV_STORE` at a different path if needed.

### Pairing

- **RemoteControl (port 8002):** on the first connection the TV shows an
  Allow/Deny prompt. Accept it; the TV returns a token that is captured and
  passed to your `TokenStore`. `await tv.pair_remote()` forces a new pairing.
  Denying the prompt marks the client as denied in the TV's device manager,
  which blocks local channels and UPnP until the device is allowed again.
- **Cursor and password fields.** `mouse_move(x, y, duration=...)`,
  `mouse_click()`, `mouse_press()` and `mouse_release()` send virtual cursor
  commands over RemoteControl. `send_password()` uses the same IME text path
  as `send_text()`; the TV reports password fields through
  `ime_state.password` in `ms.remote.imeStart`/`imeUpdate` events.
- **MobileBFF (port 8002):** uses the unauthenticated channel.
- **IP Control (port 1516):** `await tv.pair_ip_control()` sends
  `createAccessToken`; accept the prompt on the TV while the TV is on. Firmware
  authorization errors raise `AuthenticationError`; pairing clears the old
  token before requesting a new one and restores it if pairing fails.

### State and events

`TVState` has `power`, `source`, `app`, `volume`, `muted`, `playback`.

| Field / event | Source | Delivery |
|---|---|---|
| `PowerChanged` | `GET /api/v2/` → `device.PowerState` | poll (`power_interval`, default 0.5 s) |
| `SourceChanged` | MobileBFF `get.extsources`, `currentSource == "True"` | poll (`source_interval`, default 0.5 s) |
| `AppChanged` | MobileBFF pipelined `ms.application.get`, `visible: true` | poll (`app_interval`, default 1.5 s) |
| `VolumeChanged`, `MuteChanged` | UPnP RenderingControl GENA | push |
| `PlaybackChanged` | UPnP AVTransport GENA | push |

`watch()` polls power, source and foreground-app state at the configured
intervals and delivers volume/mute/DLNA playback changes via GENA push.

## Protocol notes

- **Foreground app detection uses a batched scan.** `foreground_app()` sends
  `ms.application.get` for installed IDs on one MobileBFF websocket and takes
  the app with `visible: true`; a full batch of installed apps takes under a
  second on the tested TV.
- **`get.extsources` is the source truth.** While an app is foreground,
  `current_source()` returns `None` and `(await tv.state()).app` identifies the foreground
  app. IP Control `getTVStates` reports TV settings and current input.
- **GENA volume/mute covers the TV internal speakers.** With optical/ARC
  output the TV routes remote volume/mute to the attached device; manage that
  device through its own local API.
- **GENA AVTransport covers DLNA/DMR playback** (state, URI, DIDL metadata,
  durations, byte position). `state.app` reports foreground identity only.
- **Fallbacks.** Reported `DMP_available` and `remote_available` flags skip
  unavailable UPnP and remote paths. App status and launch fall back to REST
  `/api/v2/applications/<id>` when MobileBFF is unavailable; REST close is
  best-effort because DELETE returned true without stopping the visible app.
  When UPnP is unavailable, volume, mute and state use IP Control
  `getTVStates` and its setters; unsupported IP input falls back to a
  MobileBFF source tile, and unsupported IP `powerOff` falls back to the
  remote key in auto mode. Control fallbacks are not repeated after an
  ambiguous transport timeout (`SamsungTVError.ambiguous` is true).
- **UPnP callback listener.** The default binds the local LAN address on an
  OS-assigned port. Set `callback_host` and `callback_port` to override it.
- **IP Control TLS.** Port 1516 uses a 1024-bit DH key, so `IpControl` uses a
  dedicated non-verifying SSL context with `SECLEVEL=1` for that endpoint.
- **Port selection.** REST tries 8001 then 8002, remote and MobileBFF try 8002
  then 8001, and IP Control tries 1516 then 1515. A working port is remembered
  in the token store; constructor arguments or CLI `--*-port` options fix a
  port and disable fallback. Pairing rejection does not switch ports.
- **Installed apps are candidate-based.** The bundled
  [catalog](https://github.com/BookCatKid/aiosamsungtv/blob/main/src/aiosamsungtv/data/apps.json) contains app IDs and names from
  the TV store catalog and installed app registry. Extend or override it with
  `app_catalog={...}`. `installed_apps()` scans the standard 153 IDs and home
  tiles by default; `app_scan="extensive"` scans every catalog ID. Results are
  cached per instance and saved in the token store for fresh clients. Missing
  IDs are exposed through `app_scan_missing`; install/remove hooks clear the
  saved inventory.
- **MobileBFF readiness.** The MobileBFF channel emits
  `notify.service.status` with `{"status": "ready"}` on connect;
  `watch()` combines GENA push with polling for state changes. The channel
  reconnects on the next request after a service restart and keeps registered
  event listeners.
- **Wake-on-LAN.** Enable the TV's "Power On with Mobile" setting for Wake-on-LAN;
  reuse the same token store for pairing and wake.
- **DIAL.** `Dial.launch("Netflix")` returns the TV's run location; state is
  read from `/ws/app/<name>`. The DIAL description/SCPD on 7678 exposes
  `SendKeyCode(KeyCode, KeyDescription)`. Stop and foreground state use
  MobileBFF `stop_app()`/`foreground_app()`.
- **Text input.** `send_text()` sends `custom.remote.textReceived` +
  `SendInputString` (+ `SendInputEnd`) on the remote channel to the focused
  TV input field.

## Dependencies

- `samsungtvws` - RemoteControl keys and pairing.
- `async-upnp-client` - SSDP/DLNA DMR profile, SOAP actions, GENA
  subscriptions, automatic resubscription, `LastChange` parsing (and
  `python-didl-lite`/`defusedxml`).
- `wakeonlan` - magic packets.
- `aiohttp` / `websockets` - HTTP and websocket transports.
- `click` - CLI parsing and help.

## Architecture

```
src/aiosamsungtv/
  tv.py          SamsungTV facade, state cache, polling watcher
  models.py      TVState, DeviceInfo, Source, AppInfo, Tile, PlaybackState, ...
  events.py      typed change events + diff_state()
  mobilebff.py   multiplexed MobileBFF websocket
  _channel.py    shared WebSocket handshake and port fallback
  msf.py         generic channel transport and event dispatch
  art.py         Art client and request routing
  art_events.py  Art broadcasts
  art_models.py  Art response types, settings and matte helpers
  remote.py      key/text channel, pairing, token capture (samsungtvws)
  rest.py        /api/v2/ device info and app fallbacks (aiohttp)
  upnp.py        MediaRenderer DMR actions + GENA subscriptions
  ipcontrol.py   HTTPS JSON-RPC client, command registry and pairing
  dial.py        7678 description/SCPD + 8080 DIAL app state/launch
  net.py         local IP detection and Wake-on-LAN
  tokens.py      TokenStore protocol, MemoryTokenStore, FileTokenStore
  catalog.py     bundled candidate app IDs
  cli.py, _cli/  command registration and command groups
  monitor.py     state polling and event lifecycle
  apps.py        installed app discovery and foreground lookup
  capabilities.py  read-only feature discovery
  __main__.py    python -m aiosamsungtv entry point
  data/apps.json bundled app IDs and names
  data/ip_commands.json  binary-derived IP Control command registry
```

Import `SamsungTV` from `aiosamsungtv`. Import other types directly from their
modules, for example `ArtModeChanged` from `aiosamsungtv.art_events`.
Use `async with SamsungTV(host)` or call `await tv.close()` to release resources.
All networking is `asyncio`-based.

## Hardware verification

On 2026-12-30 the QN55Q80TAFXZA (Tizen 5.5) reported 13 support flags,
41 renderer actions and one DIAL capability. A second client observed input,
app, volume, mute and playback changes. The watcher recovered after standby
and Wake-on-LAN. The renderer rejected time seeking during the test video
with UPnP error 701 despite listing Seek in its service description.

IP Control woke the TV from fresh standby in 1.2 seconds with no broadcast.
IP-only wake timed out after both 32 and 90 seconds in standby. In the
90-second trial Wake-on-LAN restored power in 2.1 seconds. Timing and
network availability vary by model. Live `msf-server` and `remote-server`
restarts preserved stored pairings; MobileBFF recovered on the next completed
retry in 14.8 seconds, while Remote, IP Control and DIAL requests succeeded
without pairing prompts.

Coverage across the hardware runs

- **REST (`/api/v2/`)** - device metadata and `PowerState`.
- **MobileBFF** - handshake, home tiles, source tiles, app status scans,
  foreground lookup, recent/recommended tiles, Netflix previews/functions,
  icons, system-info calls, launch and stop.
- **IP Control** - full binary command registry; getters, idempotent setters
  for input/picture/sound/video controls, first-screen app list, direct-access
  lookup, and `remoteKeyControl`/`inputSourceControl` live checks.
- **DIAL** - description/SCPD parsing and end-to-end Netflix launch → visible
  via MobileBFF → MSF stop → DIAL stopped state → HDMI1 restore.
- **UPnP MediaRenderer** - full service/action inventory (41 actions), all
  read-only SOAP actions live-checked, plus mutating playback probes
  (play/pause/seek/stop, next-URI queueing, transport actions, presets,
  internal-speaker volume/mute with GENA events, and optical error handling).
- **Remote channel** - connect with a stored pairing token, key sends
  (`KEY_HOME`, `KEY_RETURN`, ...), and IME text payload sends
  (`custom.remote.textReceived` + `SendInputString` + `SendInputEnd`).
- **CLI** - live walkthrough of `config`, `info`, `state`, `sources`,
  `apps list/launch/current/stop`, `ip states/video/get/set`, `volume`,
  `power status`, `dial state/info`, `upnp call`, `bff call`, `watch`, `key
  home/back`, `text`, `source`, and JSON output; TV restored to HDMI1.
- **`watch()`** - streams stay quiet while idle; a controlled input switch
  emits `SourceChanged` for HDMI2 then HDMI1.
- **Tests** - unit tests cover models, events, token stores, catalog, MobileBFF
  wire handling, Remote key/text payloads, IP Control registry/helpers, UPnP
  SOAP wrappers, DIAL XML/SOAP parsing, CLI wiring/formatting and the watcher
  with fakes.

## Feedback

[Report a bug](https://github.com/BookCatKid/aiosamsungtv/issues/new?template=bug.md) or open a PR.
For bugs, please include your TV model, firmware version, whether you use Wi-Fi or Ethernet, and redacted logs.

## License

LGPL-3.0-only. The bundled app catalog in
`src/aiosamsungtv/data/apps.json` is generated from the TV store catalog
and installed app registry.
