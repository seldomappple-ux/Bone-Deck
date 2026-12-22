"""Tests for one-time v1->v2 migration script and full BONE_DECK_UPGRADE_CASE.json acceptance."""

import json
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "scripts"))

from migrate_v1_to_v2 import migrate_v1_to_v2
from atlas.catalog import current_snapshot
from atlas.store import AtlasStore


CASE_PATH = _ROOT / "docs" / "BONE_DECK_UPGRADE_CASE.json"


def _write_legacy_dir(base: Path, case: dict) -> Path:
    src = base / "legacy_src"
    src.mkdir(parents=True, exist_ok=True)
    yaml = YAML(typ="rt")
    with (src / "atlas.yaml").open("w", encoding="utf-8") as fh:
        yaml.dump(case["legacy_config"], fh)
    for rel, content in case.get("legacy_files", {}).items():
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return src


def _assert_checks(target: Path, store: AtlasStore, checks: dict, original_relations: list[dict]) -> None:
    # Always reload fresh from disk (simulating restart).
    reloaded = AtlasStore(target, roots=store.roots)
    cfg, _ = reloaded.load()
    snap = current_snapshot(reloaded)
    by_id = {p.id: p for p in cfg.products}
    views = {v.id: v for v in cfg.views}

    for key, expected in checks.items():
        if key.startswith("notes/"):
            assert (target / key).read_text(encoding="utf-8") == expected, f"Mismatch on {key}"
        elif key.startswith("tab:"):
            vid = key.removeprefix("tab:")
            assert views[vid].desktop_ids == expected, f"Mismatch on {key}: {views[vid].desktop_ids}"
        elif key.startswith("inside:"):
            cid = key.removeprefix("inside:")
            assert by_id[cid].member_ids == expected, f"Mismatch on {key}: {by_id[cid].member_ids}"
        elif key.endswith(".status"):
            pid = key.removesuffix(".status")
            assert by_id[pid].status == expected
        elif key.endswith(".role"):
            pid = key.removesuffix(".role")
            assert by_id[pid].role == expected
        elif key.endswith(".tile"):
            pid = key.removesuffix(".tile")
            actual = "container" if by_id[pid].member_ids else "ordinary"
            assert actual == expected
        elif key == "registered_ids":
            assert sorted(p.id for p in cfg.products if p.role == "work") == sorted(expected)
        elif key == "registered_count":
            assert sum(1 for p in cfg.products if p.role == "work") == expected
        elif key == "domains":
            assert cfg.domain_names == expected
        elif key == "layout_count" or key == "rect_count":
            assert len(cfg.layouts) == expected
        elif key == "publish_denied_at_least":
            for pid in expected:
                assert not by_id[pid].publish_allowed, f"{pid} should have publish denied"
        elif key == "formal_relations_unchanged":
            actual_rels = [r.model_dump(mode="json", exclude_none=True) for r in cfg.relations]
            assert actual_rels == original_relations
        elif key == "background_p":
            assert by_id["p"].background == expected
        elif key == "progress_p":
            assert by_id["p"].progress == expected
        elif key == "spaces_containing_p":
            spaces = [f"tab:{v.id}" for v in cfg.views if v.desktop_ids and "p" in v.desktop_ids]
            spaces += [f"inside:{p.id}" for p in cfg.products if "p" in p.member_ids]
            assert sorted(spaces) == sorted(expected)
        elif key.startswith("rect:"):
            # rect:<space_type>:<space_name>:<product_id>:<section_prefix>:<section_val>
            # e.g. rect:tab:second:p:cols:8 -> space_id="tab:second", product_id="p", section="cols:8"
            parts = key.split(":")
            space_id = f"{parts[1]}:{parts[2]}"
            pid = parts[3]
            section = f"{parts[4]}:{parts[5]}"
            match = [l for l in cfg.layouts if l.space_id == space_id and l.product_id == pid and l.section == section]
            assert len(match) == 1, f"Expected 1 layout for {key}, found {match}"
            l = match[0]
            assert [l.x, l.y, l.width, l.height] == expected
        else:
            raise AssertionError(f"Unhandled check key: {key}")
    # Also verify snapshot loads cleanly without errors.
    assert snap.schema_version == 2


def test_full_upgrade_case_migration_and_all_reload_assertions(tmp_path: Path):
    case = json.loads(CASE_PATH.read_text(encoding="utf-8"))
    src = _write_legacy_dir(tmp_path, case)
    target = tmp_path / "isolated_v2"
    dummy_root = tmp_path / "scan_root"
    dummy_root.mkdir()
    roots = {"project": dummy_root}

    report = migrate_v1_to_v2(src, target, roots_override=roots)
    assert report["source_unchanged"] is True
    assert report["layout_roundtrip_ok"] is True
    assert report["layout_overlaps"] == 0
    assert report["permissions_non_expanded"] is True

    store = AtlasStore(target, roots=roots)
    original_relations = case["legacy_config"]["relations"]

    # 1. Verify expected_after_migration
    _assert_checks(target, store, case["expected_after_migration"], original_relations)

    # 2. Execute every step in case["steps"], including all 4 reload_and_assert checkpoints
    last_undo_id: str | None = None
    for step in case["steps"]:
        op = step["op"]
        rev = store.load()[1]
        if op == "create_desktop":
            res = store.apply_patch(
                {"ops": [{"op": "create_desktop", "view_id": step["view_id"], "name": step["name"]}]},
                expected_revision=rev, require_revision=True,
            )
            last_undo_id = res.undo_id
        elif op == "place":
            space = step["space_id"]
            if space.startswith("tab:"):
                patch_op = {"op": "add_to_desktop", "view_id": space.removeprefix("tab:"), "product_ids": [step["product_id"]]}
            else:
                patch_op = {"op": "add_member", "container_id": space.removeprefix("inside:"), "product_id": step["product_id"]}
            res = store.apply_patch({"ops": [patch_op]}, expected_revision=rev, require_revision=True)
            last_undo_id = res.undo_id
        elif op == "set_rect":
            res = store.apply_patch({"ops": [{"op": "set_layout", "layout": {
                "space_id": step["space_id"], "product_id": step["product_id"], "section": step["section"],
                "x": step["x"], "y": step["y"], "width": step["width"], "height": step["height"],
            }}]}, expected_revision=rev, require_revision=True)
            last_undo_id = res.undo_id
        elif op == "remember_fact":
            res = store.apply_patch({"ops": [
                {"op": "remember_fact", "product_id": step["product_id"], "fact": step["fact"]},
            ]}, expected_revision=rev, require_revision=True)
            last_undo_id = res.undo_id
        elif op == "unplace":
            space = step["space_id"]
            if space.startswith("tab:"):
                patch_op = {"op": "remove_from_desktop", "view_id": space.removeprefix("tab:"), "product_ids": [step["product_id"]]}
            else:
                patch_op = {"op": "remove_member", "container_id": space.removeprefix("inside:"), "product_id": step["product_id"]}
            res = store.apply_patch({"ops": [patch_op]}, expected_revision=rev, require_revision=True)
            last_undo_id = res.undo_id
        elif op == "reload_and_assert":
            _assert_checks(target, store, case["checks"][step["check"]], original_relations)
        elif op == "undo_last_batch":
            assert last_undo_id is not None
            store.undo(last_undo_id, expected_revision=rev, require_revision=True)
        elif op == "drag_corner":
            # Drag from source_space to target_id's top-left corner -> remove from source_space + add to target's member_ids (NO part_of!)
            src_space = step["source_space"]
            remove_op = (
                {"op": "remove_from_desktop", "view_id": src_space.removeprefix("tab:"), "product_ids": [step["product_id"]]}
                if src_space.startswith("tab:")
                else {"op": "remove_member", "container_id": src_space.removeprefix("inside:"), "product_id": step["product_id"]}
            )
            res = store.apply_patch({"ops": [
                remove_op,
                {"op": "add_member", "container_id": step["target_id"], "product_id": step["product_id"]},
            ]}, expected_revision=rev, require_revision=True)
            last_undo_id = res.undo_id
        elif op == "drag_out":
            src_space = step["source_space"]
            dst_space = step["target_space"]
            remove_op = {"op": "remove_member", "container_id": src_space.removeprefix("inside:"), "product_id": step["product_id"]}
            add_op = {"op": "add_to_desktop", "view_id": dst_space.removeprefix("tab:"), "product_ids": [step["product_id"]]}
            rect_op = {"op": "set_layout", "layout": {
                "space_id": dst_space, "product_id": step["product_id"], "section": step["section"],
                "x": step["x"], "y": step["y"], "width": step["width"], "height": step["height"],
            }}
            res = store.apply_patch({"ops": [remove_op, add_op, rect_op]}, expected_revision=rev, require_revision=True)
            last_undo_id = res.undo_id
        else:
            raise AssertionError(f"Unknown step op: {op}")

    # 3. Verify expected_final
    _assert_checks(target, store, case["expected_final"], original_relations)


def test_migration_rejects_overlap_scan_root_and_note_collision(tmp_path: Path):
    case = json.loads(CASE_PATH.read_text(encoding="utf-8"))
    src = _write_legacy_dir(tmp_path, case)
    scan_root = tmp_path / "scan_root"
    scan_root.mkdir()
    roots = {"project": scan_root}

    # Reject same or nested target
    with pytest.raises(ValueError, match="overlap or nest"):
        migrate_v1_to_v2(src, src, roots_override=roots)
    with pytest.raises(ValueError, match="overlap or nest"):
        migrate_v1_to_v2(src, src / "nested", roots_override=roots)

    # Reject target inside scan root
    with pytest.raises(ValueError, match="inside scan root"):
        migrate_v1_to_v2(src, scan_root / "v2_out", roots_override=roots)

    # Reject if notes/group-a.md already exists with different content
    (src / "notes" / "group-a.md").write_text("conflicting existing note", encoding="utf-8")
    with pytest.raises(ValueError, match="different content"):
        migrate_v1_to_v2(src, tmp_path / "v2_conflict", roots_override=roots)
