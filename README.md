# aiosamsungtv

Control a Samsung Tizen TV from Python or the command line over your local network.
Switch HDMI inputs, launch apps, send remote keys and follow what’s on screen
without a Samsung account.

**Early beta.** Tested on a 2020 Q80T. Available controls depend on the model,
firmware and current input. Reports from other TVs are especially welcome.

## Installation

Use Python 3.11 or newer. The package includes the command-line client.

```sh
python -m pip install --pre aiosamsungtv
```

## Connect to your TV

Turn on the TV and find its address with `aiosamsungtv discover`, or check
your TV’s network settings. Discovery reads Samsung MediaRenderer and DIAL
advertisements without pairing; it cannot confirm model compatibility.
Replace the address below with the TV’s local IP address.
The first command saves the address for future CLI sessions. The second
checks what the TV advertises without asking you to pair.

```sh
aiosamsungtv config set-host 192.168.1.50
aiosamsungtv capabilities
```

Pair each service you want to use. Run one command at a time and approve
the prompt on the TV.

| For | Run |
| --- | --- |
| Remote keys and text entry | `aiosamsungtv pair remote` |
| IP Control, including power, inputs and picture settings | `aiosamsungtv pair ip` |

The CLI saves pairing tokens in `~/.config/aiosamsungtv/tokens.json`.
Keep this file private. For multiple TVs, use a separate `--store` for each
TV and client name, including when you pair.

```sh
aiosamsungtv --host 192.168.1.51 --store ~/.config/aiosamsungtv/bedroom.json pair remote
```

## Everyday controls

| Task | Command |
| --- | --- |
| Check power, input, app and audio | `aiosamsungtv state` |
| Show available inputs | `aiosamsungtv sources` |
| Switch to HDMI 2 | `aiosamsungtv source HDMI2` |
| Find installed apps | `aiosamsungtv apps list` |
| Open Netflix | `aiosamsungtv apps launch Netflix` |
| Press Home | `aiosamsungtv key home` |
| Set TV speaker volume | `aiosamsungtv volume 15` |
| Wake the TV | `aiosamsungtv power on` |
| Stream changes as JSON | `aiosamsungtv --json watch` |

Use `aiosamsungtv --help` to explore commands or add `--help` to a group
such as `aiosamsungtv ip --help`.

## Python

To discover local candidates without a known IP address:

```python
from aiosamsungtv import discover_tvs

# Inside an async function:
for device in await discover_tvs():
    print(device.host, device.name, device.model, device.services)
```

Reuse the CLI pairing by passing the same token file and client name.
Without a token store, the Python client keeps pairing information in memory.

```python
import asyncio

from aiosamsungtv import SamsungTV
from aiosamsungtv.tokens import FileTokenStore


async def main():
    store = FileTokenStore("~/.config/aiosamsungtv/tokens.json")
    async with SamsungTV("192.168.1.50", token_store=store) as tv:
        print(await tv.state())
        await tv.set_source("HDMI2", wait=5)


asyncio.run(main())
```

To pair directly from Python, call `await tv.pair_remote()` or
`await tv.pair_ip_control()` once inside the context manager.
Use `await tv.state()` to refresh the TV state and `tv.snapshot` to read
the last known state without a network request.

## Watch for changes

`tv.watch()` establishes a baseline and yields changes after that. For example,
define this function and call `await follow(tv)` inside the TV context above.

```python
from contextlib import aclosing

from aiosamsungtv.events import AppChanged, SourceChanged


async def follow(tv):
    async with aclosing(tv.watch()) as events:
        async for event in events:
            if isinstance(event, SourceChanged):
                print("Input", event.source)
            elif isinstance(event, AppChanged):
                print("App", event.app)
```

| Change | How it arrives | Default polling interval |
| --- | --- | --- |
| Volume, mute and DLNA playback | UPnP event from the TV | None |
| Power and input | Local polling | 0.5 seconds each |
| Foreground app | Local polling | 1.5 seconds |

The client checks the foreground app only while the TV is on and no input
is active. Short transitions between polls can be missed. Adjust `source_interval`,
`app_interval` and `power_interval` in seconds on `tv.watch()`. Only one
watcher can run per client. The [runnable example](https://github.com/BookCatKid/aiosamsungtv/blob/main/examples/demo.py)
prints the initial state and every change.

## Protocol access

For model-specific features, call the protocol clients on the same TV instance.
Check `await tv.capabilities()` first. A TV may advertise a service while
restricting individual commands on the current input.

| Task | Python |
| --- | --- |
| Read device information over REST | `await tv.rest.device_info()` |
| List source tiles with MobileBFF | `await tv.mobilebff.sources()` |
| Read app preview/function tiles | `await tv.mobilebff.preview_sections(tile.id)`, `await tv.mobilebff.function_sections(tile.id)` |
| Read picture mode via IP Control | `await tv.ip_control.get_picture_mode()` |
| Check Netflix through DIAL | `await tv.dial.app_state("Netflix")` |
| Read the current artwork on The Frame | `await tv.art.get_current_artwork()` |

## Common questions

### Why is an installed app missing?

Some TVs don’t return a complete app list. The standard scan checks 153 known
app IDs. Try `aiosamsungtv --app-scan extensive apps list --refresh` to check all 2,376
IDs in the bundled catalog. This takes longer. If you know the app ID, you
can pass it directly to `apps launch`.

### Why does wake work only briefly after standby?

The TV can stop answering IP Control requests while asleep. By default,
`power on` also sends Wake-on-LAN. Both pairing methods try to save the
TV’s Wi-Fi MAC address. Enable **Power On with Mobile** on the TV and use
`aiosamsungtv power on --method wol` to test wake independently. If the TV
didn’t report its address, supply it with `--mac`.

### Does this work with The Frame?

The Art Mode client can query settings and select artwork. Try
`aiosamsungtv art status` to check its current mode.
Frame hardware testing is still needed. Image uploads and thumbnail
downloads are incomplete.

## Contributing

[Report an issue](https://github.com/BookCatKid/aiosamsungtv/issues/new?template=bug.md)
or send a pull request. Please include your TV model, firmware version,
connection type and redacted logs when reporting a bug.

The WebSocket remote uses [samsungtvws](https://github.com/xchwarze/samsung-tv-ws-api).
Thanks to [potatosalad](https://github.com/potatosalad) for the
[Samsung TV protocol research](https://github.com/TheFab21/ha-samsungtv-smart/tree/576e7f069d75da38b3a77823e2df3fa397f3fba3/notes/QN55LS03FAFXZA).

[Changelog](https://github.com/BookCatKid/aiosamsungtv/blob/main/CHANGELOG.md) ·
[LGPL-3.0-only](https://github.com/BookCatKid/aiosamsungtv/blob/main/LICENSE)
