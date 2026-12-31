"""Data models returned by the protocol adapters and the TV facade."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from .exceptions import ProtocolError


class PowerState(StrEnum):
    """Power state as reported by ``GET /api/v2/`` or inferred from reachability."""

    ON = "on"
    STANDBY = "standby"
    OFF = "off"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: object) -> PowerState:
        """Parse the TV's ``PowerState`` string, defaulting to ``UNKNOWN``."""

        if isinstance(value, PowerState):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return cls.UNKNOWN


class TransportState(StrEnum):
    """DLNA AVTransport transport state."""

    STOPPED = "STOPPED"
    PLAYING = "PLAYING"
    TRANSITIONING = "TRANSITIONING"
    PAUSED_PLAYBACK = "PAUSED_PLAYBACK"
    PAUSED_RECORDING = "PAUSED_RECORDING"
    RECORDING = "RECORDING"
    NO_MEDIA_PRESENT = "NO_MEDIA_PRESENT"
    VENDOR_DEFINED = "VENDOR_DEFINED"

    @classmethod
    def parse(cls, value: object) -> TransportState | None:
        if value is None:
            return None
        if isinstance(value, TransportState):
            return value
        text = str(value).strip().upper()
        if not text:
            return None
        try:
            return cls(text)
        except ValueError:
            return cls.VENDOR_DEFINED


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Source:
    """One row from MobileBFF ``get.extsources``."""

    id: str
    title: str
    current: bool = False
    power_state: str | None = None
    icon: str | None = None

    @property
    def input(self) -> str | None:
        """Input name accepted by IP Control (for example ``"HDMI1"``).

        Derived from the part after ``@`` in the source id.
        """

        if "@" not in self.id:
            return None
        return self.id.rsplit("@", 1)[1] or None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Source:
        return cls(
            id=str(raw.get("sourceId") or ""),
            title=str(raw.get("title") or ""),
            current=_as_bool(raw.get("currentSource")),
            power_state=raw.get("powerState"),
            icon=raw.get("icon"),
        )


@dataclass(frozen=True, slots=True)
class AppInfo:
    """Status of one SmartHub-addressable app from ``ms.application.get``."""

    id: str
    name: str = ""
    version: str | None = None
    running: bool = False
    visible: bool = False

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any], *, app_id: str | None = None) -> AppInfo:
        return cls(
            id=str(raw.get("id") or app_id or ""),
            name=str(raw.get("name") or ""),
            version=raw.get("version"),
            running=_as_bool(raw.get("running")),
            visible=_as_bool(raw.get("visible")),
        )


@dataclass(frozen=True, slots=True)
class Tile:
    """One home-screen, recent or recommended app tile from MobileBFF."""

    id: str
    title: str = ""
    app_id: str | None = None
    icon_type: str | None = None
    icon_path: str | None = None

    @property
    def is_app(self) -> bool:
        return self.app_id is not None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> Tile:
        tile_id = str(raw.get("appId") or raw.get("id") or "")
        app_id: str | None = None
        if "@" in tile_id:
            suffix = tile_id.rsplit("@", 1)[1]
            if suffix.isdigit():
                app_id = suffix
        elif tile_id.isdigit():
            app_id = tile_id
        return cls(
            id=tile_id,
            title=str(raw.get("title") or ""),
            app_id=app_id,
            icon_type=raw.get("iconType") or None,
            icon_path=raw.get("iconPath") or None,
        )


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _tile_rows(raw: object, label: str) -> list[Mapping[str, Any]]:
    if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
        raise ProtocolError(f"Expected {label} to be a list of objects")
    return raw


@dataclass(frozen=True, slots=True)
class PreviewTile:
    """A preview item addressable by MobileBFF launch.preview."""

    id: str | None = None
    title: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> PreviewTile:
        return cls(_optional_text(raw.get("previewId")) or None, _optional_text(raw.get("title")), dict(raw))


@dataclass(frozen=True, slots=True)
class FunctionTile:
    """A function item addressable by MobileBFF launch.function."""

    id: str | None = None
    title: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> FunctionTile:
        return cls(_optional_text(raw.get("functionId")) or None, _optional_text(raw.get("title")), dict(raw))


@dataclass(frozen=True, slots=True)
class PreviewSection:
    """One app preview section, including the full app tile ID if provided."""

    id: str | None = None
    title: str | None = None
    app_id: str | None = None
    tiles: tuple[PreviewTile, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> PreviewSection:
        return cls(
            _optional_text(raw.get("sectionId")),
            _optional_text(raw.get("sectionTitle")),
            _optional_text(raw.get("appId")),
            tuple(
                PreviewTile.from_raw(item) for item in _tile_rows(raw.get("previewTiles", []), "previewTiles")
            ),
            dict(raw),
        )


@dataclass(frozen=True, slots=True)
class FunctionSection:
    """One app function section, including the full app tile ID if provided."""

    id: str | None = None
    title: str | None = None
    app_id: str | None = None
    tiles: tuple[FunctionTile, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> FunctionSection:
        return cls(
            _optional_text(raw.get("sectionId")),
            _optional_text(raw.get("sectionTitle")),
            _optional_text(raw.get("appId")),
            tuple(
                FunctionTile.from_raw(item)
                for item in _tile_rows(raw.get("functionTiles", []), "functionTiles")
            ),
            dict(raw),
        )


@dataclass(frozen=True, slots=True)
class Icon:
    """Icon resource returned by MobileBFF ``get.icon`` (base64 image)."""

    request_id: str
    base64: str


@dataclass(frozen=True, slots=True)
class ImeState:
    """Remote IME state reported by ``ms.remote.ime*`` events."""

    active: bool = False
    input_type: str | None = None
    text: str = ""
    entry_limit: int | None = None
    done_enabled: bool | None = None

    @property
    def password(self) -> bool:
        return self.input_type == "password"


@dataclass(frozen=True, slots=True)
class PlaybackState:
    """DLNA MediaRenderer playback state and metadata.

    This covers DMR/DLNA playback only. App playback (Netflix, Prime, ...) is
    not exposed by the TV's UPnP MediaRenderer.
    """

    transport_state: TransportState | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    uri: str | None = None
    duration: int | None = None
    position: int | None = None

    @property
    def is_active(self) -> bool:
        return self.transport_state in {
            TransportState.PLAYING,
            TransportState.PAUSED_PLAYBACK,
            TransportState.TRANSITIONING,
        }


@dataclass(frozen=True, slots=True)
class TVState:
    """Best-known state of the TV.

    ``power``, ``source`` and ``app`` come from polling (``/api/v2/`` and
    MobileBFF). ``volume``, ``muted`` and ``playback`` come from the UPnP
    MediaRenderer GENA subscriptions, so they update immediately when the TV
    emits an event.
    """

    power: PowerState | None = None
    source: Source | None = None
    app: AppInfo | None = None
    volume: int | None = None
    muted: bool | None = None
    playback: PlaybackState | None = None


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    """Fields from ``GET /api/v2/``."""

    name: str = ""
    model: str = ""
    model_name: str = ""
    os: str = ""
    firmware_version: str | None = None
    power_state: PowerState = PowerState.UNKNOWN
    wifi_mac: str | None = None
    network_type: str | None = None
    token_auth_support: bool = False
    frame_tv_support: bool = False
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> DeviceInfo:
        device = data.get("device")
        if not isinstance(device, Mapping):
            device = data
        raw = dict(device)
        if "isSupport" in data:
            raw.setdefault("isSupport", data["isSupport"])
        return cls(
            name=str(device.get("name") or ""),
            model=str(device.get("model") or ""),
            model_name=str(device.get("modelName") or ""),
            os=str(device.get("OS") or ""),
            firmware_version=device.get("firmwareVersion"),
            power_state=PowerState.parse(device.get("PowerState")),
            wifi_mac=device.get("wifiMac") or None,
            network_type=device.get("networkType"),
            token_auth_support=_as_bool(device.get("TokenAuthSupport")),
            frame_tv_support=_as_bool(device.get("FrameTVSupport")),
            raw=raw,
        )


@dataclass(frozen=True, slots=True)
class DialApp:
    """DIAL app state from ``GET /ws/app/<name>``."""

    name: str
    state: str
    version: str | None = None
    allow_stop: bool = False

    @property
    def running(self) -> bool:
        return self.state == "running"


@dataclass(frozen=True, slots=True)
class DialArgument:
    """One argument of a DIAL SCPD action."""

    name: str
    direction: str | None = None
    related_state_variable: str | None = None


@dataclass(frozen=True, slots=True)
class DialAction:
    """One action advertised by the DIAL SCPD on port 7678."""

    name: str
    arguments: tuple[DialArgument, ...] = ()


@dataclass(frozen=True, slots=True)
class DialDescription:
    """DIAL device description (identifiers omitted from repr)."""

    friendly_name: str = ""
    manufacturer: str = ""
    model_name: str = ""
    model_description: str = ""
    device_type: str = ""
    application_url: str | None = None
    service_type: str | None = None
    control_url: str | None = None
    event_sub_url: str | None = None
    scpd_url: str | None = None
    capabilities: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class SettingElement:
    """One quick-setting element from a MobileBFF settings layer."""

    id: str = ""
    title: str = ""
    subtitle: str = ""
    dim: bool = False
    selected: bool = False
    action_type: str | None = None
    kind: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def label(self) -> str:
        return self.subtitle or self.title

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> SettingElement:
        return cls(
            id=str(raw.get("id") or ""),
            title=str(raw.get("title") or ""),
            subtitle=str(raw.get("subTitle") or raw.get("subtitle") or ""),
            dim=_as_bool(raw.get("dim")),
            selected=_as_bool(raw.get("is_selected")),
            action_type=str(raw["actionType"]) if raw.get("actionType") is not None else None,
            kind=str(raw["type"]) if raw.get("type") is not None else None,
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class SettingLayer:
    """One local quick-settings layer, including nested 2026 list children."""

    id: str
    elements: tuple[SettingElement, ...] = ()
    current_element_index: int | None = None
    child: tuple[SettingLayer, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def current_element(self) -> SettingElement | None:
        if self.current_element_index is not None and 0 <= self.current_element_index < len(self.elements):
            return self.elements[self.current_element_index]
        return next((element for element in self.elements if element.selected), None)

    @property
    def elements_recursive(self) -> tuple[SettingElement, ...]:
        """Depth-first elements including nested child layers."""

        result: list[SettingElement] = list(self.elements)
        for layer in self.child:
            result.extend(layer.elements_recursive)
        return tuple(result)

    @property
    def disabled(self) -> bool:
        return bool(self.elements) and all(element.dim for element in self.elements)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> SettingLayer:
        elements = tuple(
            SettingElement.from_raw(item) for item in (raw.get("elements") or []) if isinstance(item, Mapping)
        )
        index: int | None = None
        if raw.get("current_element_index") is not None:
            try:
                index = int(raw["current_element_index"])
            except (TypeError, ValueError):
                index = None
        child = tuple(cls.from_raw(item) for item in (raw.get("child") or []) if isinstance(item, Mapping))
        return cls(
            id=str(raw.get("id") or ""),
            elements=elements,
            current_element_index=index,
            child=child,
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class SettingsSnapshot:
    """Quick-setting layers read from or pushed by MobileBFF."""

    layers: tuple[SettingLayer, ...] = ()

    def get(self, layer_id: str) -> SettingLayer | None:
        for layer in self.layers:
            found = self._find(layer, layer_id)
            if found is not None:
                return found
        return None

    @staticmethod
    def _find(layer: SettingLayer, layer_id: str) -> SettingLayer | None:
        if layer.id == layer_id:
            return layer
        for child in layer.child:
            found = SettingsSnapshot._find(child, layer_id)
            if found is not None:
                return found
        return None

    def merge(self, layers: tuple[SettingLayer, ...] | list[SettingLayer]) -> SettingsSnapshot:
        """Apply replacements at their existing depth and append new roots."""
        updates = {layer.id: layer for layer in layers}

        def visit(layer: SettingLayer) -> SettingLayer:
            layer = updates.pop(layer.id, layer)
            children = tuple(visit(item) for item in layer.child)
            if all(a is b for a, b in zip(layer.child, children, strict=True)):
                return layer
            raw = {**layer.raw, "child": [child.raw for child in children]}
            return replace(layer, child=children, raw=raw)

        roots = tuple(visit(layer) for layer in self.layers)
        return SettingsSnapshot((*roots, *updates.values()))

    @classmethod
    def from_raw(cls, raw: Any) -> SettingsSnapshot:
        if isinstance(raw, str):
            import json

            try:
                raw = json.loads(raw)
            except ValueError as exc:
                raise ProtocolError("Invalid settings JSON") from exc
        if isinstance(raw, Mapping):
            raw = raw.get("layers", raw.get("response"))
        if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
            raise ProtocolError("Expected a list of settings layers")
        return cls(tuple(SettingLayer.from_raw(item) for item in raw))


@dataclass(frozen=True, slots=True)
class PowerConsumption:
    """Model power/display inputs from vconf ``memory/ave/powerconsumption``.

    ``LUXL`` is a model constant, not the ambient-light sensor reading.
    """

    apl: float | None = None
    temperature_c: float | None = None
    luxl: float | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: object) -> PowerConsumption | None:
        import json

        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                return None
        if not isinstance(raw, Mapping):
            return None

        def number(*keys: str) -> float | None:
            for key in keys:
                value = raw.get(key)
                if value is not None:
                    try:
                        return float(value)
                    except (TypeError, ValueError):
                        return None
            return None

        return cls(
            apl=number("APL", "apl"),
            temperature_c=number("TEMP", "temp"),
            luxl=number("LUXL", "luxl"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class DeviceInformation:
    """Typed ``getDeviceInformation`` result where supported."""

    model_id: str = ""
    firmware_version: str | None = None
    serial_number: str | None = field(default=None, repr=False)
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> DeviceInformation:
        return cls(
            model_id=str(raw.get("modelID") or ""),
            firmware_version=raw.get("FWVersion") if raw.get("FWVersion") is not None else None,
            serial_number=raw.get("serialNumber") if raw.get("serialNumber") is not None else None,
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class TvStateInfo:
    """Typed fields from ``getTVStates``."""

    input_source: str | None = None
    mute: str | None = None
    muted: bool | None = None
    picture_mode: str | None = None
    picture_size: str | None = None
    sound_mode: str | None = None
    speaker_select: str | None = None
    volume: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> TvStateInfo:
        mute_value = raw.get("mute")
        volume: int | None = None
        if raw.get("volume") is not None:
            try:
                volume = int(raw["volume"])
            except (TypeError, ValueError):
                volume = None
        muted = None
        if mute_value in ("muteOn", "muteOff"):
            muted = mute_value == "muteOn"
        return cls(
            input_source=raw.get("inputSource") if raw.get("inputSource") is not None else None,
            mute=mute_value if mute_value is not None else None,
            muted=muted,
            picture_mode=raw.get("pictureMode"),
            picture_size=raw.get("pictureSize"),
            sound_mode=raw.get("soundMode"),
            speaker_select=raw.get("speakerSelect"),
            volume=volume,
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class VideoStateInfo:
    """Typed fields from ``getVideoStates``."""

    brightness: int | None = None
    color: int | None = None
    contrast: int | None = None
    sharpness: int | None = None
    tint: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> VideoStateInfo:
        def number(key: str) -> int | None:
            try:
                return int(raw[key]) if raw.get(key) is not None else None
            except (TypeError, ValueError):
                return None

        return cls(
            brightness=number("brightness"),
            color=number("color"),
            contrast=number("contrast"),
            sharpness=number("sharpness"),
            tint=number("tint"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ChannelInfo:
    """Tuner coordinates returned by newer ``directChannelControl`` getters."""

    atv_dtv: str | None = None
    air_cable: str | None = None
    channel_num: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ChannelInfo:
        def text(*keys: str) -> str | None:
            for key in keys:
                if raw.get(key) is not None:
                    return str(raw[key])
            return None

        return cls(
            atv_dtv=text("atvDtv", "channelType"),
            air_cable=text("airCable", "RFtype", "RFType"),
            channel_num=text("channelNum", "channelNumber"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ExternalSpeaker:
    """One external speaker entry from ``externalSpeakerControl``."""

    device_name: str = ""
    device_id: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ExternalSpeaker:
        return cls(
            device_name=str(raw.get("deviceName") or raw.get("name") or ""),
            device_id=str(raw.get("deviceId") or raw.get("id") or ""),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class MultiviewTile:
    """One saved Multi View tile/mode entry from MobileBFF."""

    id: str = ""
    title: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> MultiviewTile:
        return cls(
            id=str(raw.get("id") or raw.get("tileId") or raw.get("requestId") or ""),
            title=str(raw.get("title") or raw.get("name") or ""),
            raw=dict(raw),
        )
