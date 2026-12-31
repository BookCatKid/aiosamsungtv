import json
import stat

from aiosamsungtv.tokens import FileTokenStore, MemoryTokenStore


def test_memory_token_store() -> None:
    store = MemoryTokenStore({"remote": "abc"})
    assert store.get("remote") == "abc"
    assert store.get("missing") is None
    store.set("ip_control", "def")
    assert store.get("ip_control") == "def"


def test_file_token_store_roundtrip_and_permissions(tmp_path) -> None:
    path = tmp_path / "nested" / "tokens.json"
    store = FileTokenStore(path)
    assert store.get("remote") is None

    store.set("remote", "token-one")
    store.set("ip_control", "token-two")

    assert store.get("remote") == "token-one"
    assert store.get("ip_control") == "token-two"
    assert json.loads(path.read_text()) == {"remote": "token-one", "ip_control": "token-two"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_file_token_store_handles_corrupt_file(tmp_path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text("not json")
    store = FileTokenStore(path)
    assert store.get("remote") is None
    store.set("remote", "fresh")
    assert store.get("remote") == "fresh"
