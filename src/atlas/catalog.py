"""Combine cached scan information with the current editable catalog."""

import os
import re
from collections.abc import Mapping
from pathlib import Path

from pydantic import JsonValue, ValidationError

from .models import AtlasConfig, ProductSnapshot, Snapshot, TaskState
from .paths import resolve_alias_path, runtime_path
from .scanner import _timeline, scan_policy, scan_workspace
from .store import AtlasStore, _note_path, _root_aliases, note_revision
from .tasks import Progress, TaskManager


def ignored_binding(path: str, ignored: set[str]) -> bool:
    path = path.casefold()
    return any(path == prefix or path.startswith(prefix + "/") for prefix in ignored)


def canonical_binding_key(
    path: str,
    roots: Mapping[str, str | Path] | None = None,
    resolved: str | None = None,
) -> str | None:
    """Resolve an alias binding path (or cached physical path) to a normalized slash-separated key."""
    if resolved:
        return os.path.normcase(os.path.normpath(resolved)).replace("\\", "/").rstrip("/")
    if roots:
        try:
            return os.path.normcase(str(resolve_alias_path(path, roots))).replace("\\", "/").rstrip("/")
        except ValueError:
            return None
    return None


def binding_matches_restricted(
    path: str,
    restricted_raw: set[str],
    restricted_canonical: set[str],
    *,
    roots: Mapping[str, str | Path] | None = None,
    resolved: str | None = None,
) -> bool:
    """Check whether a binding matches or lies within any restricted path by alias or physical path."""
    if ignored_binding(path, restricted_raw):
        return True
    canon = canonical_binding_key(path, roots, resolved)
    if canon and restricted_canonical:
        return any(canon == prefix or canon.startswith(prefix + "/") for prefix in restricted_canonical)
    return False


def restricted_clusters(clusters, permission: str) -> set[str]:
    # Sync can combine two different revisions of the hierarchy.
    blocked = {c.id for c in clusters if not getattr(c, permission)}
    while children := {c.id for c in clusters if c.parent_id in blocked} - blocked:
        blocked.update(children)
    return blocked


def current_snapshot(
    store: AtlasStore, catalog: tuple[AtlasConfig, str] | None = None,
) -> Snapshot:
    """Read cached enrichment and apply current edits without walking scan roots."""
    config, revision = catalog if catalog is not None else store.load()
    roots = _root_aliases(config, store.roots)
    path = runtime_path(store.cache_dir / "snapshot.json", store.data_dir, roots)
    try:
        cached = Snapshot.model_validate_json(path.read_bytes())
    except (FileNotFoundError, ValidationError):
        cached = Snapshot()
    valid_roots = set(roots)
    cached_products = {product.id: product for product in cached.products}
    registered = {product.id.casefold() for product in config.products}
    claimed = {binding.path.casefold() for product in config.products for binding in product.bindings}
    claimed_canon = {
        key for product in config.products for binding in product.bindings
        if (key := canonical_binding_key(binding.path, roots)) is not None
    }
    ignored = {entry.casefold() for entry in config.ignored_paths}
    ignored_canon = {
        key for entry in config.ignored_paths
        if (key := canonical_binding_key(entry, roots)) is not None
    }

    products: list[ProductSnapshot] = []
    for product in config.products:
        details = cached_products.get(product.id)
        if details is None:
            details = ProductSnapshot(**product.model_dump())
        elif details.bindings != product.bindings:
            cached_by_id = {b.binding_id: b for b in details.bindings}
            retained_ids = {
                b.binding_id for b in product.bindings
                if (cb := cached_by_id.get(b.binding_id)) is not None
                and cb.path.casefold() == b.path.casefold()
            }
            retained_prefixes = {
                b.path.casefold() for b in product.bindings if b.binding_id in retained_ids
            }
            removed_any = any(cb.binding_id not in retained_ids for cb in details.bindings)
            if not retained_ids:
                details = ProductSnapshot(**product.model_dump())
            else:
                kept_recent = [rf for rf in details.recent_files if rf.binding_id in retained_ids]
                kept_docs = [
                    doc for doc in details.memory_docs
                    if any(
                        doc.source_path.casefold() == pref or doc.source_path.casefold().startswith(pref + "/")
                        for pref in retained_prefixes
                    )
                ]
                kept_bytes = {k: v for k, v in details.binding_disk_bytes.items() if k in retained_ids}
                kept_resolved = {k: v for k, v in details.binding_resolved_paths.items() if k in retained_ids}
                all_measured = bool(product.bindings) and all(b.binding_id in kept_bytes for b in product.bindings)
                recomputed_disk = sum(kept_bytes.values()) if all_measured else None

                def _keep_date(record):
                    if record is None:
                        return None
                    if not record.path:
                        return None if removed_any else record
                    rp = record.path.casefold()
                    return record if any(rp == pref or rp.startswith(pref + "/") for pref in retained_prefixes) else None

                details = details.model_copy(update={
                    "recent_files": kept_recent,
                    "memory_docs": kept_docs,
                    "binding_disk_bytes": kept_bytes,
                    "binding_resolved_paths": kept_resolved,
                    "disk_bytes": recomputed_disk,
                    "thumbs": [] if removed_any else list(details.thumbs),
                    "earliest_record": _keep_date(details.earliest_record),
                    "latest_activity": _keep_date(details.latest_activity),
                    "latest_progress": _keep_date(details.latest_progress),
                    "activity_days": {} if removed_any else dict(details.activity_days),
                    "file_type_pills": [] if removed_any else list(details.file_type_pills),
                    "project_markers": [] if removed_any else list(details.project_markers),
                })
        products.append(details.model_copy(update={
            **{field: getattr(product, field) for field in type(product).model_fields},
            "unassigned": False, "cover": product.cover or next(iter(details.thumbs), None),
        }))
    for product in cached.products:
        if (
            product.unassigned and product.id.casefold() not in registered and product.bindings
            and all(
                binding.path.split(":", 1)[0] in valid_roots
                and binding.path.casefold() not in claimed
                and canonical_binding_key(binding.path, roots, product.binding_resolved_paths.get(binding.binding_id)) not in claimed_canon
                and not binding_matches_restricted(
                    binding.path, ignored, ignored_canon,
                    roots=roots, resolved=product.binding_resolved_paths.get(binding.binding_id),
                )
                for binding in product.bindings
            )
        ):
            products.append(product.model_copy())

    notes_dir = runtime_path(store.notes_dir, store.data_dir, roots)
    names = {p.name.casefold() for p in notes_dir.iterdir()} if notes_dir.is_dir() else set()
    for product in products:
        product.note = (read_note(product.id, store.data_dir, roots)
                        if f"{product.id}.md".casefold() in names else None)
        product.note_revision = note_revision(product.note)
    # Keep overrides in the catalog nullable. Enrich only the response copies.
    for product in products:
        for doc in product.memory_docs:
            if doc.is_subsystem:
                continue
            if product.next_step is None and doc.next:
                product.next_step = doc.next
            if product.progress is None:
                text = doc.excerpt or doc.summary or ""
                match = re.search(r"(?:progress|进度|完成度)\s*[:：]?\s*(100|\d{1,2})\s*[%％]", text, re.I)
                if match:
                    product.progress = int(match[1])

    clusters = [c.model_copy() for c in config.clusters]
    aggregate_clusters(clusters, products)
    return Snapshot(
        schema_version=config.schema_version,
        domain_names=config.domain_names, partner_names=config.partner_names,
        category_rules=config.category_rules,
        views=config.views, layouts=config.layouts, scan_policy=cached.scan_policy,
        generated_at=cached.generated_at, revision=revision, clusters=clusters,
        products=products, relations=config.relations,
        relation_candidates=config.relation_candidates,
        relation_exclusions=config.relation_exclusions,
        timeline=_timeline(products),
    )


def aggregate_clusters(clusters, products):
    """Derive missing cluster fields from the supplied visible members only."""
    for cluster in sorted(clusters, key=lambda c: c.parent_id is None):
        members = [p for p in products if p.cluster_id == cluster.id and not p.hidden]
        members.extend(c for c in clusters if c.parent_id == cluster.id)
        values = [m.progress for m in members if m.progress is not None]
        if cluster.progress is None and values:
            cluster.progress = round(sum(values) / len(values))
        if cluster.next_step is None:
            cluster.next_step = " · ".join(dict.fromkeys(m.next_step for m in members if m.next_step)) or None


def read_note(product_id: str, data_dir: Path, roots: dict[str, Path]) -> str | None:
    try:
        return _note_path(product_id, data_dir, roots).read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        return None


def run_scan(
    manager: TaskManager, *, incremental: bool = True, background: bool = False, discover: bool = False,
) -> TaskState:
    """Run the shared scanner through the task manager and record its summary."""
    def work(progress: Progress) -> dict[str, JsonValue]:
        progress("Scanning workspace", 0.1)
        snapshot = scan_workspace(manager.store, incremental=incremental)
        result: dict[str, JsonValue] = {
            "revision": snapshot.revision, "clusters": len(snapshot.clusters),
            "products": len(snapshot.products),
            "unassigned": sum(product.unassigned for product in snapshot.products),
        }

        if discover:
            from .assistant import Chat, chat
            progress("Classifying candidates", 0.8)
            decision = chat(manager.store, Chat(
                message="只收录有明确工作内容的候选目录，跳过空白、临时和噪声项目，按已有分类整理。",
                discover=True, apply=False, expected_revision=snapshot.revision,
            ))
            result["discovery"] = decision.get("ops", [])
            updated = current_snapshot(manager.store)
            result["unassigned"] = sum(p.unassigned for p in updated.products)
            result["revision"] = decision.get("revision", snapshot.revision)
        return result

    return manager.run("scan", work, background=background)
