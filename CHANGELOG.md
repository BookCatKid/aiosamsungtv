# Changelog

## 0.1.0b1 (2026-12-30)

First public beta of the async Python client and CLI for local Samsung Tizen TV control.

- Discover device flags, DIAL capabilities and UPnP actions without pairing.
- Pair the WebSocket remote and IP Control separately. Save the wake address during pairing and use Wake-on-LAN alongside IP Control.
- Control power, HDMI inputs, apps, picture and sound settings. Send remote keys and text through `samsungtvws`.
- Find installed apps using home tiles and 153 standard IDs, or scan all 2,376 catalog IDs with `--app-scan extensive`.
- Watch volume, mute and playback through UPnP events. Input, foreground app and power changes use polling.
- Access MobileBFF settings, MSF channels and Art Mode requests through typed clients.

### Known limitations

Hardware testing covers the Q80T. Features vary by model, firmware and TV state.
Frame-specific behavior still needs hardware verification. Art image and thumbnail byte transfers are incomplete.
The Python API may change during the beta.
