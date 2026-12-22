"""Comprehensive backend tests for Bone Deck C2 Finish (V2 strictness, AI auth, CLI,
two-channel relations, guide admission, and multi-binding cache preservation)."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from atlas import assistant
from atlas.api import create_app
from atlas.catalog import current_snapshot
from atlas.cli import app as cli_app
from atlas.constants import RelationType
from atlas.media import save_manual_cover
from atlas.models import (
    Binding,
    Cluster,
    PatchDocument,
    PatchOp,
    Product,
    Relation,
    RelationCandidate,
    RelationExclusion,
)
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore
from atlas.workbench import Browse, browse, discover_relation_candidates, match_project_guide, product_relations


def _png_bytes(color: str = "navy") -> bytes:
    buf = BytesIO()
    Image.new("RGB", (24, 24), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[AtlasStore, Path]:
    roots = {}
    for alias in ("project", "vscode", "pio"):
        d = tmp_path / alias
        d.mkdir()
        roots[alias] = d
        monkeypatch.setenv(f"ATLAS_ROOT_{alias.upper()}", str(d))
    data_dir = tmp_path / "catalog"
    monkeypatch.setenv("ATLAS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("ATLAS_ROOTS", json.dumps({k: str(v) for k, v in roots.items()}))
    store = AtlasStore(data_dir, roots=roots)
    store.initialize()
    return store, roots["project"]


def test_v2_init_rejects_legacy_cluster_writes_and_defaults_organizer_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _ = _make_store(tmp_path, monkeypatch)
    cfg, rev = store.load()
    assert cfg.schema_version == 2
    assert len(cfg.views) == 1 and cfg.views[0].id == "home"

    # Legacy cluster ops must fail clearly in V2.
    with pytest.raises(ValueError, match="disabled in schema_version 2"):
        store.apply_patch({"ops": [{"op": "upsert_cluster", "cluster": {"id": "c1", "name": "C1"}}]}, expected_revision=rev)
    with pytest.raises(ValueError, match="disabled in schema_version 2"):
        store.apply_patch({"ops": [{"op": "delete_cluster", "cluster_id": "c1"}]}, expected_revision=rev)
    with pytest.raises(ValueError, match="disabled in schema_version 2"):
        store.apply_patch({"ops": [
            {"op": "upsert_product", "product": {"id": "p1", "name": "P1"}},
            {"op": "move_product", "product_id": "p1", "cluster_id": "c1"},
        ]}, expected_revision=rev)
    with pytest.raises(ValueError, match="disabled in schema_version 2"):
        save_manual_cover(store, "cluster", "c1", _png_bytes(), filename="c.png", expected_revision=rev)

    # Newly created organizers default to closed AI/publish permissions (no legacy fallback leak).
    ch = store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "org1", "name": "新集群", "role": "organizer"}},
        {"op": "attach_category_organizer", "category_kind": "partner", "name": "林工"},
    ]}, expected_revision=rev)
    cfg2, rev2 = store.load()
    org1 = next(p for p in cfg2.products if p.id == "org1")
    assert org1.ai_allowed is False and org1.publish_allowed is False
    rule = next(r for r in cfg2.category_rules if r.kind == "partner" and r.name == "林工")
    cat_org = next(p for p in cfg2.products if p.id == rule.organizer_id)
    assert cat_org.ai_allowed is False and cat_org.publish_allowed is False

    # rename_category must also update attached organizer name.
    store.apply_patch({"ops": [
        {"op": "rename_category", "category_kind": "partner", "name": "林工", "new_name": "王工"},
    ]}, expected_revision=rev2)
    cfg3, _ = store.load()
    cat_org_after = next(p for p in cfg3.products if p.id == rule.organizer_id)
    assert cat_org_after.name == "王工"


def test_ai_guard_closes_all_permission_leaks_and_mixed_tab_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proj = _make_store(tmp_path, monkeypatch)
    d1 = proj / "pub_dir"
    d2 = proj / "priv_dir"
    d1.mkdir()
    d2.mkdir()
    (d1 / "a.txt").write_text("hi")
    (d2 / "b.txt").write_text("secret")

    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "pub", "name": "PublicItem", "allow_ai": True, "allow_publish": False,
            "domains": ["软件"], "partners": ["北岸"],
            "bindings": [{"binding_id": "b-pub", "path": "project:pub_dir", "purpose": "work"}],
        }},
        {"op": "upsert_product", "product": {
            "id": "priv", "name": "PrivateItem", "allow_ai": False, "allow_publish": False,
            "domains": ["软件"], "partners": ["北岸"],
            "bindings": [{"binding_id": "b-priv", "path": "project:priv_dir", "purpose": "work"}],
        }},
        {"op": "add_to_desktop", "view_id": "home", "product_ids": ["pub", "priv"]},
    ]}, expected_revision=rev)

    rev = store.load()[1]
    # Every previously leaked AI op must be rejected on priv (allow_ai=False).
    forbidden_ops = [
        {"op": "remember_fact", "product_id": "priv", "fact": "leaked"},
        {"op": "add_tags", "product_id": "priv", "tags": ["t1"]},
        {"op": "set_cover", "product_id": "priv", "cover": "thumbs/x.webp"},
        {"op": "add_relation", "relation": {"source_id": "pub", "target_id": "priv", "type": "companion_of"}},
        {"op": "delete_domain", "name": "软件"},
        {"op": "delete_partner", "name": "北岸"},
        {"op": "rename_category", "category_kind": "domain", "name": "软件", "new_name": "工程"},
        {"op": "delete_desktop", "view_id": "home"},
        {"op": "rename_desktop", "view_id": "home", "name": "改名"},
        {"op": "add_binding", "product_id": "pub", "binding": {"binding_id": "b-ai", "path": "project:priv_dir"}},
    ]
    for op in forbidden_ops:
        with pytest.raises(ValueError):
            store.apply_patch(PatchDocument(actor="ai", ops=[op]), expected_revision=rev)

    # Scoped AI patch rejects out-of-scope product or op even when allow_ai=True.
    with pytest.raises(ValueError, match="outside authorized scope"):
        store.apply_patch(
            PatchDocument(actor="ai", ops=[{"op": "add_tags", "product_id": "pub", "tags": ["ok"]}]),
            expected_revision=rev, scope_products={"other"},
        )
    with pytest.raises(ValueError, match="outside authorized scope"):
        store.apply_patch(
            PatchDocument(actor="ai", ops=[{"op": "add_tags", "product_id": "pub", "tags": ["ok"]}]),
            expected_revision=rev, scope_ops={"remember_fact"},
        )

    # Mixed-permission Tab in _prepare_chat: retains visible "pub", filters out "priv", even with workspace_access=True!
    assistant.settings(store, assistant.Settings(
        endpoint="http://127.0.0.1:11434/v1", model="mock", workspace_access=True,
    ))
    prepared, early = assistant._prepare_chat(store, assistant.Chat(message="查看桌面"))
    assert early is None and prepared is not None
    payload = prepared[4]
    assert [row["id"] for row in payload["context"]] == ["pub"]
    assert payload["desktops"] == [{"id": "home", "name": "Tab一", "product_ids": ["pub"]}]
    assert "priv" not in json.dumps(payload, ensure_ascii=False)


def test_local_root_batch_scan_admit_and_undo(tmp_path, monkeypatch):
    store, _ = _make_store(tmp_path, monkeypatch)
    runner = CliRunner()
    def run(*args, fail=False):
        result = runner.invoke(cli_app, [*args, "--json"])
        assert (result.exit_code != 0) == fail, result.output
        return json.loads(result.output)

    paths = [tmp_path / name for name in ("设计素材", "2026 Music")]
    for path in paths:
        (path / "作品").mkdir(parents=True)
        (path / "作品/README.md").write_text("unchanged")
    args = [str(p) for p in paths]
    before = store.load()[1]
    run("add-root", args[0], str(tmp_path / "missing"), fail=True)
    run("add-root", args[0], "--alias", "project", fail=True)
    run("add-root", str(store.cache_dir), fail=True)
    run("add-root", str(tmp_path), fail=True)
    plan = run("add-root", *args, "--dry-run")
    assert store.load()[1] == before and len(plan["changes"]) == 2
    added = run("add-root", *args, "--revision", before)
    aliases = [row["alias"] for row in added["changes"]]
    assert run("add-root", *args)["changes"] == []
    run("remove-root", *aliases, "--revision", before, fail=True)
    run("scan")
    assert run("admit", "--root", aliases[0], "--dry-run")["count"] == 1
    assert run("admit", "--all", "--dry-run")["count"] == 2
    change = run("admit", "--all")
    assert change["count"] == 2
    inspected = run("inspect", *change["product_ids"])["products"]
    assert len(inspected) == 2 and all("home" in p["tabs"] for p in inspected)
    assert all(not p.ai_allowed and not p.publish_allowed for p in store.load()[0].products)
    run("remove-root", *aliases, fail=True)
    run("undo", "--revision", change["revision"])
    assert not store.load()[0].products
    run("remove-root", *aliases)
    assert not store.load()[0].roots
    assert run("schedule", "--frequency", "daily")["frequency"] == "daily"
    assert run("schedule")["frequency"] == "daily"
    assert "add-root" in run("capabilities")["commands"]
    for path in paths:
        assert list(path.rglob("*")) == [path / "作品", path / "作品/README.md"]
        assert (path / "作品/README.md").read_text() == "unchanged"


def test_local_ai_cover_delete_and_undo(tmp_path, monkeypatch):
    store, root = _make_store(tmp_path, monkeypatch)
    runner = CliRunner()
    rev = store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "local", "name": "Local"}},
    ]}).revision
    image = root / "original.png"
    image.write_bytes(_png_bytes())
    cover = store.data_dir / "covers/local.webp"
    cmd = ["cover", "local", str(image), "--ai", "--json"]
    preview = runner.invoke(cli_app, [*cmd, "--dry-run"])
    assert preview.exit_code == 0, preview.output
    assert not cover.exists() and store.load()[1] == rev
    assert runner.invoke(cli_app, cmd).exit_code != 0
    result = runner.invoke(cli_app, [*cmd, "--revision", rev])
    assert result.exit_code == 0, result.output
    with Image.open(cover) as imported:
        assert imported.format == "WEBP"
    rev = json.loads(result.output)["revision"]
    delete = {"op": "delete_product", "product_id": "local"}
    with pytest.raises(ValueError):
        store.apply_patch({"actor": "ai", "ops": [delete]}, expected_revision=rev)
    cmd = ["apply", "-", "--ai", "--revision", rev, "--json"]
    forbidden = {"op": "update_product", "product_id": "local", "changes": {"allow_publish": True}}
    assert runner.invoke(cli_app, cmd, input=json.dumps({"ops": [forbidden]})).exit_code != 0
    result = runner.invoke(cli_app, cmd, input=json.dumps({"ops": [delete]}))
    assert result.exit_code == 0, result.output
    assert not store.load()[0].products and image.read_bytes() == _png_bytes()
    for _ in range(2):
        undo = runner.invoke(cli_app, ["undo", "--revision", store.load()[1]])
        assert undo.exit_code == 0, undo.output
    assert store.load()[0].products[0].cover is None and not cover.exists()


def test_cli_v2_list_authorize_bind_admit_guide_and_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proj = _make_store(tmp_path, monkeypatch)
    runner = CliRunner()
    wang_dir = proj / "xinghang_outsource"
    shared_dir = proj / "wang_shared"
    cand_dir = proj / "unassigned_cand"
    for d in (wang_dir, shared_dir, cand_dir):
        d.mkdir()
        (d / "info.txt").write_text("hello")

    # Seed one formal product + one guide-only entry + scan unassigned candidate.
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "p_existing", "name": "已有项目", "allow_ai": False,
            "partners": ["北岸"], "domains": ["建模"],
        }},
    ]}, expected_revision=rev)
    (store.data_dir / "project-guide.json").write_text(json.dumps({
        "folders": {"f_work": str(wang_dir), "f_shared": str(shared_dir)},
        "projects": [{
            "id": "wang_xinghang",
            "title": "星航外包",
            "refs": [],
            "domains": ["摄影"],
            "partnerLabel": "林工",
            "paths": [["工作目录", "f_work", "星航外包"], ["共用素材", "f_shared", "林工素材库"]],
            "advice": ["核对交付样片"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    scan_workspace(store)

    # 1. atlas list --unassigned returns ONLY unassigned directories (not registered p_existing!).
    res_un = runner.invoke(cli_app, ["list", "--unassigned", "--json"])
    assert res_un.exit_code == 0, res_un.output
    data_un = json.loads(res_un.output)
    un_ids = {p["id"] for p in data_un["products"]}
    assert "project__unassigned_cand" in un_ids and "p_existing" not in un_ids
    assert all(p["unassigned"] is True for p in data_un["products"])

    # 2. atlas list --json includes full V2 fields.
    res_all = runner.invoke(cli_app, ["list", "--json"])
    assert res_all.exit_code == 0
    data_all = json.loads(res_all.output)
    assert data_all["schema_version"] == 2
    assert "views" in data_all and "category_rules" in data_all and "relations" in data_all
    p_row = next(p for p in data_all["products"] if p["id"] == "p_existing")
    assert p_row["role"] == "work" and p_row["partners"] == ["北岸"] and p_row["ai_allowed"] is False
    assert p_row["local_ai_allowed"] is True
    local_patch = json.dumps({"ops": [
        {"op": "remember_fact", "product_id": "p_existing", "fact": "本地整理"},
    ]})
    before_local = store.load()[1]
    for flags in (["--dry-run"], ["--revision", before_local]):
        local = runner.invoke(cli_app, ["apply", "-", "--ai", "--json", *flags], input=local_patch)
        assert local.exit_code == 0, local.output
    cfg, after_local = store.load()
    updated = next(p for p in cfg.products if p.id == "p_existing")
    assert "本地整理" in updated.background and not updated.ai_allowed
    assert runner.invoke(cli_app, ["undo", "--revision", after_local]).exit_code == 0

    # 3. Categories before admission: 林工 present with include_guide=True, absent with --no-guide.
    c_with = json.loads(runner.invoke(cli_app, ["categories", "partner", "--json"]).output)
    c_without = json.loads(runner.invoke(cli_app, ["categories", "partner", "--no-guide", "--json"]).output)
    assert any(c["name"] == "林工" for c in c_with["categories"])
    assert not any(c["name"] == "林工" for c in c_without["categories"])

    # 4. Admit guide entry -> appears in --no-guide, NOT duplicated in --include-guide, undo restores!
    rev = store.load()[1]
    admit_res = runner.invoke(cli_app, ["admit-guide", "wang_xinghang", "--ai", "--revision", rev, "--json"])
    assert admit_res.exit_code == 0, admit_res.output
    admitted_info = json.loads(admit_res.output)
    assert admitted_info["product_id"] == "wang_xinghang"

    c_with2 = json.loads(runner.invoke(cli_app, ["categories", "partner", "--json"]).output)
    c_without2 = json.loads(runner.invoke(cli_app, ["categories", "partner", "--no-guide", "--json"]).output)
    wang_with = next(c for c in c_with2["categories"] if c["name"] == "林工")
    wang_without = next(c for c in c_without2["categories"] if c["name"] == "林工")
    assert wang_with["member_ids"] == ["wang_xinghang"]  # zero duplication!
    assert wang_without["member_ids"] == ["wang_xinghang"]
    # Verify work + shared_assets bindings preserved & permissions default closed!
    prod_wf = next(p for p in current_snapshot(store).products if p.id == "wang_xinghang")
    assert {b.purpose for b in prod_wf.bindings} == {"work", "shared_assets"}
    assert prod_wf.ai_allowed is False and prod_wf.publish_allowed is False

    # 5. Scoped authorize + AI apply + undo!
    rev_now = store.load()[1]
    auth_res = runner.invoke(cli_app, ["authorize", "--products", "wang_xinghang", "--allow-ai", "--revision", rev_now, "--json"])
    assert auth_res.exit_code == 0, auth_res.output
    rev_auth = json.loads(auth_res.output)["revision"]
    patch_path = tmp_path / "ai_patch.json"
    patch_path.write_text(json.dumps({
        "ops": [{"op": "remember_fact", "product_id": "wang_xinghang", "fact": "授权后写入的背景"}],
    }, ensure_ascii=False), encoding="utf-8")
    apply_res = runner.invoke(cli_app, [
        "apply", str(patch_path), "--ai", "--scope-products", "wang_xinghang", "--scope-ops", "remember_fact",
        "--revision", rev_auth, "--json",
    ])
    assert apply_res.exit_code == 0, apply_res.output
    rev_applied = json.loads(apply_res.output)["revision"]
    assert "授权后写入的背景" in next(p for p in current_snapshot(store).products if p.id == "wang_xinghang").background

    # Undo AI patch, undo authorize, undo admit-guide -> back to guide_readonly!
    for _ in range(3):
        u_rev = store.load()[1]
        u = runner.invoke(cli_app, ["undo", "--revision", u_rev, "--json"])
        assert u.exit_code == 0, u.output
    assert all(p.id != "wang_xinghang" for p in current_snapshot(store).products)
    c_restored = json.loads(runner.invoke(cli_app, ["categories", "partner", "--json"]).output)
    wang_restored = next(c for c in c_restored["categories"] if c["name"] == "林工")
    assert wang_restored["items"][0]["id"] == "guide:wang_xinghang" and wang_restored["items"][0]["source"] == "guide_readonly"

    # 6. Trusted local bind / unbind + browse partners search & no binding.role domain impersonation.
    rev_b = store.load()[1]
    b_res = runner.invoke(cli_app, ["bind", "p_existing", "project:wang_shared", "--purpose", "shared_assets", "--ai", "--revision", rev_b, "--json"])
    assert b_res.exit_code == 0, b_res.output
    snap_b = current_snapshot(store)
    assert browse(snap_b, Browse(query={"q": "北岸"}))["ids"] == ["p_existing"]
    assert browse(snap_b, Browse(query={"domain": "misc"}))["ids"] == []  # binding.role does NOT impersonate domain!
    bid = next(p for p in snap_b.products if p.id == "p_existing").bindings[0].binding_id
    unbind = runner.invoke(cli_app, ["unbind", "p_existing", bid, "--ai", "--revision", snap_b.revision, "--json"])
    assert unbind.exit_code == 0, unbind.output
    assert (shared_dir / "info.txt").read_text() == "hello"


def test_two_channel_relations_discovery_accept_dismiss_and_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proj = _make_store(tmp_path, monkeypatch)
    shared = proj / "xinghang_assets"
    shared.mkdir()
    (shared / "ref.txt").write_text("ref")

    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "xinghang_v1", "name": "Xinghang v1", "allow_ai": True,
            "subject": "星航实物", "partners": ["林工"], "domains": ["建模"],
            "bindings": [{"binding_id": "b1", "path": "project:xinghang_assets", "purpose": "shared_assets"}],
        }},
        {"op": "upsert_product", "product": {
            "id": "xinghang_v2", "name": "Xinghang v2", "allow_ai": True,
            "domains": ["建模"],
            "bindings": [{"binding_id": "b2", "path": "project:xinghang_assets", "purpose": "shared_assets"}],
        }},
        {"op": "upsert_product", "product": {
            "id": "xinghang_photo", "name": "星航实物摄影", "allow_ai": True,
            "subject": "星航实物", "domains": ["摄影"],
            "background": ["这组照片拍的就是 Xinghang v1 实物"],
        }},
        {"op": "upsert_product", "product": {
            "id": "other_photo", "name": "河南摄影", "allow_ai": True,
            "domains": ["摄影"], "partners": ["林工"],
        }},
        {"op": "upsert_product", "product": {
            "id": "org_photo", "name": "摄影集群", "role": "organizer", "allow_ai": True,
            "member_ids": ["xinghang_photo", "other_photo"],
        }},
    ]}, expected_revision=rev)

    snap = current_snapshot(store)
    # Channel 1: deterministic relations + multi-cluster + partner + subject + domain!
    rel_photo = product_relations(snap, "xinghang_photo")
    assert [r["id"] for r in rel_photo["facets"]["subject"]] == ["xinghang_v1"]
    assert [r["id"] for r in rel_photo["facets"]["cluster"]] == ["other_photo"]
    assert [r["id"] for r in rel_photo["facets"]["domain"]] == ["other_photo"]
    rel_other = product_relations(snap, "other_photo")
    assert [r["id"] for r in rel_other["facets"]["partner"]] == ["xinghang_v1"]

    # Channel 2: on-demand discovery finds version evolution (xinghang_v2 -> xinghang_v1) and confirmed mention!
    cands = discover_relation_candidates(snap, roots={"project": proj})
    assert any(c["source_id"] == "xinghang_v2" and c["target_id"] == "xinghang_v1" and c["relation_type"] == "evolved_from" for c in cands)
    assert any({c["source_id"], c["target_id"]} == {"xinghang_photo", "xinghang_v1"} and c["relation_type"] == "companion_of" for c in cands)

    # Persist candidates -> accept evolved_from -> dismiss companion_of -> re-discover must NOT re-emit dismissed!
    evo = next(c for c in cands if c["relation_type"] == "evolved_from")
    comp = next(c for c in cands if {c["source_id"], c["target_id"]} == {"xinghang_photo", "xinghang_v1"})
    rev = store.load()[1]
    store.apply_patch({"actor": "ai", "ops": [
        {"op": "propose_relation_candidate", "candidate": evo},
        {"op": "propose_relation_candidate", "candidate": comp},
    ]}, expected_revision=rev)
    rev = store.load()[1]
    store.apply_patch({"actor": "ai", "ops": [
        {"op": "accept_relation_candidate", "candidate_id": evo["id"]},
        {"op": "dismiss_relation_candidate", "candidate_id": comp["id"], "reason": "仅通过 subject 关联即可"},
    ]}, expected_revision=rev)

    snap2 = current_snapshot(store)
    assert any(r.source_id == "xinghang_v2" and r.target_id == "xinghang_v1" and r.type == RelationType.EVOLVED_FROM for r in snap2.relations)
    assert not any(c.id in (evo["id"], comp["id"]) for c in snap2.relation_candidates)
    cands2 = discover_relation_candidates(snap2, roots={"project": proj})
    assert not any({c["source_id"], c["target_id"]} == {"xinghang_photo", "xinghang_v1"} and c["relation_type"] == "companion_of" for c in cands2)

    # User correction: exclude formal relation removes edge and persists exclusion, undo restores!
    rev = store.load()[1]
    ch_exc = store.apply_patch({"actor": "ai", "ops": [
        {"op": "exclude_relation", "exclusion": {
            "source_id": "xinghang_v2", "target_id": "xinghang_v1", "relation_type": "evolved_from", "reason": "并非演进关系",
        }},
    ]}, expected_revision=rev)
    assert not any(r.source_id == "xinghang_v2" and r.target_id == "xinghang_v1" for r in current_snapshot(store).relations)
    store.undo(ch_exc.undo_id, expected_revision=ch_exc.revision)
    assert any(r.source_id == "xinghang_v2" and r.target_id == "xinghang_v1" for r in current_snapshot(store).relations)


def test_binding_cache_preservation_and_custom_dir_c2_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proj = _make_store(tmp_path, monkeypatch)
    d1 = proj / "work_a"
    d2 = proj / "shared_b"
    d1.mkdir()
    d2.mkdir()
    (d1 / "main.py").write_text("print(1)")
    (d1 / "PROGRESS.md").write_text("summary: work_a ok")
    (d2 / "asset.txt").write_text("shared asset")

    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "p1", "name": "P1",
            "bindings": [{"binding_id": "b1", "path": "project:work_a", "purpose": "work"}],
        }},
    ]}, expected_revision=rev)
    scan_workspace(store)
    before = next(p for p in current_snapshot(store).products if p.id == "p1")
    assert any(rf.binding_id == "b1" for rf in before.recent_files)
    assert before.binding_disk_bytes.get("b1", 0) > 0

    # Add 2nd binding -> retained b1 recent_files, memory_docs, binding_disk_bytes MUST stay intact!
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "add_binding", "product_id": "p1", "binding": {
            "binding_id": "b2", "path": "project:shared_b", "purpose": "shared_assets",
        }},
    ]}, expected_revision=rev)
    after_add = next(p for p in current_snapshot(store).products if p.id == "p1")
    assert any(rf.binding_id == "b1" for rf in after_add.recent_files)
    assert after_add.binding_disk_bytes.get("b1") == before.binding_disk_bytes["b1"]
    assert after_add.memory_docs

    # Scan both, then remove b2 -> b2 files/bytes MUST vanish while b1 stays intact!
    scan_workspace(store)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "remove_binding", "product_id": "p1", "binding_id": "b2"},
    ]}, expected_revision=rev)
    after_rem = next(p for p in current_snapshot(store).products if p.id == "p1")
    assert all(rf.binding_id == "b1" for rf in after_rem.recent_files)
    assert "b2" not in after_rem.binding_disk_bytes and "b1" in after_rem.binding_disk_bytes

    # Custom ATLAS_DATA_DIR with ATLAS_WEB_DIST redirects /, /workbench/ -> /workbench-c2/
    fake_dist = tmp_path / "clean_dist"
    (fake_dist / "workbench-c2").mkdir(parents=True)
    (fake_dist / "workbench-c2" / "index.html").write_text("<html>c2</html>", encoding="utf-8")
    monkeypatch.setenv("ATLAS_WEB_DIST", str(fake_dist))
    client = TestClient(create_app(store))
    for path in ("/", "/workbench", "/workbench/", "/workbench/index.html"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code in (302, 307) and r.headers["location"] == "/workbench-c2/"


def test_match_project_guide_only_matches_primary_project_paths(tmp_path: Path, monkeypatch):
    """Non-primary guide paths (待核关联 / 关联工程 / 共用素材) must NOT swallow readonly guide cards."""
    store, proj_root = _make_store(tmp_path, monkeypatch)
    roots = {"project": proj_root}
    photo_dir = proj_root / "xinghang_photo"
    photo_dir.mkdir()
    (photo_dir / "shot.jpg").write_bytes(b"img")
    out_of_root = tmp_path / "wang" / "xinghang_outsource"
    out_of_root.mkdir(parents=True)

    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "photo_xinghang", "name": "星航打印件",
            "bindings": [{"binding_id": "b-pf", "path": "project:xinghang_photo", "purpose": "work"}],
        }},
    ]}, expected_revision=rev)

    guide = {
        "folders": {
            "k_work": str(out_of_root),
            "k_pending": str(photo_dir),
        },
        "projects": [
            {
                "id": "g_xinghang",
                "title": "星航外包",
                "refs": [],
                "domains": ["建模"],
                "partnerLabel": "林工",
                "paths": [
                    ["项目目录", "k_work", "外包_星航"],
                    ["待核关联", "k_pending", "同名拍摄 · 归属待核"],
                ],
            },
        ],
    }
    snap = current_snapshot(store)
    proj = match_project_guide(snap, guide, roots=roots)
    # Must remain a readonly card and must NOT project partner/domain onto photo_xinghang!
    assert any(e["guide_id"] == "g_xinghang" for e in proj["readonly_entries"])
    assert "photo_xinghang" not in proj["registered_hints"]

    # Once a registered product binds the primary path (after root is added), it deduplicates cleanly!
    roots_with_wang = {**roots, "wang": tmp_path / "wang"}
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {
            "id": "xinghang_formal", "name": "星航外包",
            "bindings": [{"binding_id": "b-fw", "path": "project:xinghang_photo", "purpose": "shared_assets"}],
        }},
    ]}, expected_revision=rev)
    # Shared_assets binding still does NOT swallow g_xinghang
    proj2 = match_project_guide(current_snapshot(store), guide, roots=roots_with_wang)
    assert any(e["guide_id"] == "g_xinghang" for e in proj2["readonly_entries"])

