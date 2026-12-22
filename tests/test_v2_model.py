"""Tests for Bone Deck v2 minimal model: members, sparse layouts, null values, guards, and faults."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas.api import create_app
from atlas.catalog import current_snapshot
from atlas.store import AtlasStore, ConflictError


def _init_v2(tmp_path: Path) -> AtlasStore:
    data_dir = tmp_path / "data"
    root = tmp_path / "project"
    root.mkdir()
    store = AtlasStore(data_dir, roots={"project": root})
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "atlas.yaml").write_text(
        "schema_version: 2\nviews:\n  - id: home\n    name: Tab一\n    desktop_ids: []\nproducts: []\nlayouts: []\n",
        encoding="utf-8",
    )
    return store


def _token(client: TestClient) -> dict[str, str]:
    return {"x-atlas-token": client.get("/api/meta").json()["write_token"]}


def test_v1_catalog_rejects_v2_operations_without_mutation(tmp_path: Path):
    data_dir = tmp_path / "v1"
    root = tmp_path / "project"
    root.mkdir()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "atlas.yaml").write_text("schema_version: 1\nproducts: []\nclusters: []\nlayouts: []\n", encoding="utf-8")
    store = AtlasStore(data_dir, roots={"project": root})
    store.initialize()
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "a", "name": "A"}},
        {"op": "upsert_product", "product": {"id": "b", "name": "B"}},
    ]})
    before_bytes = store.config_path.read_bytes()

    with pytest.raises(ValueError, match="schema_version 2"):
        store.apply_patch({"ops": [{"op": "add_member", "container_id": "a", "product_id": "b"}]})
    assert store.config_path.read_bytes() == before_bytes

    with pytest.raises(ValueError, match="schema_version 2"):
        store.apply_patch({"ops": [{"op": "set_layout", "layout": {
            "space_id": "inside:a", "product_id": "b", "section": "cols:8", "x": 0, "y": 0, "width": 1, "height": 1,
        }}]})
    assert store.config_path.read_bytes() == before_bytes


def test_null_status_and_zero_vs_unknown_progress(tmp_path: Path):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "org", "name": "整理框", "role": "organizer"}},
        {"op": "upsert_product", "product": {"id": "zero", "name": "零进度", "progress": 0}},
        {"op": "upsert_product", "product": {"id": "unk", "name": "未知进度"}},
        {"op": "upsert_product", "product": {"id": "act", "name": "进行中", "status": "active", "progress": 50}},
    ]}, expected_revision=rev)

    snap = current_snapshot(store)
    by_id = {p.id: p for p in snap.products}
    assert by_id["org"].role == "organizer"
    assert by_id["org"].status is None
    assert by_id["org"].progress is None
    assert by_id["zero"].status is None
    assert by_id["zero"].progress == 0
    assert by_id["unk"].progress is None
    assert by_id["act"].status == "active"
    assert by_id["act"].progress == 50


def test_members_dedup_multilevel_cycles_and_empty_preservation(tmp_path: Path):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    res = store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "a", "name": "A"}},
        {"op": "upsert_product", "product": {"id": "b", "name": "B", "role": "organizer"}},
        {"op": "upsert_product", "product": {"id": "c", "name": "C"}},
        {"op": "add_to_desktop", "view_id": "home", "product_ids": ["a", "b", "c"]},
        {"op": "add_member", "container_id": "a", "product_ids": ["b", "b"]},
        {"op": "add_member", "container_id": "b", "product_id": "c"},
        {"op": "set_layout", "layout": {"space_id": "inside:b", "product_id": "c", "section": "cols:8", "width": 2, "height": 2}},
    ]}, expected_revision=rev)

    cfg, rev = store.load()
    by_id = {p.id: p for p in cfg.products}
    # Duplicate add does not add duplicate item; 3-level acyclic nesting works.
    assert by_id["a"].member_ids == ["b"]
    assert by_id["b"].member_ids == ["c"]
    assert len(cfg.layouts) == 1

    # Cycle (c -> a) rejects the entire batch without writing.
    before_bytes = store.config_path.read_bytes()
    with pytest.raises(ValueError, match="cycle"):
        store.apply_patch({"ops": [
            {"op": "update_product", "product_id": "c", "changes": {"name": "ShouldNotPersist"}},
            {"op": "add_member", "container_id": "c", "product_id": "a"},
        ]}, expected_revision=rev)
    assert store.config_path.read_bytes() == before_bytes

    # Self-containment rejects the entire batch without writing.
    with pytest.raises(ValueError, match="Self-containment"):
        store.apply_patch({"ops": [
            {"op": "add_member", "container_id": "a", "product_id": "a"},
        ]}, expected_revision=rev)
    assert store.config_path.read_bytes() == before_bytes

    # Removing c from b cleans up inside:b layout but preserves b, its role, and its identity.
    res = store.apply_patch({"ops": [
        {"op": "remove_member", "container_id": "b", "product_id": "c"},
    ]}, expected_revision=rev)
    cfg, rev = store.load()
    by_id = {p.id: p for p in cfg.products}
    assert by_id["b"].member_ids == []
    assert by_id["b"].role == "organizer"
    assert cfg.layouts == []

    # Undo restores member and its inside:b layout atomically.
    store.undo(res.undo_id, expected_revision=rev)
    cfg, _ = store.load()
    by_id = {p.id: p for p in cfg.products}
    assert by_id["b"].member_ids == ["c"]
    assert len(cfg.layouts) == 1


def test_v2_api_requires_revision_handles_409_and_ai_guard(tmp_path: Path):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "pub", "name": "Open", "allow_ai": True}},
        {"op": "upsert_product", "product": {"id": "priv", "name": "Private", "allow_ai": False}},
        {"op": "add_to_desktop", "view_id": "home", "product_ids": ["pub", "priv"]},
    ]}, expected_revision=rev)
    app = create_app(store)
    client = TestClient(app)
    headers = _token(client)
    rev = store.load()[1]

    # Missing expected_revision is rejected on v2 apply & undo.
    missing = client.post("/api/apply", headers=headers, json={
        "ops": [{"op": "add_member", "container_id": "pub", "product_id": "priv"}],
    })
    assert missing.status_code == 422

    # Stale expected_revision returns 409.
    stale = client.post("/api/apply", headers=headers, json={
        "expected_revision": "stale-rev",
        "ops": [{"op": "add_member", "container_id": "pub", "product_id": "priv"}],
    })
    assert stale.status_code == 409

    # AI actor cannot touch unauthorized product (allow_ai=False).
    before_bytes = store.config_path.read_bytes()
    denied = client.post("/api/apply", headers=headers, json={
        "actor": "ai",
        "expected_revision": rev,
        "ops": [{"op": "add_member", "container_id": "pub", "product_id": "priv"}],
    })
    assert denied.status_code == 422
    assert store.config_path.read_bytes() == before_bytes

    # Valid revision succeeds, and undo without expected_revision is rejected (422) while stale is 409.
    ok = client.post("/api/apply", headers=headers, json={
        "expected_revision": rev,
        "ops": [{"op": "add_member", "container_id": "pub", "product_id": "priv"}],
    })
    assert ok.status_code == 200
    new_rev = ok.json()["revision"]
    assert client.post("/api/undo", headers=headers, json={}).status_code == 422
    assert client.post("/api/undo", headers=headers, json={"expected_revision": rev}).status_code == 409
    assert client.post("/api/undo", headers=headers, json={"expected_revision": new_rev}).status_code == 200


def test_mid_write_failure_rolls_back_config_and_notes(tmp_path: Path, monkeypatch):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "p", "name": "P"}},
        {"op": "set_note", "product_id": "p", "note": "original note"},
    ]}, expected_revision=rev)
    before_config = store.config_path.read_bytes()
    before_note = (store.notes_dir / "p.md").read_bytes()
    rev = store.load()[1]

    real_write = store._write_file
    calls = 0

    def failing_write(path, contents, roots):
        nonlocal calls
        calls += 1
        if path == store.config_path:
            raise OSError("simulated disk full")
        return real_write(path, contents, roots)

    monkeypatch.setattr(store, "_write_file", failing_write)
    with pytest.raises(OSError, match="simulated disk full"):
        store.apply_patch({"ops": [
            {"op": "update_product", "product_id": "p", "changes": {"name": "Changed"}},
            {"op": "set_note", "product_id": "p", "note": "new note", "expected_note_revision": current_snapshot(store).products[0].note_revision},
        ]}, expected_revision=rev)

    assert store.config_path.read_bytes() == before_config
    assert (store.notes_dir / "p.md").read_bytes() == before_note
