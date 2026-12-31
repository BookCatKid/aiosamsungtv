"""Art app events."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .art_models import _json_value


@dataclass(frozen=True, slots=True)
class ArtEvent:
    """Base class for typed Art broadcasts."""

    name: str


@dataclass(frozen=True, slots=True)
class ArtModeChanged(ArtEvent):
    status: str | None = None


@dataclass(frozen=True, slots=True)
class ArtImageAdded(ArtEvent):
    content_id: str = ""
    category_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True, slots=True)
class ArtImageSelected(ArtEvent):
    content_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None
    is_shown: str | None = None


@dataclass(frozen=True, slots=True)
class ArtImageDeleted(ArtEvent):
    content_id: str = ""


@dataclass(frozen=True, slots=True)
class ArtMatteChanged(ArtEvent):
    content_id: str = ""
    matte_id: str | None = None
    portrait_matte_id: str | None = None


@dataclass(frozen=True, slots=True)
class ArtFavoriteChanged(ArtEvent):
    content_id: str = ""
    status: str = ""


@dataclass(frozen=True, slots=True)
class ArtSlideshowImageChanged(ArtEvent):
    current_content_id: str = ""
    slideshow_type: str = ""


@dataclass(frozen=True, slots=True)
class ArtSlideshowChanged(ArtEvent):
    value: str = ""
    category_id: str = ""
    sub_category_id: str = ""
    slideshow_type: str = ""


@dataclass(frozen=True, slots=True)
class ArtRotationChanged(ArtEvent):
    current_rotation_status: int | None = None


@dataclass(frozen=True, slots=True)
class ArtImageListAdded(ArtEvent):
    content_list: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class ArtImageOfListAdded(ArtEvent):
    file_name: str = ""
    content_id: str = ""


@dataclass(frozen=True, slots=True)
class ArtSsoLoginStatusChanged(ArtEvent):
    is_logged_in: str = ""


@dataclass(frozen=True, slots=True)
class ArtNotifySyncServer(ArtEvent):
    status: str = ""


@dataclass(frozen=True, slots=True)
class ArtResetMyPhoto(ArtEvent):
    stat: str = ""


@dataclass(frozen=True, slots=True)
class ArtBuyCheckoutFinished(ArtEvent):
    content_id: str = ""
    status: str = ""


@dataclass(frozen=True, slots=True)
class ArtSubscriptionCheckoutFinished(ArtEvent):
    subscription_id: str = ""
    status: str = ""


@dataclass(frozen=True, slots=True)
class ArtSubscriptionChanged(ArtEvent):
    is_subscribed: str = ""


@dataclass(frozen=True, slots=True)
class ArtRecentlySetUpdated(ArtEvent):
    recently_set_list: Any = None


@dataclass(frozen=True, slots=True)
class ArtPreviewStarted(ArtEvent):
    pass


@dataclass(frozen=True, slots=True)
class ArtPreviewStopped(ArtEvent):
    pass


@dataclass(frozen=True, slots=True)
class ArtGoToStandby(ArtEvent):
    pass


@dataclass(frozen=True, slots=True)
class ArtWakeup(ArtEvent):
    pass


@dataclass(frozen=True, slots=True)
class ArtPurchasedInformationUpdated(ArtEvent):
    pass


@dataclass(frozen=True, slots=True)
class ArtGenericEvent(ArtEvent):
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)


def _art_event(data: Mapping[str, Any]) -> ArtEvent:
    name = str(data.get("event") or "")
    raw = dict(data)

    def text(key: str) -> str:
        value = data.get(key)
        return "" if value is None else str(value)

    def maybe(key: str) -> str | None:
        value = data.get(key)
        return None if value is None else str(value)

    def number(key: str) -> int | None:
        try:
            return int(data[key]) if data.get(key) is not None else None
        except (TypeError, ValueError):
            return None

    if name == "art_mode_changed":
        return ArtModeChanged(name=name, status=maybe("status") or maybe("value"))
    if name == "image_added":
        return ArtImageAdded(
            name=name,
            content_id=text("content_id"),
            category_id=text("category_id"),
            matte_id=maybe("matte_id"),
            portrait_matte_id=maybe("portrait_matte_id"),
            width=number("width"),
            height=number("height"),
        )
    if name == "image_selected":
        return ArtImageSelected(
            name=name,
            content_id=text("content_id"),
            matte_id=maybe("matte_id"),
            portrait_matte_id=maybe("portrait_matte_id"),
            is_shown=maybe("is_shown"),
        )
    if name == "image_deleted":
        return ArtImageDeleted(name=name, content_id=text("content_id"))
    if name == "matte_changed":
        return ArtMatteChanged(
            name=name,
            content_id=text("content_id"),
            matte_id=maybe("matte_id"),
            portrait_matte_id=maybe("portrait_matte_id"),
        )
    if name == "favorite_changed":
        return ArtFavoriteChanged(name=name, content_id=text("content_id"), status=text("status"))
    if name == "slideshow_image_changed":
        return ArtSlideshowImageChanged(
            name=name,
            current_content_id=text("current_content_id"),
            slideshow_type=text("type"),
        )
    if name == "slideshow_changed":
        return ArtSlideshowChanged(
            name=name,
            value=text("value"),
            category_id=text("category_id"),
            sub_category_id=text("sub_category_id"),
            slideshow_type=text("type"),
        )
    if name == "rotation_changed":
        return ArtRotationChanged(name=name, current_rotation_status=number("current_rotation_status"))
    if name == "notify.reset_my_photo":
        return ArtResetMyPhoto(name=name, stat=text("stat"))
    if name == "buy_checkout_finished":
        return ArtBuyCheckoutFinished(name=name, content_id=text("content_id"), status=text("status"))
    if name == "subscription_checkout_finished":
        return ArtSubscriptionCheckoutFinished(
            name=name, subscription_id=text("subscription_id"), status=text("status")
        )
    if name == "subscription_changed":
        return ArtSubscriptionChanged(name=name, is_subscribed=text("is_subscribed"))
    if name == "recently_set_updated":
        return ArtRecentlySetUpdated(name=name, recently_set_list=_json_value(data.get("recently_set_list")))
    if name == "preview_started":
        return ArtPreviewStarted(name=name)
    if name == "preview_stopped":
        return ArtPreviewStopped(name=name)
    if name == "go_to_standby":
        return ArtGoToStandby(name=name)
    if name == "wakeup":
        return ArtWakeup(name=name)
    if name == "purchased_information_updated":
        return ArtPurchasedInformationUpdated(name=name)
    if name == "image_list_added":
        raw_list = _json_value(data.get("content_list"))
        items = (
            tuple(item for item in raw_list if isinstance(item, Mapping))
            if isinstance(raw_list, list)
            else ()
        )
        return ArtImageListAdded(name=name, content_list=items)
    if name == "image_of_list_added":
        return ArtImageOfListAdded(name=name, file_name=text("file_name"), content_id=text("content_id"))
    if name == "sso_login_status_changed":
        return ArtSsoLoginStatusChanged(name=name, is_logged_in=text("is_logged_in"))
    if name == "notify.sync_server":
        return ArtNotifySyncServer(name=name, status=text("status"))
    return ArtGenericEvent(name=name, raw=raw)
