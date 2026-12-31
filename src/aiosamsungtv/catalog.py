"""Bundled app IDs for installed-app scanning.

Installed apps are found by probing candidate SmartHub IDs with
``ms.application.get``. The bundled set contains the store catalog plus the
standard scan list, and installed app names read from the TV. Pass
``app_catalog`` to :class:`SamsungTV` to extend or override it.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources


@cache
def _builtin_data() -> dict[str, object]:
    raw = resources.files(__package__).joinpath("data/apps.json").read_text(encoding="utf-8")
    return json.loads(raw)


@cache
def _builtin_items() -> tuple[tuple[str, str], ...]:
    mapping: dict[str, str] = {}
    for entry in _builtin_data().get("apps", []):
        name = str(entry.get("name") or "")
        for app_id in entry.get("ids", []):
            mapping.setdefault(str(app_id), name)
    return tuple(mapping.items())


def load_builtin_catalog() -> dict[str, str]:
    """Return a fresh ``{app_id: name}`` mapping of bundled apps."""

    return dict(_builtin_items())


def load_builtin_scan_ids() -> tuple[str, ...]:
    """Return the bundled standard scan IDs."""

    return tuple(str(app_id) for app_id in _builtin_data().get("scan_ids", []))


def catalog_updated() -> str:
    """Return the bundled catalog date."""

    return str(_builtin_data().get("updated", ""))
