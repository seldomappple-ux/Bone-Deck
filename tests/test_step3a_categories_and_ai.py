"""Step 3A backend & AI tests: multi-partners, sparse category rules, rename, organizer attach,
part_of inheritance, backend guide matching, privacy boundaries, and AI read-back verification."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas import assistant
from atlas.api import create_app
from atlas.catalog import current_snapshot
from atlas.store import AtlasStore
from atlas.sync import build_publish_bundle
from atlas.workbench import category_members, inherited_partners, list_categories, match_project_guide, partners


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


def _headers(client: TestClient) -> dict[str, str]:
    return {"x-atlas-token": client.get("/api/meta").json()["write_token"]}


def test_partners_legacy_fallback_and_explicit_clear_no_resurrection(tmp_path: Path):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "p1", "name": "旧项目", "client": "林工", "organization": "工作室"}},
        {"op": "upsert_product", "product": {"id": "p2", "name": "多方项目"}},
    ]}, expected_revision=rev)

    snap = current_snapshot(store)
    p1 = next(p for p in snap.products if p.id == "p1")
    # Before explicit edit, falls back to client + organization.
    assert p1.partners is None
    assert partners(p1) == ["林工", "工作室"]

    # Assign a partner preserves existing legacy partners on first edit.
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "assign_partner", "name": "北岸", "product_ids": ["p1"]},
    ]}, expected_revision=rev)
    p1 = next(p for p in current_snapshot(store).products if p.id == "p1")
    assert p1.partners == ["林工", "工作室", "北岸"]

    # Explicitly clear partners -> must NOT fall back to legacy client/organization or guide hints!
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "update_product", "product_id": "p1", "changes": {"partners": []}},
        {"op": "update_product", "product_id": "p1", "changes": {"domains": []}},
    ]}, expected_revision=rev)
    snap = current_snapshot(store)
    p1 = next(p for p in snap.products if p.id == "p1")
    assert p1.partners == []
    assert p1.domains_cleared is True
    assert partners(p1) == []

    guide = {"projects": [{"id": "g1", "refs": ["p1"], "domains": ["摄影"], "partnerLabel": "林工"}]}
    proj = match_project_guide(snap, guide)
    assert proj["registered_hints"]["p1"]["domains"] == []
    assert proj["registered_hints"]["p1"]["partners"] == []


def test_category_pin_hide_dual_layouts_rename_and_organizer_attach(tmp_path: Path):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        # Existing work product with the SAME name "林工" — must NEVER be auto-bound as category organizer!
        {"op": "upsert_product", "product": {"id": "wang_work", "name": "林工"}},
        {"op": "upsert_product", "product": {"id": "xinghang", "name": "星航", "partners": ["北岸"]}},
        {"op": "upsert_product", "product": {"id": "shell", "name": "外壳", "partners": ["林工"]}},
        {"op": "upsert_product", "product": {"id": "other", "name": "其他", "partners": ["林工"]}},
        {"op": "add_partner", "name": "空合作方"},
    ]}, expected_revision=rev)

    # Pin xinghang (display-only, formal partners stays ["北岸"]) and hide other (manual exclude).
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "pin_category_member", "category_kind": "partner", "name": "林工", "product_ids": ["xinghang"]},
        {"op": "hide_category_member", "category_kind": "partner", "name": "林工", "product_ids": ["other"]},
        {"op": "set_layout", "layout": {"space_id": "card:partner:林工", "product_id": "shell", "section": "cols:4", "x": 0, "y": 0, "width": 1, "height": 1}},
        {"op": "set_layout", "layout": {"space_id": "partner:林工", "product_id": "shell", "section": "cols:8", "x": 2, "y": 1, "width": 3, "height": 2}},
        {"op": "set_layout", "layout": {"space_id": "all:partner", "product_id": "partner:林工", "section": "cols:8", "x": 0, "y": 0, "width": 2, "height": 2}},
    ]}, expected_revision=rev)

    snap = current_snapshot(store)
    cat = category_members(snap, "partner", "林工")
    # Shared member list: pinned xinghang + formal shell (other is hidden!).
    assert cat["member_ids"] == ["xinghang", "shell"]
    # Formal partner of xinghang was NOT modified by display pin!
    xinghang = next(p for p in snap.products if p.id == "xinghang")
    assert xinghang.partners == ["北岸"]
    # Dual-entry layouts are completely independent.
    assert cat["card_layouts"][0]["width"] == 1 and cat["desktop_layouts"][0]["width"] == 3

    # Hide xinghang removes it from pin (mutually exclusive!) and cleans category layouts.
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "hide_category_member", "category_kind": "partner", "name": "林工", "product_ids": ["xinghang"]},
    ]}, expected_revision=rev)
    rule = next(r for r in store.load()[0].category_rules if r.kind == "partner" and r.name == "林工")
    assert "xinghang" not in rule.pin and "xinghang" in rule.hide

    # Attach category organizer on demand -> creates brand-new organizer, NOT wang_work!
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "attach_category_organizer", "category_kind": "partner", "name": "林工"},
    ]}, expected_revision=rev)
    cfg, rev = store.load()
    rule = next(r for r in cfg.category_rules if r.kind == "partner" and r.name == "林工")
    org_id = rule.organizer_id
    assert org_id is not None and org_id != "wang_work"
    org = next(p for p in cfg.products if p.id == org_id)
    assert org.role == "organizer"
    store.apply_patch({"ops": [{"op": "set_note", "product_id": org_id, "note": "林工合作记录"}]}, expected_revision=rev)

    # Rename conflict with existing name ("北岸") is rejected without silent merge.
    rev = store.load()[1]
    with pytest.raises(ValueError, match="已存在"):
        store.apply_patch({"ops": [
            {"op": "rename_category", "category_kind": "partner", "name": "林工", "new_name": "北岸"},
        ]}, expected_revision=rev)

    # Atomic rename to "王工" updates partner_names, products, CategoryRule (keeping organizer_id), and all 3 layout spaces.
    store.apply_patch({"ops": [
        {"op": "rename_category", "category_kind": "partner", "name": "林工", "new_name": "王工"},
    ]}, expected_revision=rev)
    snap = current_snapshot(store)
    cat_new = category_members(snap, "partner", "王工")
    assert cat_new["organizer_id"] == org_id
    assert cat_new["member_ids"] == ["shell"]
    assert cat_new["card_layouts"][0]["space_id"] == "card:partner:王工"
    assert cat_new["desktop_layouts"][0]["space_id"] == "partner:王工"
    assert any(l.space_id == "all:partner" and l.product_id == "partner:王工" for l in snap.layouts)

    # Deleting category does NOT delete the attached organizer record or its note!
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "delete_partner", "name": "王工"},
    ]}, expected_revision=rev)
    snap = current_snapshot(store)
    org_after = next(p for p in snap.products if p.id == org_id)
    assert org_after.note == "林工合作记录"


def test_part_of_partner_inheritance_and_display_cluster_non_inheritance(tmp_path: Path):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "winder", "name": "绕线器", "partners": ["林工"]}},
        {"op": "upsert_product", "product": {"id": "shell", "name": "外壳建模"}},
        {"op": "upsert_product", "product": {"id": "disp_group", "name": "展示集群", "role": "organizer", "partners": ["展示方"], "member_ids": ["shell"]}},
        {"op": "add_relation", "relation": {"source_id": "shell", "target_id": "winder", "type": "part_of"}},
    ]}, expected_revision=rev)

    snap = current_snapshot(store)
    inh = inherited_partners(snap, "shell")
    # Only formal part_of ("林工" from winder) is inherited; display cluster ("展示方") is NOT!
    assert len(inh) == 1
    assert inh[0]["partner"] == "林工"
    assert inh[0]["source_id"] == "winder"
    assert inh[0]["path"] == ["shell", "winder"]
    # Child's own formal partners was NEVER mutated/copied.
    shell = next(p for p in snap.products if p.id == "shell")
    assert shell.partners is None and partners(shell) == []

    # Category view for "林工" includes shell via inherited source, while "展示方" does NOT inherit shell.
    wang = category_members(snap, "partner", "林工")
    assert any(row["id"] == "shell" and row["source"] == "inherited" for row in wang["items"])
    disp = category_members(snap, "partner", "展示方")
    assert all(row["id"] != "shell" for row in disp["items"])


def test_ai_loop_space_context_locking_verification_undo_and_guide_privacy(tmp_path: Path, monkeypatch):
    store = _init_v2(tmp_path)
    rev = store.load()[1]
    store.apply_patch({"ops": [
        {"op": "upsert_product", "product": {"id": "winder", "name": "绕线器", "allow_ai": True, "allow_publish": True}},
        {"op": "upsert_product", "product": {"id": "other", "name": "其他项目", "allow_ai": True, "allow_publish": True}},
        {"op": "upsert_product", "product": {"id": "secret", "name": "机密项目", "allow_ai": False, "allow_publish": False}},
        {"op": "set_note", "product_id": "winder", "note": "手写笔记不可覆盖"},
        {"op": "add_to_desktop", "view_id": "home", "product_ids": ["winder", "other", "secret"]},
    ]}, expected_revision=rev)
    # Write a private project-guide.json that MUST NEVER leak to AI or public bundle!
    (store.data_dir / "project-guide.json").write_text(json.dumps({
        "folders": {"priv": "D:\\Private\\SecretFolder"},
        "projects": [{"id": "g1", "title": "私有索引秘密条目", "refs": [], "domains": ["摄影"], "partnerLabel": "林工"}],
    }), encoding="utf-8")

    app = create_app(store)
    client = TestClient(app)
    hdrs = _headers(client)

    # Verify /api/categories/partner exposes read-only guide card locally.
    cats = client.get("/api/categories/partner").json()
    wang_cat = next(c for c in cats["categories"] if c["name"] == "林工")
    assert wang_cat["items"][0]["id"] == "guide:g1" and wang_cat["items"][0]["readonly"] is True

    # Verify public publish bundle NEVER leaks private guide or secret project.
    build_publish_bundle(store)
    pub_raw = (store.dist_web_dir / "data" / "snapshot.json").read_text(encoding="utf-8")
    assert "私有索引秘密条目" not in pub_raw and "机密项目" not in pub_raw

    # Configure mock AI (workspace_access=False -> only allow_ai=True visible, never secret or guide!).
    client.put("/api/settings/ai", headers=hdrs, json={"endpoint": "http://127.0.0.1/mock", "model": "mock"})
    seen_payloads: list[dict] = []

    def mock_ask(provider, payload):
        seen_payloads.append(payload)
        msg = payload["message"]
        if "交付两套" in msg:
            return assistant.Plan(answer="记下交付两套", ops=[
                {"op": "remember_fact", "product_id": "winder", "fact": "交付两套"},
            ])
        if "改成三套" in msg:
            return assistant.Plan(answer="更正为三套", ops=[
                {"op": "remember_fact", "product_id": "winder", "previous_fact": "交付两套", "fact": "交付三套"},
            ])
        if "放到林工" in msg:
            return assistant.Plan(answer="仅展示放入林工分类", ops=[
                {"op": "pin_category_member", "category_kind": "partner", "name": "林工", "product_ids": ["winder"]},
            ])
        item = next(p for p in payload["context"] if p["id"] == "winder")
        return assistant.Plan(answer="背景：" + "|".join(item.get("background", [])))

    monkeypatch.setattr(assistant, "_ask", mock_ask)

    # 1) Append fact with active_space_id -> preview -> confirm -> verified read-back!
    rev = store.load()[1]
    p1 = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "给绕线器记一条，交付两套", "active_product_id": "winder", "active_space_id": "partner:林工",
        "include_all_allowed": True, "expected_revision": rev,
    }).json()
    assert p1["locked_target_ids"] == ["winder"]
    assert seen_payloads[-1]["active_space_id"] == "partner:林工"
    assert "私有索引秘密条目" not in json.dumps(seen_payloads[-1], ensure_ascii=False)
    assert "secret" not in json.dumps(seen_payloads[-1], ensure_ascii=False)

    c1 = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "给绕线器记一条，交付两套", "active_product_id": "winder", "active_space_id": "partner:林工",
        "include_all_allowed": True, "expected_revision": rev, "preview_id": p1["preview_id"], "apply": True,
    }).json()
    assert c1["verification"]["verified"] is True and c1["verification"]["status"] == "verified"

    # 2) Edit fact ("交付两套" -> "交付三套")
    rev = store.load()[1]
    p2 = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "把刚才的两套改成三套", "active_product_id": "winder",
        "include_all_allowed": True, "expected_revision": rev,
    }).json()
    c2 = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "把刚才的两套改成三套", "active_product_id": "winder",
        "include_all_allowed": True, "expected_revision": rev, "preview_id": p2["preview_id"], "apply": True,
    }).json()
    assert c2["verification"]["verified"] is True

    # 3) New conversation recalls "交付三套"; manual note & other product untouched.
    recall = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "绕线器情况", "active_product_id": "winder", "include_all_allowed": True,
    }).json()
    assert recall["answer"] == "背景：交付三套"
    snap = current_snapshot(store)
    assert next(p for p in snap.products if p.id == "winder").note == "手写笔记不可覆盖"
    assert next(p for p in snap.products if p.id == "other").background == []

    # 4) Display-only pin does NOT alter formal partners.
    rev = store.load()[1]
    p3 = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "把绕线器放到林工", "active_product_id": "winder",
        "include_all_allowed": True, "expected_revision": rev,
    }).json()
    c3 = client.post("/api/ai/chat", headers=hdrs, json={
        "message": "把绕线器放到林工", "active_product_id": "winder",
        "include_all_allowed": True, "expected_revision": rev, "preview_id": p3["preview_id"], "apply": True,
    }).json()
    assert c3["verification"]["verified"] is True
    assert partners(next(p for p in current_snapshot(store).products if p.id == "winder")) == []

    # 5) Undo restores prior state cleanly; simulated read-back mismatch reports needs_review.
    rev = store.load()[1]
    u = client.post("/api/undo", headers=hdrs, json={"expected_revision": rev})
    assert u.status_code == 200
    assert store.load()[0].category_rules == []

    fake_snap = current_snapshot(store)
    bad = assistant._verify_applied_ops(fake_snap, [assistant.PatchOp(op="remember_fact", product_id="winder", fact="不存在的事实")], fake_snap.revision)
    assert bad["verified"] is False and bad["status"] == "needs_review" and bad["mismatches"]
