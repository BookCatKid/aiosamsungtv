from aiosamsungtv.catalog import catalog_updated, load_builtin_catalog, load_builtin_scan_ids


def test_builtin_catalog_is_populated_and_fresh_copy() -> None:
    catalog = load_builtin_catalog()
    assert len(catalog) >= 2300
    assert catalog["3201907018807"] == "Netflix"
    assert catalog["3201412000694"] == "App Launcher"
    assert catalog["3201708014618"] == "ESPN"
    assert catalog["3201903017953"] == "Fubo"
    assert catalog["3201608010450"] == "HGTV GO - Stream Live TV"
    assert catalog["3202406035866"] == "Pixel Dash"
    assert all(name for name in catalog.values())

    catalog["x"] = "changed"
    assert "x" not in load_builtin_catalog()


def test_catalog_updated() -> None:
    assert catalog_updated() == "2026-12-30"


def test_standard_scan_ids() -> None:
    scan_ids = load_builtin_scan_ids()
    assert len(scan_ids) == 153
    assert "3201907018807" in scan_ids
    assert "3202403034698" not in scan_ids
