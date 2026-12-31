"""SmartHub app discovery and foreground tracking."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Literal

from .catalog import load_builtin_catalog, load_builtin_scan_ids
from .exceptions import MobileBFFError
from .mobilebff import MobileBFF
from .models import AppInfo
from .tokens import APP_INVENTORY, TokenStore

AppScanMode = Literal["standard", "extensive"]
SCAN_MODES = ("standard", "extensive")
_CACHE_VERSION = 1


def _scan_mode(scan: str) -> AppScanMode:
    if scan not in SCAN_MODES:
        raise ValueError(f"scan must be one of {', '.join(SCAN_MODES)}")
    return scan  # type: ignore[return-value]


def match_app(apps: list[AppInfo], target: str) -> str:
    """Require an unambiguous installed name."""
    matches = [app.id for app in apps if app.name.casefold() == target.casefold()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError(f"Unknown app {target!r}. Try the numeric SmartHub ID.")
    raise ValueError(f"Multiple apps named {target!r}. Choose an ID from {', '.join(matches)}.")


class AppInventory:
    """Cache installed IDs, but read visibility from fresh replies."""

    def __init__(
        self,
        catalog: Mapping[str, str] | None,
        scan: AppScanMode = "standard",
        store: TokenStore | None = None,
    ) -> None:
        self.scan = _scan_mode(scan)
        self.names = load_builtin_catalog()
        self._scan_ids = set(load_builtin_scan_ids())
        if catalog:
            self.names.update(catalog)
            self._scan_ids.update(catalog)
        self._store = store
        self._apps: list[AppInfo] | None = None
        self._apps_scan: AppScanMode | None = None
        self._loaded_saved = False
        self._missing: tuple[str, ...] = ()
        self._apps_missing: tuple[str, ...] = ()
        self._generation = 0
        self._lock = asyncio.Lock()

    @property
    def missing(self) -> tuple[str, ...]:
        """IDs that did not answer in the most recent scan or saved result."""

        return self._missing

    def invalidate(self, *, clear_saved: bool = False) -> None:
        self._generation += 1
        self._apps = None
        self._apps_scan = None
        self._apps_missing = ()
        self._loaded_saved = False
        self._missing = ()
        if clear_saved and self._store is not None:
            self._store.set(APP_INVENTORY, "")

    def remember(self, app_id: str) -> None:
        added_scan = app_id not in self._scan_ids
        if added_scan:
            self._scan_ids.add(app_id)
        if not self.names.get(app_id):
            self.names[app_id] = ""
        if added_scan or not self.names.get(app_id):
            self.invalidate(clear_saved=True)

    def app_installed(self, app_id: str, name: str = "") -> None:
        """Invalidate cached inventory after an app is installed."""

        if name:
            self.names[app_id] = name
        self._scan_ids.add(app_id)
        self.invalidate(clear_saved=True)

    def app_removed(self, app_id: str) -> None:
        """Invalidate cached inventory after an app is removed."""

        self.invalidate(clear_saved=True)

    def _load_saved(self, mode: AppScanMode) -> tuple[list[AppInfo], tuple[str, ...]] | None:
        if self._store is None:
            return None
        raw = self._store.get(APP_INVENTORY)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("version") != _CACHE_VERSION:
            return None
        if data.get("scan") != mode or not isinstance(data.get("apps"), list):
            return None
        apps: list[AppInfo] = []
        for item in data["apps"]:
            if not isinstance(item, dict):
                return None
            app_id = str(item.get("id") or "")
            if not app_id:
                return None
            apps.append(
                AppInfo(
                    id=app_id,
                    name=str(item.get("name") or self.names.get(app_id) or ""),
                    version=item.get("version"),
                )
            )
        raw_missing = data.get("missing", [])
        missing = tuple(str(app_id) for app_id in raw_missing) if isinstance(raw_missing, list) else ()
        return apps, missing

    def _save(self, mode: AppScanMode, apps: list[AppInfo], missing: list[str]) -> None:
        if self._store is None:
            return
        payload = {
            "version": _CACHE_VERSION,
            "scan": mode,
            "apps": [{"id": app.id, "name": app.name, "version": app.version} for app in apps],
            "missing": missing,
        }
        self._store.set(APP_INVENTORY, json.dumps(payload, separators=(",", ":"), sort_keys=True))

    def named(self, app: AppInfo) -> AppInfo:
        return app if app.name else replace(app, name=self.names.get(app.id) or app.id)

    async def installed(
        self,
        client: MobileBFF,
        refresh: bool = False,
        scan: AppScanMode | None = None,
        allow_partial: bool = False,
    ) -> list[AppInfo]:
        mode = self.scan if scan is None else _scan_mode(scan)
        async with self._lock:
            if not refresh:
                if (
                    self._apps is not None
                    and self._apps_scan == mode
                    and (allow_partial or not self._apps_missing)
                ):
                    self._missing = self._apps_missing
                    return self._apps.copy()
                saved = self._load_saved(mode)
                if saved is not None:
                    apps, missing = saved
                    if allow_partial or not missing:
                        self._apps = apps
                        self._apps_scan = mode
                        self._loaded_saved = True
                        self._apps_missing = self._missing = missing
                        return apps.copy()
            while True:
                generation = self._generation
                for tile in await client.tiles():
                    if tile.app_id:
                        self._scan_ids.add(tile.app_id)
                        if not self.names.get(tile.app_id):
                            self.names[tile.app_id] = tile.title
                if mode == "standard":
                    ids = tuple(sorted(self._scan_ids, key=int))
                else:
                    ids = tuple(dict.fromkeys([*self.names, *sorted(self._scan_ids, key=int)]))
                replies = await client.app_get_many(ids, timeout=5.0 + len(ids) * 0.012)
                missing = [app_id for app_id in ids if app_id not in replies]
                if missing:
                    with contextlib.suppress(MobileBFFError):
                        replies.update(await client.app_get_many(missing, timeout=5.0 + len(missing) * 0.012))
                    missing = [app_id for app_id in ids if app_id not in replies]
                if generation != self._generation:
                    # An app install/removal or explicit cache invalidation arrived
                    # mid-scan. Do not repopulate the cache with a superseded result.
                    continue
                self._missing = tuple(missing)
                if missing and not allow_partial:
                    raise MobileBFFError(f"App inventory scan missed {len(missing)} of {len(ids)} IDs")
                apps = [self.named(app) for app in replies.values() if app is not None]
                apps.sort(key=lambda app: (app.name.casefold(), app.id))
                self._apps = apps
                self._apps_scan = mode
                self._apps_missing = self._missing
                self._loaded_saved = False
                self._save(mode, apps, missing)
                return apps.copy()

    async def foreground(self, client: MobileBFF) -> AppInfo | None:
        while True:
            freshly_scanned = False
            if self._apps is None or self._apps_missing:
                await self.installed(client)
                freshly_scanned = not self._loaded_saved
            if freshly_scanned:
                apps = self._apps or []
            else:
                generation = self._generation
                ids = [app.id for app in self._apps or []]
                replies = await client.app_get_many(ids)
                if generation != self._generation:
                    continue
                if missing := set(ids).difference(replies):
                    # Missing replies are not evidence that an app has exited.
                    raise MobileBFFError(f"Foreground scan missed {len(missing)} of {len(ids)} IDs")
                apps = [self.named(app) for app in replies.values() if app is not None]
            return min((app for app in apps if app.visible), key=lambda app: app.id, default=None)
