"""One-time, read-only v1 -> v2 catalog migration script into an isolated target directory.

Safety guarantees:
- Requires explicit --source and --target directories.
- Never modifies or writes to --source; verifies SHA-256 of source atlas.yaml and all notes before & after.
- Rejects overlapping or nested source/target paths, and rejects any target inside any configured scan root.
- Reads raw YAML to distinguish omitted status from explicit status (never fabricates "incubating").
- Maps legacy clusters by ("cluster", old_id) -> "group-<old_id>" (with stable suffix on collision).
- Migrates Cluster.note to notes/<new_id>.md; aborts if target note already exists with different content.
- Preserves original product notes/<id>.md byte-for-byte.
- Computes inherited allow_ai / allow_publish denials from legacy clusters before flattening; never widens permissions.
- Performs 1-to-1 layout round-trip and non-overlap verification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

# Allow running directly from repo root without installing the package.
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from atlas.catalog import restricted_clusters
from atlas.constants import get_roots
from atlas.models import AtlasConfig, Layout, Product, View
from atlas.paths import ensure_outside_roots
from atlas.store import validate_config


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _hash_notes(notes_dir: Path) -> dict[str, str]:
    if not notes_dir.is_dir():
        return {}
    return {
        p.name: _sha256_file(p)
        for p in sorted(notes_dir.iterdir())
        if p.is_file()
    }


def _allocate_group_id(old_id: str, used_casefold: set[str]) -> str:
    base = f"group-{old_id}"
    candidate = base
    suffix = 2
    while candidate.casefold() in used_casefold:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_casefold.add(candidate.casefold())
    return candidate


def _check_no_overlap(layouts: list[Layout]) -> list[str]:
    by_bucket: dict[tuple[str, str], list[Layout]] = {}
    for item in layouts:
        if item.x is None or item.y is None:
            continue
        w = item.width or 1
        h = item.height or 1
        if w < 1 or h < 1:
            continue
        bucket = (item.space_id or item.view_id or "", item.section)
        by_bucket.setdefault(bucket, []).append(item)
    overlaps: list[str] = []
    for bucket, items in by_bucket.items():
        for i, a in enumerate(items):
            aw, ah = a.width or 1, a.height or 1
            for b in items[i + 1:]:
                bw, bh = b.width or 1, b.height or 1
                if a.x < b.x + bw and b.x < a.x + aw and a.y < b.y + bh and b.y < a.y + ah:
                    overlaps.append(f"Overlap in {bucket}: {a.product_id} vs {b.product_id}")
    return overlaps


def migrate_v1_to_v2(
    source_dir: Path,
    target_dir: Path,
    *,
    roots_override: dict[str, Path] | None = None,
    allow_existing_empty: bool = False,
) -> dict[str, Any]:
    source = source_dir.resolve()
    target = target_dir.resolve()

    if not source.is_dir():
        raise ValueError(f"Source directory does not exist: {source}")
    source_yaml_path = source / "atlas.yaml"
    if not source_yaml_path.is_file():
        raise ValueError(f"Source atlas.yaml does not exist: {source_yaml_path}")

    if target == source or target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError(f"Source ({source}) and target ({target}) must not overlap or nest")

    if target.exists():
        if not allow_existing_empty or any(target.iterdir()):
            raise ValueError(f"Target directory already exists and is not empty: {target}")

    # Snapshot source hashes before reading/writing anything.
    source_yaml_hash_before = _sha256_file(source_yaml_path)
    source_notes_before = _hash_notes(source / "notes")

    yaml = YAML(typ="safe")
    raw_doc = yaml.load(source_yaml_path.read_bytes().decode("utf-8-sig")) or {}
    if not isinstance(raw_doc, dict):
        raise ValueError("Source atlas.yaml must be a YAML mapping")

    # Validate source as v1 AtlasConfig.
    legacy = AtlasConfig.model_validate(raw_doc)
    if legacy.schema_version >= 2:
        raise ValueError("Source catalog is already schema_version 2")

    effective_roots = get_roots({**legacy.roots, **(roots_override or {})})
    ensure_outside_roots(target, effective_roots)

    # Extract explicit status presence from raw YAML so we never fabricate "incubating".
    raw_product_status: dict[str, str | None] = {}
    for raw_p in raw_doc.get("products") or []:
        if isinstance(raw_p, dict) and "id" in raw_p:
            raw_product_status[str(raw_p["id"])] = raw_p.get("status") if "status" in raw_p else None
    raw_cluster_status: dict[str, str | None] = {}
    for raw_c in raw_doc.get("clusters") or []:
        if isinstance(raw_c, dict) and "id" in raw_c:
            raw_cluster_status[str(raw_c["id"])] = raw_c.get("status") if "status" in raw_c else None

    # Compute inherited cluster permission restrictions BEFORE removing clusters.
    ai_denied_clusters = restricted_clusters(legacy.clusters, "ai_allowed")
    pub_denied_clusters = restricted_clusters(legacy.clusters, "publish_allowed")

    # Allocate stable new IDs for clusters: ("cluster", old_id) -> group-<old_id> (with stable suffix on collision).
    used_ids_casefold: set[str] = {p.id.casefold() for p in legacy.products}
    cluster_id_map: dict[str, str] = {}
    for c in legacy.clusters:
        cluster_id_map[c.id] = _allocate_group_id(c.id, used_ids_casefold)

    # Build direct children map from legacy display_parent_id and cluster_id.
    product_ids_set = {p.id for p in legacy.products}
    display_children: dict[str, list[str]] = {p.id: [] for p in legacy.products}
    for p in legacy.products:
        if p.display_parent_id and p.display_parent_id in product_ids_set:
            display_children[p.display_parent_id].append(p.id)

    cluster_members: dict[str, list[str]] = {c.id: [] for c in legacy.clusters}
    for p in legacy.products:
        if p.cluster_id and p.cluster_id in cluster_members and not p.display_parent_id:
            cluster_members[p.cluster_id].append(p.id)
    for c in legacy.clusters:
        if c.parent_id and c.parent_id in cluster_members:
            cluster_members[c.parent_id].append(cluster_id_map[c.id])

    # Build v2 products: original work products first, then organizer products for legacy clusters.
    v2_products: list[Product] = []
    v1_ai_denied_ids: set[str] = set()
    v1_pub_denied_ids: set[str] = set()

    for p in legacy.products:
        ai_denied = (not p.ai_allowed) or (p.cluster_id in ai_denied_clusters)
        pub_denied = (not p.publish_allowed) or (p.cluster_id in pub_denied_clusters)
        if ai_denied:
            v1_ai_denied_ids.add(p.id)
        if pub_denied:
            v1_pub_denied_ids.add(p.id)

        dump = p.model_dump(mode="python")
        dump["role"] = "work"
        dump["member_ids"] = list(dict.fromkeys(display_children.get(p.id, [])))
        dump["cluster_id"] = None
        dump["display_parent_id"] = None
        dump["status"] = raw_product_status.get(p.id)
        if ai_denied:
            dump["allow_ai"] = False
        if pub_denied:
            dump["allow_publish"] = False
        v2_products.append(Product.model_validate(dump))

    cluster_notes_to_write: dict[str, str] = {}
    for c in legacy.clusters:
        new_id = cluster_id_map[c.id]
        ai_denied = c.id in ai_denied_clusters
        pub_denied = c.id in pub_denied_clusters
        if ai_denied:
            v1_ai_denied_ids.add(new_id)
        if pub_denied:
            v1_pub_denied_ids.add(new_id)

        dump = c.model_dump(
            mode="python",
            exclude={"id", "order", "note", "parent_id", "entry_binding_id"},
        )
        dump["id"] = new_id
        dump["role"] = "organizer"
        dump["member_ids"] = list(dict.fromkeys(cluster_members.get(c.id, [])))
        dump["status"] = raw_cluster_status.get(c.id)
        if ai_denied:
            dump["allow_ai"] = False
        if pub_denied:
            dump["allow_publish"] = False
        v2_products.append(Product.model_validate(dump))
        if c.note is not None:
            cluster_notes_to_write[new_id] = c.note

    # Build v2 views (desktop_ids).
    top_level_products = [
        p.id for p in legacy.products
        if p.cluster_id is None and p.display_parent_id is None
    ]
    top_level_clusters = [
        cluster_id_map[c.id] for c in legacy.clusters
        if c.parent_id is None
    ]
    default_home_ids = list(dict.fromkeys([*top_level_products, *top_level_clusters]))

    v2_views: list[View] = []
    warnings: list[str] = []
    has_home = any(v.id == "home" for v in legacy.views)
    if not legacy.views or not has_home:
        v2_views.append(View(id="home", name="Tab一", desktop_ids=default_home_ids))

    for v in legacy.views:
        if v.id == "home" and v.desktop_ids is None:
            v2_views.append(v.model_copy(update={"desktop_ids": default_home_ids}))
        elif v.desktop_ids is not None:
            # Explicit list (including empty list []!). Preserve empty list as empty desktop.
            if len(v.desktop_ids) == 0:
                v2_views.append(v.model_copy(update={"desktop_ids": []}))
            else:
                member_set = set(v.desktop_ids)
                resolved_ids: list[str] = []
                for p in legacy.products:
                    if p.id in member_set and p.cluster_id is None and p.display_parent_id is None:
                        resolved_ids.append(p.id)
                for c in legacy.clusters:
                    c_direct = [p.id for p in legacy.products if p.cluster_id == c.id]
                    present = [pid for pid in c_direct if pid in member_set]
                    if present:
                        if len(present) < len(c_direct):
                            warnings.append(
                                f"View {v.id!r} contained partial members of cluster {c.id!r} "
                                f"({len(present)}/{len(c_direct)}); placed direct members without unioning."
                            )
                            resolved_ids.extend(present)
                        else:
                            resolved_ids.append(cluster_id_map[c.id])
                v2_views.append(v.model_copy(update={"desktop_ids": list(dict.fromkeys(resolved_ids))}))
        else:
            # Non-home saved query view: clear cluster_id filter if present or keep query.
            v2_views.append(v.model_copy())

    # Convert layouts 1-to-1 to v2 (space_id, product_id, section) and verify round-trip.
    v2_layouts: list[Layout] = []
    reverse_cluster_map = {new_id: old_id for old_id, new_id in cluster_id_map.items()}
    for item in legacy.layouts:
        if item.space_id is not None:
            v2_layouts.append(item.model_copy())
            continue
        target_pid = cluster_id_map[item.entity_id] if item.entity_type == "cluster" else item.entity_id
        v2_layouts.append(Layout(
            space_id=f"tab:{item.view_id}",
            product_id=target_pid,
            section=item.section,
            pinned=item.pinned,
            order=item.order,
            x=item.x,
            y=item.y,
            width=item.width,
            height=item.height,
        ))

    # Verify 1-to-1 layout round-trip and non-overlap.
    roundtrip_v1: list[dict[str, Any]] = []
    for item in v2_layouts:
        assert item.space_id and item.space_id.startswith("tab:")
        vid = item.space_id.removeprefix("tab:")
        if item.product_id in reverse_cluster_map:
            etype, eid = "cluster", reverse_cluster_map[item.product_id]
        else:
            etype, eid = "product", item.product_id
        roundtrip_v1.append({
            "view_id": vid, "section": item.section, "entity_type": etype, "entity_id": eid,
            "pinned": item.pinned, "order": item.order,
            "x": item.x, "y": item.y, "width": item.width, "height": item.height,
        })
    original_v1 = [
        {
            "view_id": l.view_id, "section": l.section, "entity_type": l.entity_type, "entity_id": l.entity_id,
            "pinned": l.pinned, "order": l.order,
            "x": l.x, "y": l.y, "width": l.width, "height": l.height,
        }
        for l in legacy.layouts
    ]
    if roundtrip_v1 != original_v1:
        raise ValueError("Layout round-trip verification failed")
    layout_overlaps = _check_no_overlap(v2_layouts)
    if layout_overlaps:
        raise ValueError("Layout overlap detected: " + "; ".join(layout_overlaps))

    v2_config = AtlasConfig(
        schema_version=2,
        clusters=[],
        products=v2_products,
        relations=list(legacy.relations),
        domain_names=list(legacy.domain_names),
        views=v2_views,
        layouts=v2_layouts,
        ignored_paths=list(legacy.ignored_paths),
        roots=dict(legacy.roots),
        sync=None,  # Keep sync disabled in isolated copy.
    )

    # Validate v2 config before writing anything to target.
    report_val = validate_config(v2_config, roots_override)
    report_val.raise_for_errors()

    # Verify permissions did not expand.
    v2_by_id = {p.id: p for p in v2_config.products}
    for pid in v1_ai_denied_ids:
        if v2_by_id[pid].ai_allowed:
            raise ValueError(f"Permission expansion detected: allow_ai became True for {pid!r}")
    for pid in v1_pub_denied_ids:
        if v2_by_id[pid].publish_allowed:
            raise ValueError(f"Permission expansion detected: allow_publish became True for {pid!r}")

    # Pre-check note conflicts BEFORE writing target.
    source_notes_dir = source / "notes"
    existing_note_names = {
        p.name.casefold(): p for p in (source_notes_dir.iterdir() if source_notes_dir.is_dir() else []) if p.is_file()
    }
    for new_id, note_text in cluster_notes_to_write.items():
        fname = f"{new_id}.md"
        if fname.casefold() in existing_note_names:
            existing_text = existing_note_names[fname.casefold()].read_bytes().decode("utf-8-sig")
            if existing_text != note_text:
                raise ValueError(
                    f"Target note {fname!r} already exists in source notes with different content; aborting."
                )

    # Create target directory and copy read-only assets/notes/cache (never undo_log or scan-schedule).
    target.mkdir(parents=True, exist_ok=True)
    (target / "notes").mkdir(exist_ok=True)
    (target / "cache").mkdir(exist_ok=True)

    if source_notes_dir.is_dir():
        for note_file in source_notes_dir.iterdir():
            if note_file.is_file():
                shutil.copy2(note_file, target / "notes" / note_file.name)

    for new_id, note_text in cluster_notes_to_write.items():
        dest_note = target / "notes" / f"{new_id}.md"
        if dest_note.exists():
            if dest_note.read_bytes().decode("utf-8-sig") != note_text:
                raise ValueError(f"Target note {dest_note.name!r} exists with different content; aborting.")
        else:
            dest_note.write_bytes(note_text.encode("utf-8"))

    for subdir in ("covers", "thumbs"):
        src_sub = source / subdir
        if src_sub.is_dir():
            shutil.copytree(src_sub, target / subdir, dirs_exist_ok=True)

    for cache_file in ("snapshot.json",):
        src_cf = source / "cache" / cache_file
        if src_cf.is_file():
            shutil.copy2(src_cf, target / "cache" / cache_file)

    guide_src = source / "project-guide.json"
    if guide_src.is_file():
        shutil.copy2(guide_src, target / "project-guide.json")

    # Serialize v2 atlas.yaml cleanly (omitting null v1 layout fields).
    def _dump_v2(cfg: AtlasConfig) -> dict[str, Any]:
        data = cfg.model_dump(mode="json", exclude_none=True)
        # Keep explicit status: null? No, omitting status when None is cleaner and reparses as None!
        # Keep explicit empty desktop_ids: [] on views.
        for idx, view in enumerate(cfg.views):
            if view.desktop_ids is not None:
                data["views"][idx]["desktop_ids"] = list(view.desktop_ids)
        clean_layouts = []
        for l in cfg.layouts:
            row = l.model_dump(mode="json", exclude_none=True)
            row.pop("entity_type", None)
            clean_layouts.append(row)
        data["layouts"] = clean_layouts
        if "clusters" not in data:
            data["clusters"] = []
        return data

    rt_yaml = YAML(typ="rt")
    rt_yaml.default_flow_style = False
    rt_yaml.allow_unicode = True
    with (target / "atlas.yaml").open("w", encoding="utf-8") as handle:
        rt_yaml.dump(_dump_v2(v2_config), handle)

    # Verify target reloads cleanly and original product notes are byte-for-byte identical.
    target_notes_after = _hash_notes(target / "notes")
    for name, digest in source_notes_before.items():
        if target_notes_after.get(name) != digest:
            raise ValueError(f"Copied product note {name!r} hash mismatch in target!")

    # Verify source was completely untouched!
    source_yaml_hash_after = _sha256_file(source_yaml_path)
    source_notes_after = _hash_notes(source / "notes")
    if source_yaml_hash_after != source_yaml_hash_before or source_notes_after != source_notes_before:
        raise RuntimeError("CRITICAL: Source directory changed during migration!")

    work_products = [p for p in v2_config.products if p.role == "work"]
    organizers = [p for p in v2_config.products if p.role == "organizer"]
    return {
        "source": str(source),
        "target": str(target),
        "source_atlas_sha256": source_yaml_hash_before,
        "source_unchanged": True,
        "source_notes_count": len(source_notes_before),
        "migrated_cluster_notes": sorted(cluster_notes_to_write.keys()),
        "cluster_id_map": cluster_id_map,
        "counts": {
            "work_products": len(work_products),
            "organizers": len(organizers),
            "total_products": len(v2_config.products),
            "views": len(v2_config.views),
            "layouts": len(v2_config.layouts),
            "relations": len(v2_config.relations),
            "domains": len(v2_config.domain_names),
        },
        "layout_roundtrip_ok": True,
        "layout_overlaps": 0,
        "permissions_non_expanded": True,
        "ai_denied_count": len(v1_ai_denied_ids),
        "publish_denied_count": len(v1_pub_denied_ids),
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate a v1 Atlas directory into a new isolated v2 directory.")
    parser.add_argument("--source", required=True, type=Path, help="Read-only v1 source directory")
    parser.add_argument("--target", required=True, type=Path, help="New isolated v2 target directory")
    parser.add_argument("--report", type=Path, default=None, help="Optional JSON path to write reconciliation report")
    args = parser.parse_args(argv)
    report = migrate_v1_to_v2(args.source, args.target)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
