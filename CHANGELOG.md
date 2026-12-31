# Changelog

## [0.1.0b1](https://github.com/BookCatKid/aiosamsungtv/releases/tag/v0.1.0b1) · 2026-12-30

First public beta of the async Python library and CLI for local Samsung Tizen TV control.

### Features

- Inspect device flags, DIAL capabilities and UPnP actions before pairing.
- Pair the WebSocket remote and IP Control separately. Both try to save the
  TV’s MAC address for Wake-on-LAN.
- Control power, HDMI inputs, apps, picture and sound settings. Send remote
  keys and text through `samsungtvws`.
- Find apps using home screen tiles and 153 common app IDs. Use
  `--app-scan extensive` to check all 2,376 IDs in the catalog.
- Receive UPnP events for volume, mute and DLNA playback. Track power,
  input and foreground app changes through local polling.
- Access MobileBFF settings, MSF channels and Art Mode through typed clients.

### Known limitations

- Hardware testing covers the 2020 Q80T. Features vary by model, firmware and TV state.
- The Frame still needs hardware testing. Image and thumbnail transfers are incomplete.
- The Python API may change during the beta.
