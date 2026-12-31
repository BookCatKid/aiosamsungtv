"""Read advertised features without issuing control commands or pairing."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from .dial import Dial
from .exceptions import IpControlError, IpControlErrorKind, SamsungTVError
from .rest import Rest
from .upnp import Upnp

_T = TypeVar("_T")


def support_flags(device: Mapping[str, Any]) -> dict[str, bool]:
    """Preserve vendor names and distinguish missing flags from explicit false."""
    extra = device.get("isSupport")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            extra = None
    flags = dict(extra) if isinstance(extra, Mapping) else {}
    flags.update(
        {
            key: value
            for key, value in device.items()
            if key != "isSupport" and key.lower().endswith("support")
        }
    )
    values = {"true": True, "false": False, "1": True, "0": False}
    return {
        key: values[text] for key, value in flags.items() if (text := str(value).strip().lower()) in values
    }


@dataclass(frozen=True, slots=True)
class Capabilities:
    """Reported features by protocol. None means that description was unavailable."""

    flags: dict[str, bool] | None
    upnp: dict[str, tuple[str, ...]] | None
    dial: dict[str, str] | None
    errors: dict[str, str]

    def supports(self, feature: str) -> bool | None:
        """Look up a Samsung flag by its exact name."""
        return None if self.flags is None else self.flags.get(feature)

    def has_action(self, service: str, action: str) -> bool | None:
        """Check advertisement, not availability in the current playback state."""
        return None if self.upnp is None else action in self.upnp.get(service, ())


async def discover(rest: Rest, upnp: Upnp, dial: Dial) -> Capabilities:
    errors: dict[str, str] = {}

    async def read(name: str, request: Callable[[], Awaitable[_T]]) -> _T | None:
        try:
            return await request()
        except SamsungTVError as exc:
            errors[name] = str(exc)
            return None

    info, actions, description = await asyncio.gather(
        read("rest", rest.device_info), read("upnp", upnp.actions), read("dial", dial.description)
    )
    return Capabilities(
        support_flags(info.raw) if info else None,
        actions,
        dict(description.capabilities) if description else None,
        errors,
    )


@dataclass(frozen=True, slots=True)
class ModelFlags:
    """Model facts read from MobileBFF system-info keys.

    A flag read with the wrong type also answers ``False`` or ``0``; treat
    these fields as device hints and keep the RPC result as final authority.
    """

    tv_year: int | None = None
    uhd_panel_supported: bool | None = None
    hdr_support: bool | None = None
    local_dimming_key: int | None = None
    micro_dimming_type: int | None = None
    peak_brightness: bool | None = None
    auto_hdr_remastering: bool | None = None
    quick_media_switching: bool | None = None
    motion_plus_supported: bool | None = None
    led_clear_motion_supported: bool | None = None
    judder_reduction_support: bool | None = None
    noise_reduction_support: bool | None = None
    color_space_supported: bool | None = None
    color_space_mode_supported: bool | None = None
    hdmi_black_level_auto_supported: bool | None = None


@dataclass(frozen=True, slots=True)
class SettingGate:
    """Static model hint plus state requirements for one picture setting."""

    available: bool | None
    reason: str | None = None
    requires_state: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ArtFeatureFlags:
    """Documented Art app feature flags read from MobileBFF system-info bools."""

    frame_tv: bool | None = None
    ambient_screen_support: bool | None = None
    ambient_tlog_support: bool | None = None


_MODEL_FLAG_KEYS = {
    "ud_panel_supported": "uhd_panel_supported",
    "hdr_support": "hdr_support",
    "product.peak_brightness": "peak_brightness",
    "hdr.auto_remastering_support": "auto_hdr_remastering",
    "hdmi.quick_media_switching_support": "quick_media_switching",
    "product.motion_plus_supported": "motion_plus_supported",
    "led_clear_motion_supported": "led_clear_motion_supported",
    "setting.menuitem.judder_reduction_support": "judder_reduction_support",
    "setting.menuitem.noise_reduction_support": "noise_reduction_support",
    "color_space_supported": "color_space_supported",
    "color_space_mode_supported": "color_space_mode_supported",
    "hdmi_black_level_auto_supported": "hdmi_black_level_auto_supported",
}
_FEATURE = "com.samsung/featureconf/"


async def discover_model_flags(mobilebff: Any, *, timeout: float | None = None) -> ModelFlags:
    """Read documented model flags from MobileBFF; missing keys stay ``None``."""

    values: dict[str, Any] = {}

    async def read_bool(name: str, key: str) -> None:
        try:
            values[name] = await mobilebff.system_info_bool(_FEATURE + key, timeout=timeout)
        except SamsungTVError:
            values[name] = None

    async def read_int(name: str, key: str) -> None:
        try:
            values[name] = await mobilebff.system_info_int(_FEATURE + key, timeout=timeout)
        except SamsungTVError:
            values[name] = None

    await read_int("tv_year", "product.tv_year")
    for remote, field in _MODEL_FLAG_KEYS.items():
        await read_bool(field, remote)
    await read_int("micro_dimming_type", "micro_dimming_type")
    try:
        values["local_dimming_key"] = await mobilebff.system_info_numbered_int("56", timeout=timeout)
    except SamsungTVError:
        values["local_dimming_key"] = None
    return ModelFlags(**values)


_ART_FEATURE_KEYS = {
    "frame_tv": "frame_tv",
    "ambient_screen_support": "ambient_screen_support",
    "ambient_tlog_support": "ambient.tlog_support",
}


async def discover_art_feature_flags(mobilebff: Any, *, timeout: float | None = None) -> ArtFeatureFlags:
    """Read the three documented Art featureconf flags; errors stay ``None``."""

    values: dict[str, bool | None] = {}
    for field, key in _ART_FEATURE_KEYS.items():
        try:
            values[field] = await mobilebff.system_info_bool(_FEATURE + key, timeout=timeout)
        except SamsungTVError:
            values[field] = None
    return ArtFeatureFlags(**values)


_STATE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "autoMotionPlusControl": ("quick_media_switching_off", "not_pc_or_game", "not_eye_saver"),
    "AMP.blurReductionControl": ("auto_motion_plus_custom", "not_hfr_or_game_or_eye_saver"),
    "AMP.judderReductionControl": ("auto_motion_plus_custom", "not_hfr_or_game_or_eye_saver"),
    "AMP.LEDClearMotionControl": ("auto_motion_plus_custom", "not_pc_or_game_or_eye_saver"),
    "digitalCleanViewControl": ("auto_motion_plus_custom", "not_game_or_eye_saver_or_media"),
    "filmModeControl": ("interlaced_signal", "not_pc_or_game"),
    "hdmiBlackLevelControl": ("hdmi_source", "supported_input_type"),
    "HDRToneMappingControl": ("hdr_content", "not_multiview_or_freesync"),
    "colorSpaceGamutControl": ("hdr_support", "color_space_condition"),
    "gammaModeControl": ("gamma_range", "hdr_type"),
    "peakBrightnessControl": ("not_eye_saver",),
    "localDimmingControl": (),
    "gameModeControl": ("source_supports_game_mode",),
    "autoPowerOffControl": ("model_state",),
}


def picture_setting_gate(method: str, model: ModelFlags) -> SettingGate:
    """Return a documented model/state gate hint for a picture control method."""

    if method == "localDimmingControl":
        if model.local_dimming_key is None:
            return SettingGate(None, None, ())
        if model.local_dimming_key == 1:
            return SettingGate(True, None, ())
        return SettingGate(False, "model has no local dimming", ())
    if method == "peakBrightnessControl" and model.peak_brightness is False:
        return SettingGate(False, "model flag reports no peak brightness", ("not_eye_saver",))
    if method == "autoHDRRemasteringControl" and model.auto_hdr_remastering is False:
        return SettingGate(False, "model flag reports no auto HDR remastering", ())
    if method == "HDRToneMappingControl" and model.uhd_panel_supported is False:
        return SettingGate(False, "FHD panel has no HDR tone mapping", ("hdr_content",))
    if method == "colorSpaceGamutControl" and model.hdr_support is False:
        return SettingGate(False, "model reports no HDR support", ("hdr_support",))
    if method == "autoMotionPlusControl" and model.motion_plus_supported is False:
        return SettingGate(False, "model reports no motion plus", ())
    requires = _STATE_REQUIREMENTS.get(method, ())
    # A predicate tells us what to check, not whether it held at runtime.
    return SettingGate(None, None, requires)


class RefusalCache:
    """Short-lived IP Control refusal cache keyed by model, firmware and state.

    Only exact model + firmware + state + method + params entries are reused.
    A state, model or firmware change drops every cached refusal.
    """

    def __init__(self, *, ttl: float = 5.0) -> None:
        self.ttl = ttl
        self._entries: dict[tuple[str, str, str, str, str], tuple[float, IpControlError]] = {}
        self.model: str | None = None
        self.firmware: str | None = None
        self.state: str | None = None

    def set_context(
        self,
        *,
        model: str | None = None,
        firmware: str | None = None,
        state: str | None = None,
    ) -> None:
        changed = False
        if model is not None and model != self.model:
            self.model = model
            changed = True
        if firmware is not None and firmware != self.firmware:
            self.firmware = firmware
            changed = True
        if state is not None and state != self.state:
            self.state = state
            changed = True
        if changed:
            self._entries.clear()

    @staticmethod
    def _value_key(params: Mapping[str, Any] | None) -> str:
        return json.dumps(dict(params or {}), sort_keys=True, default=str, separators=(",", ":"))

    def _key(self, method: str, params: Mapping[str, Any] | None) -> tuple[str, str, str, str, str]:
        return (
            self.model or "",
            self.firmware or "",
            self.state or "",
            method,
            self._value_key(params),
        )

    def lookup(self, method: str, params: Mapping[str, Any] | None = None) -> IpControlError | None:
        key = self._key(method, params)
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires, error = entry
        if time.monotonic() >= expires:
            del self._entries[key]
            return None
        # Never re-raise the same exception with its previous traceback.
        return IpControlError(error.method, error.code, error.message, data=error.data)

    def record(
        self,
        method: str,
        params: Mapping[str, Any] | None,
        error: IpControlError,
    ) -> None:
        if error.kind in (IpControlErrorKind.MODE_LOCKED, IpControlErrorKind.UNSUPPORTED):
            now = time.monotonic()
            self._entries = {k: v for k, v in self._entries.items() if v[0] > now}
            refusal = IpControlError(error.method, error.code, error.message, data=error.data)
            self._entries[self._key(method, params)] = (now + self.ttl, refusal)

    def clear(self, method: str | None = None, params: Mapping[str, Any] | None = None) -> None:
        if method is None:
            self._entries.clear()
            return
        if params is None:
            for key in list(self._entries):
                if key[3] == method:
                    del self._entries[key]
            return
        self._entries.pop(self._key(method, params), None)
