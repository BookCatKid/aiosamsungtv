"""Art app models."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .exceptions import ProtocolError


def _integer(raw: Mapping[str, Any], key: str) -> int | None:
    try:
        return int(raw[key]) if raw.get(key) is not None else None
    except (TypeError, ValueError):
        return None


class ArtCategory(StrEnum):
    """Documented Art category ids from firmware 3.50.106."""

    DEFAULT = "DEFAULT_CATEGORY"
    PURCHASED = "MY-C0001"
    MY_PHOTOS = "MY-C0002"
    FAVORITES = "MY-C0004"
    RECENT = "MY-C0008"
    HISTORY = "MY-C0009"


SLIDESHOW_SEEDED_CATEGORIES = frozenset(
    {ArtCategory.DEFAULT, ArtCategory.MY_PHOTOS, ArtCategory.FAVORITES, ArtCategory.HISTORY}
)


class MatteType(StrEnum):
    NONE = "none"
    MODERN_THIN = "modernthin"
    MODERN = "modern"
    MODERN_WIDE = "modernwide"
    FLEXIBLE = "flexible"
    PANORAMIC = "panoramic"
    TRIPTYCH = "triptych"
    MIX = "mix"
    SQUARES = "squares"
    SHADOWBOX = "shadowbox"


MATTE_TYPE_LABELS: dict[MatteType, str] = {
    MatteType.NONE: "No Mat",
    MatteType.MODERN_THIN: "Modern Mat - Thin",
    MatteType.MODERN: "Modern Mat",
    MatteType.MODERN_WIDE: "Modern Mat - Wide",
    MatteType.FLEXIBLE: "Modern Mat - Auto",
    MatteType.PANORAMIC: "Panoramic Mat",
    MatteType.TRIPTYCH: "Triptych Mat",
    MatteType.MIX: "Mixed Mat",
    MatteType.SQUARES: "Squares Mat",
    MatteType.SHADOWBOX: "Shadowbox Mat",
}


class MatteColor(StrEnum):
    ANTIQUE = "antique"
    BLACK = "black"
    BURGANDY = "burgandy"
    NAVY = "navy"
    NEUTRAL = "neutral"
    POLAR = "polar"
    SAGE = "sage"
    SAND = "sand"
    SEAFOAM = "seafoam"
    WARM = "warm"
    APRICOT = "apricot"
    BYZANTINE = "byzantine"
    LAVENDER = "lavender"
    REDORANGE = "redorange"
    SKYBLUE = "skyblue"
    TURQUOISE = "turquoise"


MATTE_COLOR_LABELS: dict[MatteColor, str] = {
    MatteColor.ANTIQUE: "Antique",
    MatteColor.BLACK: "Black",
    MatteColor.BURGANDY: "Burgundy",
    MatteColor.NAVY: "Navy",
    MatteColor.NEUTRAL: "Neutral",
    MatteColor.POLAR: "Polar",
    MatteColor.SAGE: "Sage",
    MatteColor.SAND: "Sand",
    MatteColor.SEAFOAM: "Slate",
    MatteColor.WARM: "Warm",
    MatteColor.APRICOT: "Apricot",
    MatteColor.BYZANTINE: "Byzantine",
    MatteColor.LAVENDER: "Lavender",
    MatteColor.REDORANGE: "Orange",
    MatteColor.SKYBLUE: "Sky Blue",
    MatteColor.TURQUOISE: "Turquoise",
}

DEFAULT_LANDSCAPE_MATTE = "shadowbox_polar"
DEFAULT_PORTRAIT_MATTE = "flexible_polar"


def format_matte_id(matte_type: MatteType | str, color: MatteColor | str) -> str:
    """Combine documented matte type and color ids or return ``none``."""

    type_id = str(matte_type)
    if type_id == MatteType.NONE:
        return type_id
    return f"{type_id}_{color}"


def matte_label(matte_id: str) -> str:
    """Return the documented English matte label, or the raw id if unknown."""

    if not matte_id or matte_id == MatteType.NONE:
        return "No Mat"
    try:
        type_id, color_id = matte_id.rsplit("_", 1)
        return f"{MATTE_TYPE_LABELS[MatteType(type_id)]} - {MATTE_COLOR_LABELS[MatteColor(color_id)]}"
    except (ValueError, KeyError):
        return matte_id


DOCUMENTED_SLIDESHOW_SECONDS = frozenset({900, 3600, 43200, 86400, 604800, 180})


def slideshow_interval_seconds(value: str | int) -> int | None:
    """Convert a documented minute value to seconds, or ``None`` if not numeric."""

    try:
        minutes = int(str(value).strip())
    except ValueError:
        return None
    return minutes * 60 if minutes >= 0 else None


def is_documented_slideshow_interval(value: str | int, *, flash_size_gb: float | None = None) -> bool:
    """Check the 3.50.106 interval list; 180 s applies only when flash > 8 GB."""

    if str(value).strip() == "off":
        return True
    seconds = slideshow_interval_seconds(value)
    if seconds is None:
        return False
    allowed = set(DOCUMENTED_SLIDESHOW_SECONDS)
    if flash_size_gb is None or flash_size_gb <= 8:
        allowed.discard(180)
    return seconds in allowed


@dataclass(frozen=True, slots=True)
class ArtSetting:
    item: str
    value: str | None = None
    minimum: str | None = None
    maximum: str | None = None
    valid_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ArtDeviceInfo:
    current_rotation_status: int | None = None
    support_brightness_sensor: bool | None = None
    support_motion_sensor: bool | None = None
    resolution_type: str | None = None
    support_color_tone: bool | None = None
    tv_flash_size: Any = None
    support_myshelf: bool | None = None
    server_sync_state: Any = None
    support_subscription_hub: bool | None = None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtDeviceInfo:
        def flag(key: str) -> bool | None:
            value = raw.get(key)
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"true", "yes", "y", "1"}:
                    return True
                if lowered in {"false", "no", "n", "0"}:
                    return False
            return None

        return cls(
            current_rotation_status=_integer(raw, "current_rotation_status"),
            support_brightness_sensor=flag("support_brightness_sensor"),
            support_motion_sensor=flag("support_motion_sensor"),
            resolution_type=str(raw["resolution_type"]) if raw.get("resolution_type") is not None else None,
            support_color_tone=flag("support_color_tone"),
            tv_flash_size=raw.get("tv_flash_size"),
            support_myshelf=flag("support_myshelf"),
            server_sync_state=raw.get("server_sync_state"),
            support_subscription_hub=flag("support_subscription_hub"),
        )


@dataclass(frozen=True, slots=True)
class ArtContent:
    content_id: str
    category_id: str = ""
    slideshow: Any = None
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    width: int | None = None
    height: int | None = None
    image_date: str | None = None
    content_type: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtContent:
        return cls(
            content_id=str(raw.get("content_id") or ""),
            category_id=str(raw.get("category_id") or ""),
            slideshow=raw.get("slideshow"),
            matte_id=raw.get("matte_id"),
            portrait_matte_id=raw.get("portrait_matte_id"),
            width=_integer(raw, "width"),
            height=_integer(raw, "height"),
            image_date=raw.get("image_date"),
            content_type=raw.get("content_type"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ArtCurrentArtwork:
    content_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    category_id: str = ""
    content_type: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtCurrentArtwork:
        return cls(
            content_id=str(raw.get("content_id") or ""),
            matte_id=raw.get("matte_id"),
            portrait_matte_id=raw.get("portrait_matte_id"),
            category_id=str(raw.get("category_id") or ""),
            content_type=raw.get("content_type"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ArtMatteColor:
    color: str = ""
    red: int | None = None
    green: int | None = None
    blue: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtMatteColor:
        return cls(
            color=str(raw.get("color") or ""),
            red=_integer(raw, "R"),
            green=_integer(raw, "G"),
            blue=_integer(raw, "B"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ArtMatteList:
    matte_types: tuple[Mapping[str, Any], ...] = ()
    matte_colors: tuple[ArtMatteColor, ...] = ()


@dataclass(frozen=True, slots=True)
class ArtPhotoFilter:
    filter_id: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtContentMatte:
    content_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtSlideshowStatus:
    value: str
    category_id: str = ""
    sub_category_id: str = ""
    current_content_id: str = ""
    slideshow_type: str = ""
    content_list: tuple[ArtContent, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtSlideshowStatus:
        value = raw.get("value")
        if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
            raise ProtocolError("Missing Art slideshow interval")
        raw_list = _json_value(raw.get("content_list"))
        content = (
            tuple(ArtContent.from_raw(item) for item in raw_list if isinstance(item, Mapping))
            if isinstance(raw_list, list)
            else ()
        )
        return cls(
            value=str(value),
            category_id=str(raw.get("category_id") or ""),
            sub_category_id=str(raw.get("sub_category_id") or ""),
            current_content_id=str(raw.get("current_content_id") or ""),
            slideshow_type=str(raw.get("type") or ""),
            content_list=content,
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ArtCurrentApp:
    stat: str = ""
    current_app_id: str = ""
    ambient_mode: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtTvInformation:
    stat: str = ""
    lang: str = ""
    country_code: str = ""
    model_id: str = ""
    firm_code: str = ""
    resolution: str = ""
    smart_tv_client: str = ""
    duid: str = field(default="", repr=False)
    color_sensor: Any = None
    lifestyle_type: str = ""
    serif: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtCossResponse:
    event: str = ""
    status: str | None = None
    conn_info: Any = None
    content_id: str | None = None
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    width: int | None = None
    height: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtCossResponse:
        return cls(
            event=str(raw.get("event") or ""),
            status=str(raw.get("stat") or raw.get("status"))
            if raw.get("stat") or raw.get("status")
            else None,
            conn_info=raw.get("conn_info"),
            content_id=raw.get("content_id"),
            matte_id=raw.get("matte_id"),
            portrait_matte_id=raw.get("portrait_matte_id"),
            width=_integer(raw, "width"),
            height=_integer(raw, "height"),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ArtStatResponse:
    stat: str = ""
    key: str | None = None
    previous_app_id: str | None = None
    current_app_id: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> ArtStatResponse:
        return cls(
            stat=str(raw.get("stat") or raw.get("status") or ""),
            key=None if raw.get("key") is None else str(raw.get("key")),
            previous_app_id=None if raw.get("previous_app_id") is None else str(raw.get("previous_app_id")),
            current_app_id=None if raw.get("current_app_id") is None else str(raw.get("current_app_id")),
            raw=dict(raw),
        )


@dataclass(frozen=True, slots=True)
class ArtMatteChangeResult:
    content_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtDeleteResult:
    content_ids: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtSubscriptionResponse:
    rsp: Any = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ArtSelectionResult:
    content_id: str = ""
    category_id: str = ""
    sub_category_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    is_shown: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


def _json_value(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value
