# TODO

## Live state and recovery

- [ ] Find a local event for HDMI input changes and verify switching between two inputs.
- [ ] Find a local event for foreground app changes and verify launch, app switching and exit.
- [ ] Verify whether IP Control publishes GENA events on port 9110.
- [ ] Identify which MobileBFF status, settings and Vconf notifications require a subscription.
- [ ] Determine which OCF or SmartThings events work locally without cloud sign-in.
- [ ] Compare running and visible app states during transitions and invalidate stale results.
- [ ] Benchmark running-first app scans, batched requests and HTTP session reuse.
- [ ] Verify that watchers recover after standby, a network interruption or a service restart.
- [ ] Restore UPnP subscriptions after reconnect and handle callback port conflicts. Failed-renewal recovery and serialized teardown implemented and covered in simulations; live verification pending.
- [ ] Standardize errors and timeouts and test cancellation during pairing, connection setup and pending requests.

## Discovery, pairing and power

- [x] Add SSDP discovery to the Python API and CLI with model and service identification. Loopback protocol coverage; verify real responses across models.
- [ ] Compare MediaRenderer, DIAL, IP Control and screen mirroring descriptions across models.
- [ ] Compare service descriptions across reboots and choose a stable TV identifier.
- [ ] Test automatic port selection and pairing on a TV that uses IP Control port 1515.
- [ ] Verify pairing lifetime, revocation and renewal across channels and simultaneous clients.
- [x] Document separate token stores for multiple TVs and client names.
- [ ] Compare IP wake, Wake-on-LAN and remote power after extended standby on another Tizen generation.
- [ ] Test reboot and power aliases on supported models.
- [ ] Test partial protocol availability on older and newer TVs and compare advertised flags with actual behavior.
- [ ] Compare automatic port selection, browser launch, speaker selection and Art Mode readback with TheFab21.
- [ ] Record hardware results separately from simulations for each IP Control command group.

## IP Control

- [ ] Verify the 16 unconfirmed catalog entries against model-specific command maps.
- [ ] List external speakers, select by name and ID, and handle unavailable outputs.
- [ ] Verify USB selection with real device names and IDs.
- [ ] Test state-changing commands with internal and optical audio, apps, tuner and HDMI, then restore TV settings.
- [ ] Verify channel number, analog or digital mode, and antenna or cable readback and tuning, including TV Plus.
- [ ] Validate Multi View modes and transitions between apps and external inputs.
- [ ] Confirm accepted values for noise reduction, film mode, gamma, RGB, calibration and color space.
- [ ] Check picture setting availability across SDR, HDR, game mode, PC inputs and Quick Media Switching.
- [ ] Validate Wall, MicroLED, soundbar and hospitality controls on compatible hardware.
- [ ] Expose common picture and sound controls through `SamsungTV` without duplicating adapter logic.

## Apps, inputs and remote control

- [ ] Try `ed.installedApp.get` without blocking startup and bound the fallback scan time.
- [ ] Check for alternative complete app listings on TVs without Eden IPC.
- [ ] Refresh catalog IDs and verify app names across regions.
- [ ] Map `AppControlHelper` aliases and first-screen launch names to app IDs.
- [ ] Test browser URLs over Remote and IP Control, plus native launches, deep links and metadata tags.
- [ ] Verify app install, update and removal support through MSF and REST.
- [ ] Verify web app IDs, launcher tiles and web app start, stop and status behavior.
- [ ] Check playback metadata separately for Netflix, Prime Video, Apple TV and other apps.
- [ ] Evaluate screen sharing and mirroring for local pairing, input and state updates.
- [ ] Check AllShare and ContentServiceManager for content, RemoteUI and Eden updates.
- [ ] Check local multiroom audio and TV provider controls.
- [ ] Distinguish stock TV services from custom additions such as `ghservice` in the research notes.
- [ ] Compare DIAL and MSF launch latency and reliability from standby and with another app active.
- [ ] Identify DIAL app names beyond Netflix and check SSDP for app lists and metadata.
- [ ] Verify DIAL running-app and stop behavior when the TV advertises `allowStop`.
- [ ] Test DIAL `SendKeyCode` with a known remote key.
- [ ] Catalog supported key codes and aliases and verify press, hold, repeat and release timing.
- [ ] Verify text and password input in a focused TV field, including IME events.
- [ ] Test pointer, touch, voice and gamepad commands on supported models.
- [ ] Verify MSF channel lifecycle, dynamic channels, directed messages, broadcasts and D2D replies.

## MSF and Eden

- [ ] Check the MSF firmware tables for missing HTTP and WebSocket methods and document their request formats.
- [ ] Identify the native callers of the local RemoteControl bridge and the remote-server services they use.
- [ ] Compare REST text entry with the WebSocket IME flow.
- [ ] Check whether discovery start, stop and device updates belong in normal client operation.
- [ ] Decide whether MSF diagnostic logs should remain research-only.
- [ ] Trace `ed.apps.launch`, `ed.installedApp.get` and `ed.edenTV.update` through the firmware.
- [ ] Compare Eden IPC and `rcr-device` availability across models.
- [ ] Verify whether CoBA first-screen updates trigger EdenMobile notifications.

## MobileBFF

- [ ] Test app, source, preview and function launches with real tile IDs.
- [ ] Check when cached source and recent-app tiles become stale.
- [x] Add typed preview and function sections and expose recent tiles, recommendations, icons and system info. Hardware validation of tile launch remains open.
- [ ] Verify settings updates, Vconf subscriptions and sequence IDs on a newer TV.
- [ ] Validate bulk system-info requests and distinguish unknown source and CEC keys from false or zero values.
- [ ] Verify rotation, AI Tech, gamepad, Multi View and app-installation responses on hardware.
- [ ] Verify single and bulk Ambient previews and launch parameters.
- [ ] Measure how `set.lux.value` affects ambient lighting.
- [ ] Confirm the `request.files` payload format and test a small transfer.

## The Frame

- [ ] Test Art channel connection, mode readback, redundant writes and standby transitions on a Frame.
- [ ] Verify disclaimer errors, setting ranges, slideshow intervals and artwork events across firmware versions.
- [ ] Implement D2D thumbnail and filter preview downloads from confirmed transfer formats.
- [ ] Implement image previews, single and batch uploads, cancellation and transfer cleanup.
- [ ] Verify artwork selection, favorites, mattes, rotation and deletion with disposable test images.

## Media playback

- [ ] Reconcile GENA duration with `GetMediaInfo` and clear stale metadata after playback stops.
- [ ] Verify seeking and queue navigation with compatible media and handle single-item errors.
- [ ] Parse renderer MIME types, DLNA profiles, album art, resource duration and caption metadata.
- [ ] Decide how to expose playback position in `TVState` and events after measuring polling cost.
- [ ] Test Samsung renderer actions for prefetch, player hints, captions, aspect ratio, slideshows, zoom and 360° video.

## CLI and maintenance

- [ ] Test CLI errors for unreachable hosts, expired tokens, missing pairing and standby in text and JSON output.
- [ ] Add shell completion and a remote key list.
- [ ] Evaluate subcommand-level JSON output and a local-only CLI version check.
- [ ] Add opt-in hardware tests and sanitized protocol fixtures for model-specific behavior.
- [ ] Check token redaction, TLS settings and UPnP callback binding.
- [x] Document pairing, monitoring and source selection in Python.
- [ ] Add a runnable Art Mode example for The Frame.
- [ ] Evaluate local support for screen sharing, AllShare, network audio and TV provider services.
- [ ] Assess legacy port 55000 and encrypted Orsay support separately from Tizen.
- [ ] Consider a synchronous wrapper once the async API stabilizes.
