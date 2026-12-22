"""Backend hardening tests: canonical-path privacy isolation, fail-closed AI verification,
mixed new/legacy cache deduplication, and final v2 invariant regressions."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path

import pytest

from atlas import assistant
from atlas.catalog import current_snapshot
from atlas.constants import RelationType
from atlas.models import (
    Binding,
    Cluster,
    PatchDocument,
    PatchOp,
    Payment,
    Product,
    ProductSnapshot,
    RecentFile,
    Relation,
    View,
)
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore, ConflictError, _root_aliases
from atlas.sync import _public_files
from atlas.workbench import (
    Browse,
    browse,
    deduplicated_overview,
    deduplicated_recent_files,
    inherited_partners,
)


def _make_v2_store(tmp_path: Path, roots: dict[str, Path]) -> AtlasStore:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "atlas.yaml").write_text(
        "schema_version: 2\nviews:\n  - id: home\n    name: Tab一\n    desktop_ids: []\nproducts: []\nlayouts: []\n",
        encoding="utf-8",
    )
    return AtlasStore(data_dir, roots=roots)


def test_shared_dir_privacy_isolation_across_nested_root_aliases(tmp_path: Path) -> None:
    """Restricted directory bound via one scan-root alias must block AI and public publish via any other alias."""
    parent_root = tmp_path / "workspace"
    child_root = parent_root / "sub"
    shared_dir = child_root / "shared"
    inner_dir = shared_dir / "inner"
    clean_dir = child_root / "clean"
    ignored_dir = child_root / "ignored_dir"
    for d in (shared_dir, inner_dir, clean_dir, ignored_dir):
        d.mkdir(parents=True, exist_ok=True)
        (d / "sample.txt").write_text("data", encoding="utf-8")

    roots = {"parent": parent_root, "child": child_root}
    store = _make_v2_store(tmp_path, roots)
    rev = store.load()[1]
    store.apply_patch(
        PatchDocument(ops=[
            PatchOp(op="upsert_product", product=Product(
                id="secret_prod", name="Secret", allow_ai=False, allow_publish=False,
                bindings=[Binding(binding_id="b-sec", path="parent:sub/shared", purpose="shared_assets")],
            )),
            PatchOp(op="upsert_product", product=Product(
                id="alias_same", name="AliasSame", allow_ai=True, allow_publish=True,
                bindings=[Binding(binding_id="b-same", path="child:shared", purpose="shared_assets")],
            )),
            PatchOp(op="upsert_product", product=Product(
                id="alias_inner", name="AliasInner", allow_ai=True, allow_publish=True,
                bindings=[Binding(binding_id="b-inner", path="child:shared/inner", purpose="shared_assets")],
            )),
            PatchOp(op="upsert_product", product=Product(
                id="clean_prod", name="Clean", allow_ai=True, allow_publish=True,
                bindings=[
                    Binding(binding_id="b-clean", path="child:clean", purpose="work"),
                    Binding(binding_id="b-ign", path="child:ignored_dir", purpose="reference"),
                ],
            )),
            PatchOp(op="ignore_path", path="parent:sub/ignored_dir"),
        ]),
        expected_revision=rev,
    )
    scan_workspace(store)

    # 1. AI context filtering (workspace_access=False) must exclude secret_prod, alias_same, alias_inner.
    assistant.settings(store, assistant.Settings(
        endpoint="http://127.0.0.1:11434/v1", model="mock", workspace_access=False,
    ))
    prepared, early = assistant._prepare_chat(
        store, assistant.Chat(message="list projects", include_all_allowed=True),
    )
    assert early is None and prepared is not None
    context_ids = {row["id"] for row in prepared[3]}
    assert context_ids == {"clean_prod"}

    # 2. Public publish filtering must exclude secret_prod, alias_same, alias_inner, and strip alias-ignored binding.
    config, _ = store.load()
    snap = current_snapshot(store)
    files, _ = _public_files(store, snap, config, _root_aliases(config, store.roots))
    pub_snap = json.loads(files["snapshot.json"].decode("utf-8"))
    pub_ids = {p["id"] for p in pub_snap["products"]}
    assert pub_ids == {"clean_prod"}
    clean_bindings = [b["binding_id"] for b in pub_snap["products"][0]["bindings"]]
    assert clean_bindings == ["b-clean"]


def test_verify_applied_ops_fail_closed_and_full_coverage(tmp_path: Path) -> None:
    """Unchanged/unapplied ops and unsupported ops must never return verified=True."""
    store = _make_v2_store(tmp_path, {"proj": tmp_path / "proj"})
    rev = store.load()[1]
    store.apply_patch(
        PatchDocument(ops=[
            PatchOp(op="upsert_product", product=Product(id="p1", name="Alpha", allow_ai=True)),
            PatchOp(op="upsert_product", product=Product(id="p2", name="Beta", allow_ai=True)),
            PatchOp(op="add_to_desktop", view_id="home", product_ids=["p1", "p2"]),
        ]),
        expected_revision=rev,
    )
    stale_snap = current_snapshot(store)

    # Specifically reported gaps: rename_desktop, add_domain, add_relation must FAIL when not applied!
    for op in (
        PatchOp(op="rename_desktop", view_id="home", name="新桌面"),
        PatchOp(op="add_domain", name="机械"),
        PatchOp(op="add_relation", relation=Relation(source_id="p1", target_id="p2", type=RelationType.PART_OF)),
        PatchOp(op="create_desktop", view_id="tab2", name="Tab二", product_ids=["p1"]),
        PatchOp(op="delete_desktop", view_id="home"),
        PatchOp(op="add_partner", name="北岸"),
        PatchOp(op="add_tags", product_id="p1", tags=["urgent"]),
        PatchOp(op="set_cover", product_id="p1", cover="thumbs/abc.webp"),
        PatchOp(op="upsert_cluster", cluster=Cluster(id="c1", name="C1")),
        PatchOp(op="attach_category_organizer", category_kind="domain", name="机械"),
    ):
        ver = assistant._verify_applied_ops(stale_snap, [op], stale_snap.revision)
        assert ver["verified"] is False, f"{op.op} should fail verification on stale snapshot"
        assert ver["status"] == "needs_review"
        assert ver["mismatches"]

    # Unsupported op must fail closed.
    unsupported = PatchOp(op="delete_product", product_id="p1")
    ver_unsup = assistant._verify_applied_ops(stale_snap, [unsupported], stale_snap.revision)
    assert ver_unsup["verified"] is False
    assert ver_unsup["status"] == "needs_review"
    assert any("unsupported_verification:delete_product" in m for m in ver_unsup["mismatches"])

    # Now actually apply rename_desktop, add_domain, add_relation and verify they PASS.
    ops_to_apply = [
        PatchOp(op="rename_desktop", view_id="home", name="新桌面"),
        PatchOp(op="add_domain", name="机械"),
        PatchOp(op="add_relation", relation=Relation(source_id="p1", target_id="p2", type=RelationType.PART_OF)),
    ]
    change = store.apply_patch(
        PatchDocument(actor="ai", ops=ops_to_apply),
        expected_revision=stale_snap.revision,
    )
    fresh_snap = current_snapshot(store)
    ver_ok = assistant._verify_applied_ops(fresh_snap, ops_to_apply, change.revision)
    assert ver_ok["verified"] is True
    assert ver_ok["status"] == "verified"
    assert ver_ok["mismatches"] == []


def test_mixed_new_and_legacy_cache_disk_bytes_dedup(tmp_path: Path) -> None:
    """Mixing a product with binding_disk_bytes and a legacy product with only disk_bytes must not double count."""
    parent_root = tmp_path / "workspace"
    child_root = parent_root / "sub"
    shared_dir = child_root / "shared"
    only_b_dir = child_root / "only_b"
    shared_dir.mkdir(parents=True)
    only_b_dir.mkdir(parents=True)
    roots = {"parent": parent_root, "child": child_root}

    new_prod = ProductSnapshot(
        id="p_new", name="NewCache",
        bindings=[Binding(binding_id="b-new", path="parent:sub/shared")],
        disk_bytes=1000,
        binding_disk_bytes={"b-new": 1000},
        binding_resolved_paths={"b-new": str(shared_dir.resolve())},
    )
    legacy_same = ProductSnapshot(
        id="p_old", name="LegacyCache",
        bindings=[Binding(binding_id="b-old", path="child:shared")],
        disk_bytes=1000,
        binding_disk_bytes={},
        binding_resolved_paths={},
    )

    # Order independent: [new, legacy] and [legacy, new] must both report 1000 bytes.
    ov1 = deduplicated_overview([new_prod, legacy_same], roots=roots)
    ov2 = deduplicated_overview([legacy_same, new_prod], roots=roots)
    assert ov1["disk_bytes"] == 1000
    assert ov2["disk_bytes"] == 1000
    assert ov1["shared_directories"] == 1

    # Legacy product binding shared (1000B) + private dir (600B) with combined disk_bytes=1600.
    legacy_plus = ProductSnapshot(
        id="p_old_plus", name="LegacyPlus",
        bindings=[
            Binding(binding_id="b-old-s", path="child:shared"),
            Binding(binding_id="b-old-p", path="child:only_b"),
        ],
        disk_bytes=1600,
        binding_disk_bytes={},
        binding_resolved_paths={},
    )
    ov3 = deduplicated_overview([new_prod, legacy_plus], roots=roots)
    ov4 = deduplicated_overview([legacy_plus, new_prod], roots=roots)
    assert ov3["disk_bytes"] == 1600 and ov3["partial_stats"] is True
    assert ov4["disk_bytes"] == 1600 and ov4["partial_stats"] is True


def test_final_backend_invariants_regression(tmp_path: Path) -> None:
    """Regression check for composition/derivation/display independence, empty container retention,
    atomic rollback/undo/409, shared dir unbind/recent/payments, and AI fact lifecycle."""
    root = tmp_path / "proj"
    shared = root / "shared"
    shared.mkdir(parents=True)
    (shared / "spec.txt").write_bytes(b"x" * 2048)

    store = _make_v2_store(tmp_path, {"proj": root})
    rev = store.load()[1]
    store.apply_patch(
        PatchDocument(ops=[
            PatchOp(op="upsert_product", product=Product(
                id="parent_w", name="ParentWork", partners=["总包方"], allow_ai=True,
                bindings=[Binding(binding_id="b1", path="proj:shared", purpose="shared_assets")],
                payments=[Payment(id="pay-shared", kind="received", amount_minor=50000, party="总包方")],
            )),
            PatchOp(op="upsert_product", product=Product(
                id="child_w", name="ChildWork", allow_ai=True,
                bindings=[Binding(binding_id="b2", path="proj:shared", purpose="shared_assets")],
                payments=[
                    Payment(id="pay-shared", kind="received", amount_minor=50000, party="总包方"),
                    Payment(kind="received", amount_minor=50000, party="独立尾款"),
                ],
            )),
            PatchOp(op="upsert_product", product=Product(
                id="org_box", name="整理箱", role="organizer", member_ids=["child_w"], allow_ai=True,
                background=["箱子背景"],
            )),
            PatchOp(op="add_relation", relation=Relation(source_id="child_w", target_id="parent_w", type=RelationType.PART_OF)),
            PatchOp(op="add_relation", relation=Relation(source_id="child_w", target_id="org_box", type=RelationType.EVOLVED_FROM)),
            PatchOp(op="set_note", product_id="org_box", note="重要手写笔记"),
        ]),
        expected_revision=rev,
    )
    scan_workspace(store)
    snap = current_snapshot(store)

    # 1. Composition / derivation / display independence & inherited_partners only along part_of.
    inh = inherited_partners(snap, "child_w")
    assert [row["partner"] for row in inh] == ["总包方"]
    assert all(row["source_id"] == "parent_w" for row in inh)

    # 2. Shared dir recent files & payment ID dedup (same ID deduped, distinct same-amount kept).
    recent = deduplicated_recent_files([p for p in snap.products if p.id in ("parent_w", "child_w")], roots={"proj": root})
    assert len(recent) == 1
    b_res = browse(snap, Browse(), roots={"proj": root})
    assert b_res["overview"]["disk_bytes"] == 2048
    assert b_res["totals_minor"]["CNY"]["received"] == 100000  # 50000 (shared id) + 50000 (distinct)

    # 3. Emptying organizer retains role, note, background, and formal relations.
    rev = snap.revision
    store.apply_patch(PatchDocument(ops=[
        PatchOp(op="remove_member", container_id="org_box", product_id="child_w"),
    ]), expected_revision=rev)
    snap2 = current_snapshot(store)
    org = next(p for p in snap2.products if p.id == "org_box")
    assert org.role == "organizer" and org.member_ids == []
    assert org.note == "重要手写笔记" and org.background == ["箱子背景"]
    assert any(r.source_id == "child_w" and r.target_id == "org_box" and r.type == RelationType.EVOLVED_FROM for r in snap2.relations)

    # 4. Stale expected_revision -> ConflictError; failing batch rolls back atomically; undo restores.
    with pytest.raises(ConflictError):
        store.apply_patch(PatchDocument(ops=[PatchOp(op="add_domain", name="测试")]), expected_revision=rev)
    with pytest.raises(ValueError):
        store.apply_patch(PatchDocument(ops=[
            PatchOp(op="add_domain", name="不应落盘"),
            PatchOp(op="add_relation", relation=Relation(source_id="parent_w", target_id="parent_w", type=RelationType.PART_OF)),
        ]), expected_revision=snap2.revision)
    assert "不应落盘" not in store.load()[0].domain_names

    # 5. Unbinding shared directory from parent_w leaves child_w intact.
    parent_before = next(p for p in store.load()[0].products if p.id == "parent_w")
    ch_unbind = store.apply_patch(PatchDocument(ops=[
        PatchOp(op="upsert_product", product=parent_before.model_copy(update={"bindings": []})),
    ]), expected_revision=snap2.revision)
    cfg_after = store.load()[0]
    assert next(p for p in cfg_after.products if p.id == "parent_w").bindings == []
    assert len(next(p for p in cfg_after.products if p.id == "child_w").bindings) == 1
    store.undo(ch_unbind.undo_id, expected_revision=ch_unbind.revision)
    assert len(next(p for p in store.load()[0].products if p.id == "parent_w").bindings) == 1

    # 6. AI fact lifecycle: append -> correct -> forget -> verified at each step.
    for op in (
        PatchOp(op="remember_fact", product_id="child_w", fact="初始背景A"),
        PatchOp(op="remember_fact", product_id="child_w", previous_fact="初始背景A", fact="更正后背景B"),
        PatchOp(op="forget_fact", product_id="child_w", fact="更正后背景B"),
    ):
        cur_rev = store.load()[1]
        ch = store.apply_patch(PatchDocument(actor="ai", ops=[op]), expected_revision=cur_rev)
        ver = assistant._verify_applied_ops(current_snapshot(store), [op], ch.revision)
        assert ver["verified"] is True, f"Failed verification for {op}: {ver}"
    assert next(p for p in store.load()[0].products if p.id == "child_w").background == []
