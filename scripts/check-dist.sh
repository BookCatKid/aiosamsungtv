#!/bin/sh
# Build a temporary sdist and install its wheel outside the source tree.
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d "$PWD/build-check.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
uv build --no-sources --out-dir "$work/dist"
uvx twine check --strict "$work"/dist/*
if [ "$#" -eq 0 ]; then
    set -- 3.11
fi
for version do
    envdir="$work/venv-$version"
    uv venv --python "$version" "$envdir"
    uv pip install --python "$envdir/bin/python" "$work"/dist/*.whl
    uv pip check --python "$envdir/bin/python"
    (
        cd "$work"
        "$envdir/bin/aiosamsungtv" power on --help
        "$envdir/bin/python" -I - <<'PY'
import sys
from importlib.metadata import distribution, version
from pathlib import Path

import aiosamsungtv as tv
from aiosamsungtv.catalog import load_builtin_catalog, load_builtin_scan_ids
from aiosamsungtv.ipcontrol import IP_COMMANDS

assert Path(tv.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert tv.__version__ == version("aiosamsungtv")
dist = distribution("aiosamsungtv")
assert dist.metadata["License-Expression"] == "LGPL-3.0-only"
for name in ("LICENSE", "COPYING"):
    assert any(str(path).endswith(f"/licenses/{name}") for path in dist.files)
urls = dict(url.split(", ", 1) for url in dist.metadata.get_all("Project-URL", []))
assert {"Repository", "Issues", "Installation"} <= urls.keys()
assert IP_COMMANDS["powerControl"]
# Some older scan IDs have no current store entry.
ids = load_builtin_scan_ids()
assert ids and len(set(ids)) == len(ids) and all(item.isdigit() for item in ids)
assert "Netflix" in load_builtin_catalog().values()
PY
    )
    uv pip install --python "$envdir/bin/python" pytest 'pytest-asyncio>=0.24'
    "$envdir/bin/python" -I -m pytest -W error tests
done
