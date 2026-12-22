"""Local library switching must not modify the old catalog or project roots."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas import constants, storage
from atlas.api import create_app
from atlas.store import AtlasStore, _file_lock


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "settings"))
    monkeypatch.setattr(constants, "DEFAULT_DATA_DIR", tmp_path / "source")
    monkeypatch.setenv("ATLAS_ROOT_PROJECT", str(tmp_path / "projects"))
    store = AtlasStore()
    store.initialize()
    store.apply_patch({"ops": [{"op": "upsert_product", "product": {"id": "one", "name": "One"}}]})
    (store.notes_dir / "one.md").write_text("my note")
    (store.covers_dir / "one.webp").write_bytes(b"cover")
    (store.data_dir / "desktop-settings.json").write_text('{"gesture":"B","auto_fill":false}')
    with TestClient(create_app(store)) as client:
        meta = client.get("/api/meta").json()
        client.headers["X-Atlas-Token"] = meta["write_token"]
        yield client, store, {"source": str(store.data_dir), "revision": meta["revision"],
                              "path": str(tmp_path / "新位置" / "BoneDeck")}


url = "/api/settings/storage"


def test_switch_live_and_reopen(library, monkeypatch):
    client, old, body = library
    assert client.get(url).json()["selectable"]
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    new = AtlasStore()
    assert new.data_dir == Path(body["path"])
    assert client.get("/api/meta").json()["data_dir"] == body["path"]
    assert new.load() == old.load()
    assert (new.notes_dir / "one.md").read_text() == "my note"
    assert (new.covers_dir / "one.webp").read_bytes() == b"cover"
    assert new.undo_log_path.read_bytes() == old.undo_log_path.read_bytes()
    assert client.get("/api/settings/desktop").json()["auto_fill"] is False
    assert client.put("/api/settings/scan-schedule", json={"frequency":"weekly"}).is_success
    assert (new.data_dir / "scan-schedule.json").exists()
    assert not (old.data_dir / "scan-schedule.json").exists()
    monkeypatch.setenv("ATLAS_DATA_DIR", str(old.data_dir))
    assert AtlasStore().data_dir == old.data_dir
    assert not client.get(url).json()["selectable"]


def test_reject_unsafe_busy_or_failed_copy(library, tmp_path, monkeypatch):
    client, old, body = library
    occupied = tmp_path / "full"
    occupied.mkdir()
    (occupied / "private").write_text("keep")
    for path in [occupied, old.data_dir / "new", tmp_path, tmp_path / "projects" / "new", "relative"]:
        assert client.post(url, json={**body, "path": str(path)}).status_code == 422
    assert client.post(url, json={**body, "revision": "old"}).status_code == 409
    with _file_lock(old.cache_dir / "task-scan.lock", 0):
        assert client.post(url, json=body).status_code == 423
    monkeypatch.setattr(storage, "_digest", lambda path: str(path))
    assert client.post(url, json=body).status_code == 422
    assert not constants.location_file().exists()
    assert client.get(url).json()["path"] == body["source"]
    assert (occupied / "private").read_text() == "keep"
    assert old.load()[1] == body["revision"]
