"""Step 4 tests: shared directory bindings, scan reuse, unbind isolation,
deduplicated disk_bytes / recent files / payments, partial_stats, and privacy boundaries."""

from pathlib import Path

import pytest

from atlas import assistant, scanner
from atlas.catalog import current_snapshot
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore
from atlas.sync import build_publish_bundle
from atlas.workbench import Browse, browse, deduplicated_overview, deduplicated_recent_files


def _init_v2(tmp_path: Path) -> tuple[AtlasStore, Path]:
    data_dir = tmp_path / "data"
    root = tmp_path / "project"
    root.mkdir()
    store = AtlasStore(data_dir, roots={"project": root})
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "atlas.yaml").write_text(
        "schema_version: 2\nviews:\n  - id: home\n    name: Tab一\n    desktop_ids: []\nproducts: []\nlayouts: []\n",
        encoding="utf-8",
    )
    return store, root


def test_shared_directory_scan_reuse_unbind_and_dedup_disk_bytes(tmp_path: Path, monkeypatch):
    store, root = _init_v2(tmp_path)
    shared = root / "wang_assets"
    shared.mkdir()
    (shared / "ref.png").write_bytes(b"x" * 1000)
    (shared / "spec.md").write_text("material spec", encoding="utf-8")
    work_a = root / "work_a"
    work_a.mkdir()
    (work_a / "main.py").write_bytes(b"y" * 250)

    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "proj_a", "name": "项目A",
            "bindings": [
                {"binding_id": "b-a-work", "path": "project:work_a", "role": "code", "purpose": "work"},
                {"binding_id": "b-a-shared", "path": "project:wang_assets", "role": "media", "purpose": "shared_assets"},
            ],
        }},
        {"op": "upsert_product", "product": {
            "id": "proj_b", "name": "项目B",
            "bindings": [
                {"binding_id": "b-b-shared", "path": "project:wang_assets", "role": "media", "purpose": "shared_assets"},
            ],
        }},
    ]}, expected_revision=rev)

    # Same product cannot bind the same resolved path twice.
    rev = store.load()[1]
    with pytest.raises(ValueError, match="Duplicate binding path"):
        store.apply_patch({"ops": [
            {"op": "add_binding", "product_id": "proj_b", "binding": {
                "binding_id": "b-b-dup", "path": "project:WANG_ASSETS", "role": "misc", "purpose": "reference",
            }},
        ]}, expected_revision=rev)

    # Verify scanner reuses the shared directory scan (scans wang_assets only ONCE).
    scanned_dirs: list[Path] = []
    real_scan = scanner._scan_binding

    def spy_scan(binding, directory, skip_directory):
        scanned_dirs.append(directory)
        return real_scan(binding, directory, skip_directory)

    monkeypatch.setattr(scanner, "_scan_binding", spy_scan)
    snap = scan_workspace(store)
    assert scanned_dirs.count(shared) == 1

    by_id = {p.id: p for p in snap.products}
    assert by_id["proj_a"].bindings[1].purpose == "shared_assets"
    # Both products see the shared directory's recent files under their own binding_id.
    assert any(rf.binding_id == "b-a-shared" and rf.rel_path == "ref.png" for rf in by_id["proj_a"].recent_files)
    assert any(rf.binding_id == "b-b-shared" and rf.rel_path == "ref.png" for rf in by_id["proj_b"].recent_files)

    # Global disk_bytes does NOT double-count wang_assets!
    expected_shared = (shared / "ref.png").stat().st_size + (shared / "spec.md").stat().st_size
    expected_work_a = (work_a / "main.py").stat().st_size
    res = browse(snap, Browse())
    assert res["overview"]["disk_bytes"] == expected_shared + expected_work_a
    assert res["overview"]["shared_directories"] == 1
    assert res["overview"]["partial_stats"] is False

    # Aggregated recent files deduplicate physical files across shared directories.
    dedup_files = deduplicated_recent_files([by_id["proj_a"], by_id["proj_b"]])
    assert sum(1 for f in dedup_files if f["rel_path"] == "ref.png") == 1

    # Partial stats flag when per-binding breakdown is absent on shared directories.
    legacy_a = by_id["proj_a"].model_copy(update={"binding_disk_bytes": {}})
    legacy_b = by_id["proj_b"].model_copy(update={"binding_disk_bytes": {}})
    partial_ov = deduplicated_overview([legacy_a, legacy_b])
    assert partial_ov["partial_stats"] is True

    # Unbinding shared directory from proj_a does NOT affect proj_b!
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "remove_binding", "product_id": "proj_a", "binding_id": "b-a-shared"},
    ]}, expected_revision=rev)
    snap2 = scan_workspace(store)
    by_id2 = {p.id: p for p in snap2.products}
    assert all(b.binding_id != "b-a-shared" for b in by_id2["proj_a"].bindings)
    assert any(rf.binding_id == "b-b-shared" and rf.rel_path == "ref.png" for rf in by_id2["proj_b"].recent_files)


def test_payments_dedup_by_id_never_by_amount(tmp_path: Path):
    store, _ = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "p1", "name": "项目1",
            "payments": [
                # Two legacy payments with identical amount -> MUST stay 2 separate payments!
                {"kind": "received", "amount_minor": 10000, "party": "林工"},
                {"kind": "received", "amount_minor": 10000, "party": "林工"},
                # Explicit payment ID shared with p2 -> MUST deduplicate to 1 payment!
                {"id": "pay-shared-1", "kind": "received", "amount_minor": 5000, "party": "林工"},
            ],
        }},
        {"op": "upsert_product", "product": {
            "id": "p2", "name": "项目2",
            "payments": [
                {"id": "pay-shared-1", "kind": "received", "amount_minor": 5000, "party": "林工"},
            ],
        }},
    ]}, expected_revision=rev)

    res = browse(current_snapshot(store), Browse())
    # 10000 + 10000 (two independent same-amount payments) + 5000 (deduplicated shared ID) = 25000.
    assert res["totals_minor"]["CNY"]["received"] == 25000


def test_unauthorized_shared_directory_excluded_from_ai_and_public_bundle(tmp_path: Path, monkeypatch):
    store, root = _init_v2(tmp_path)
    secret_dir = root / "secret_assets"
    secret_dir.mkdir()
    (secret_dir / "confidential.md").write_text("TOP SECRET SPEC", encoding="utf-8")

    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "priv", "name": "未授权项目", "allow_ai": False, "allow_publish": False,
            "bindings": [{"binding_id": "b-priv", "path": "project:secret_assets", "purpose": "shared_assets"}],
        }},
        {"op": "upsert_product", "product": {
            "id": "pub_linked", "name": "引用私密目录项目", "allow_ai": True, "allow_publish": True,
            "bindings": [{"binding_id": "b-pub-link", "path": "project:secret_assets", "purpose": "shared_assets"}],
        }},
        {"op": "upsert_product", "product": {
            "id": "pub_clean", "name": "纯公开项目", "allow_ai": True, "allow_publish": True,
        }},
    ]}, expected_revision=rev)
    scan_workspace(store)

    # Public bundle excludes both priv and the unauthorized shared directory.
    build_publish_bundle(store)
    pub_raw = (store.dist_web_dir / "data" / "snapshot.json").read_text(encoding="utf-8")
    assert "纯公开项目" in pub_raw
    assert "未授权项目" not in pub_raw
    assert "secret_assets" not in pub_raw
    assert "TOP SECRET SPEC" not in pub_raw

    # AI context (workspace_access=False) excludes priv and the unauthorized shared directory.
    assistant.settings(store, assistant.Settings(endpoint="http://127.0.0.1/mock", model="mock", workspace_access=False))
    captured: list[dict] = []
    monkeypatch.setattr(assistant, "_ask", lambda provider, payload: (captured.append(payload), assistant.Plan(answer="ok"))[1])
    assistant.chat(store, assistant.Chat(message="列出项目", include_all_allowed=True))
    ctx_ids = {p["id"] for p in captured[0]["context"]}
    assert "pub_clean" in ctx_ids
    assert "priv" not in ctx_ids
    assert "pub_linked" not in ctx_ids
    assert "TOP SECRET SPEC" not in str(captured[0])


def test_nested_root_aliases_to_same_physical_dir_deduplicate_stats_and_files(tmp_path: Path):
    data_dir = tmp_path / "data"
    outer = tmp_path / "outer"
    inner = outer / "inner"
    shared = inner / "shared_dir"
    shared.mkdir(parents=True)
    (shared / "asset.bin").write_bytes(b"z" * 1000)

    roots = {"outer": outer, "inner": inner}
    store = AtlasStore(data_dir, roots=roots)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "atlas.yaml").write_text(
        "schema_version: 2\nviews:\n  - id: home\n    name: Tab一\n    desktop_ids: []\nproducts: []\nlayouts: []\n",
        encoding="utf-8",
    )
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "p_outer", "name": "OuterRef",
            "bindings": [{"binding_id": "b-outer", "path": "outer:inner/shared_dir", "purpose": "shared_assets"}],
        }},
        {"op": "upsert_product", "product": {
            "id": "p_inner", "name": "InnerRef",
            "bindings": [{"binding_id": "b-inner", "path": "inner:shared_dir", "purpose": "shared_assets"}],
        }},
    ]}, expected_revision=rev)

    snap = scan_workspace(store)
    res = browse(snap, Browse(), roots=roots)
    assert res["overview"]["disk_bytes"] == 1000
    assert res["overview"]["shared_directories"] == 1
    assert res["overview"]["partial_stats"] is False
    dedup = deduplicated_recent_files([p for p in snap.products if p.id in ("p_outer", "p_inner")], roots=roots)
    assert len(dedup) == 1 and dedup[0]["rel_path"] == "asset.bin"

