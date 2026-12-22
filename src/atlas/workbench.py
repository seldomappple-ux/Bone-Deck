"""Shared, read-only workbench projection for the UI, CLI and AI."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
import os
from pathlib import Path
import re
import unicodedata

from pydantic import Field

from .constants import RelationType
from .models import AtlasModel, ProductSnapshot, Query, RelationCandidate, Snapshot, WorkInfo
from .paths import resolve_alias_path


class Browse(AtlasModel):
    view_id: str | None = None
    query: Query | None = None
    section: str = ""
    preview_limit: int = Field(default=6, ge=1, le=100)


def _fold(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def _time(item: ProductSnapshot, query: Query) -> datetime | None:
    if query.sort == "worked":
        return item.worked_at
    if item.latest_activity:
        value = item.latest_activity.date
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return None


def _money(item: WorkInfo, query: Query):
    for idx, entry in enumerate(item.payments):
        if query.payment and entry.kind != query.payment:
            continue
        if query.party and _fold(query.party) not in _fold(entry.party):
            continue
        yield idx, entry


def payment_id(owner_id: str, index: int, entry) -> str:
    """Stable payment identity: explicit ID if present, otherwise owner + original index (never merged by amount)."""
    return entry.id if getattr(entry, "id", None) else f"legacy:{owner_id}:{index}"


def _canonical_dir_key(
    product: ProductSnapshot,
    binding_id: str,
    binding_path: str,
    roots: Mapping[str, str | Path] | None = None,
) -> str:
    resolved = product.binding_resolved_paths.get(binding_id)
    if resolved:
        return os.path.normcase(resolved)
    if roots:
        try:
            return os.path.normcase(str(resolve_alias_path(binding_path, roots)))
        except ValueError:
            pass
    return binding_path.casefold()


def deduplicated_recent_files(
    rows: list[ProductSnapshot],
    limit: int = 20,
    roots: Mapping[str, str | Path] | None = None,
) -> list[dict[str, object]]:
    """Deduplicate recent files across shared directories by resolved physical directory and relative path."""
    seen: set[tuple[str, str]] = set()
    collected: list[tuple[float, dict[str, object]]] = []
    for p in rows:
        binding_paths = {b.binding_id: b.path for b in p.bindings}
        for rf in p.recent_files:
            bpath = binding_paths.get(rf.binding_id, rf.binding_id)
            dkey = _canonical_dir_key(p, rf.binding_id, bpath, roots)
            key = (dkey, rf.rel_path.casefold())
            if key in seen:
                continue
            seen.add(key)
            collected.append((
                -rf.mtime.timestamp(),
                {
                    "product_id": p.id,
                    "binding_id": rf.binding_id,
                    "path": bpath,
                    "rel_path": rf.rel_path,
                    "role": str(rf.role),
                    "mtime": rf.mtime.isoformat(),
                    "size": rf.size,
                },
            ))
    collected.sort(key=lambda pair: pair[0])
    return [row for _, row in collected[:limit]]


def deduplicated_overview(
    rows: list[ProductSnapshot],
    roots: Mapping[str, str | Path] | None = None,
) -> dict[str, object]:
    """Aggregate disk_bytes by deduplicating resolved physical directories; flag partial_stats when exact dedup is unavailable."""
    days: Counter[str] = Counter()
    domains: Counter[str] = Counter()
    seen_dirs: dict[str, int] = {}
    dir_owners: dict[str, set[str]] = defaultdict(set)
    for p in rows:
        for b in p.bindings:
            dir_owners[_canonical_dir_key(p, b.binding_id, b.path, roots)].add(p.id)
    shared_dirs = {path for path, owners in dir_owners.items() if len(owners) > 1}

    total_bytes = 0
    unmeasured = 0
    partial_stats = False
    counted_shared_without_breakdown: set[str] = set()

    # Pass 1: count exact per-binding sizes first so order never causes double counting with legacy rows.
    legacy_rows: list[ProductSnapshot] = []
    for p in rows:
        days.update(p.activity_days)
        domains.update(set(p.domains))
        if p.binding_disk_bytes:
            for b in p.bindings:
                dkey = _canonical_dir_key(p, b.binding_id, b.path, roots)
                if b.binding_id in p.binding_disk_bytes:
                    if dkey not in seen_dirs:
                        seen_dirs[dkey] = p.binding_disk_bytes[b.binding_id]
                        total_bytes += p.binding_disk_bytes[b.binding_id]
                else:
                    partial_stats = True
        else:
            legacy_rows.append(p)

    # Pass 2: fold legacy rows without binding_disk_bytes, subtracting any directories already counted in Pass 1.
    for p in legacy_rows:
        if p.disk_bytes is not None:
            p_paths = {_canonical_dir_key(p, b.binding_id, b.path, roots) for b in p.bindings}
            covered = p_paths & set(seen_dirs)
            remaining = p_paths - set(seen_dirs)
            if covered:
                if remaining:
                    partial_stats = True
                    already_counted = sum(seen_dirs[d] for d in covered)
                    unseen_shared = (remaining & shared_dirs) - counted_shared_without_breakdown
                    if (remaining - shared_dirs) or unseen_shared:
                        total_bytes += max(0, p.disk_bytes - already_counted)
                        counted_shared_without_breakdown.update(unseen_shared)
            elif p_paths & shared_dirs:
                # Shared directory without per-binding breakdown cannot be precisely deduplicated.
                partial_stats = True
                unseen_shared = (p_paths & shared_dirs) - counted_shared_without_breakdown
                if unseen_shared:
                    total_bytes += p.disk_bytes
                    counted_shared_without_breakdown.update(unseen_shared)
            else:
                total_bytes += p.disk_bytes
        else:
            unmeasured += 1
            if p.bindings:
                partial_stats = True

    return {
        "activity_days": days,
        "domain_counts": domains,
        "disk_bytes": total_bytes,
        "unmeasured": unmeasured,
        "partial_stats": partial_stats,
        "shared_directories": len(shared_dirs),
    }


def partners(item: WorkInfo, parent: WorkInfo | None = None) -> list[str]:
    explicit = getattr(item, "partners", None)
    if explicit is not None:
        return list(dict.fromkeys(v.strip() for v in explicit if v and v.strip()))
    values = (item.client or getattr(parent, "client", None),
              item.organization or getattr(parent, "organization", None))
    return list(dict.fromkeys(v.strip() for v in values if v and v.strip()))


def inherited_partners(snapshot: Snapshot, product_id: str) -> list[dict[str, object]]:
    """Resolve upstream partners strictly along formal part_of relations without mutating the child.

    Display clusters (member_ids / cluster_id) never participate in partner inheritance.
    """
    by_id = {p.id: p for p in snapshot.products if not p.hidden and not p.unassigned}
    if product_id not in by_id:
        return []
    parents_map: dict[str, list[str]] = defaultdict(list)
    for edge in snapshot.relations:
        if edge.type == RelationType.PART_OF and edge.source_id in by_id and edge.target_id in by_id:
            parents_map[edge.source_id].append(edge.target_id)
    results: list[dict[str, object]] = []
    seen_pairs: set[tuple[str, str]] = set()
    visited: set[str] = {product_id}
    queue: list[tuple[str, list[str]]] = [(pid, [product_id, pid]) for pid in parents_map.get(product_id, [])]
    while queue:
        anc_id, path = queue.pop(0)
        if anc_id in visited:
            continue
        visited.add(anc_id)
        anc = by_id[anc_id]
        for name in partners(anc):
            key = (name, anc_id)
            if key not in seen_pairs:
                seen_pairs.add(key)
                results.append({
                    "partner": name,
                    "source_id": anc_id,
                    "source_name": anc.name,
                    "path": path,
                })
        for nxt in parents_map.get(anc_id, []):
            if nxt not in visited:
                queue.append((nxt, [*path, nxt]))
    return results


def _norm_fs_path(raw: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(raw))).replace("\\", "/").rstrip("/")


def match_project_guide(
    snapshot: Snapshot,
    guide: dict | None,
    roots: Mapping[str, str | Path] | None = None,
) -> dict[str, object]:
    """Match private project-guide.json against registered products and visible scan candidates.

    Strictly local-only: callers must never pass this output to remote AI models or public snapshots.
    Matches by explicit refs, stable guide ID reuse, or canonical bound folder path so formally admitted
    entries never duplicate as read-only guide cards.
    """
    entries = list((guide or {}).get("projects") or [])
    folders_map: dict[str, str] = dict((guide or {}).get("folders") or {})
    registered = {p.id: p for p in snapshot.products if not p.hidden and not p.unassigned}
    path_to_registered: dict[str, list[str]] = defaultdict(list)
    for pid, prod in registered.items():
        for b in prod.bindings:
            if b.purpose not in (None, "work"):
                continue
            resolved = prod.binding_resolved_paths.get(b.binding_id)
            if not resolved and roots:
                try:
                    resolved = str(resolve_alias_path(b.path, roots))
                except ValueError:
                    resolved = None
            if resolved:
                norm = _norm_fs_path(resolved)
                if pid not in path_to_registered[norm]:
                    path_to_registered[norm].append(pid)
    visible_candidates = {
        p.id for p in snapshot.products
        if p.unassigned and not p.hidden and bool(p.disk_bytes)
    }
    registered_hints: dict[str, dict[str, list[str]]] = {}
    readonly_entries: list[dict[str, object]] = []
    excluded_entries: list[dict[str, object]] = []
    distinct_hits: set[str] = set()
    single_hit = multi_hit = unmatched_no_ref = unmatched_cand_visible = unmatched_cand_hidden = 0

    for item in entries:
        refs = list(item.get("refs") or [])
        reg_refs = [rid for rid in refs if rid in registered]
        gid_raw = str(item.get("id") or "").strip()
        if not reg_refs and gid_raw and gid_raw in registered:
            reg_refs = [gid_raw]
        if not reg_refs:
            # Match ONLY by primary project/work folder paths in guide.folders against registered work bindings.
            # Never match on 待核关联 / 关联工程 / 共用素材 / 参考资料 so pending links cannot swallow an
            # unadmitted guide card or project unconfirmed partner hints onto another product.
            folder_keys: list[str] = []
            for row in (item.get("paths") or []):
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    role_label = str(row[0] or "").strip()
                    if role_label in ("项目目录", "工作目录"):
                        folder_keys.append(str(row[1]))
            matched_by_path: list[str] = []
            for fkey in folder_keys:
                fpath = folders_map.get(fkey)
                if not fpath:
                    continue
                for pid in path_to_registered.get(_norm_fs_path(fpath), ()):
                    if pid not in matched_by_path:
                        matched_by_path.append(pid)
            if matched_by_path:
                reg_refs = matched_by_path
        if reg_refs:
            if len(reg_refs) == 1:
                single_hit += 1
            else:
                multi_hit += 1
            for rid in reg_refs:
                distinct_hits.add(rid)
                prod = registered[rid]
                hint = registered_hints.setdefault(rid, {"domains": [], "partners": []})
                # Formal registration and explicit clear always take priority over guide hints.
                if not prod.domains and not prod.domains_cleared:
                    raw_domains = (item.get("refDomains") or {}).get(rid)
                    if raw_domains is None:
                        raw_domains = item.get("domains") or []
                    for d in raw_domains:
                        d_clean = str(d).strip()
                        if d_clean and d_clean not in hint["domains"]:
                            hint["domains"].append(d_clean)
                if prod.partners is None and not partners(prod):
                    label = str(item.get("partnerLabel") or "").strip()
                    if label and label not in hint["partners"]:
                        hint["partners"].append(label)
            continue

        # Unmatched against registered products.
        if not refs:
            unmatched_no_ref += 1
            entry_kind = "guide_only"
        elif all(rid in visible_candidates for rid in refs):
            unmatched_cand_visible += 1
            entry_kind = "candidate_linked"
        else:
            unmatched_cand_hidden += 1
            excluded_entries.append({
                "id": f"guide:{item.get('id')}",
                "guide_id": item.get("id"),
                "title": item.get("title"),
                "refs": refs,
                "reason": "candidate_not_visible",
            })
            continue

        domains = [str(d).strip() for d in (item.get("domains") or []) if str(d).strip()]
        partner_label = str(item.get("partnerLabel") or "").strip()
        if not domains and not partner_label:
            excluded_entries.append({
                "id": f"guide:{item.get('id')}",
                "guide_id": item.get("id"),
                "title": item.get("title"),
                "refs": refs,
                "reason": "no_domain_or_partner",
            })
            continue
        readonly_entries.append({
            "id": f"guide:{item.get('id')}",
            "guide_id": item.get("id"),
            "title": item.get("title") or "",
            "kind": entry_kind,
            "readonly": True,
            "refs": refs,
            "domains": domains,
            "partners": [partner_label] if partner_label else [],
            "partner_label": partner_label or None,
            "pending_review": partner_label.endswith("（待核）") if partner_label else False,
            "latest": item.get("latest") or "",
            "paths": item.get("paths") or [],
            "units": item.get("units") or [],
            "advice": item.get("advice") or [],
            "checks": item.get("checks") or [],
            "keywords": item.get("keywords") or [],
        })

    return {
        "registered_hints": registered_hints,
        "readonly_entries": readonly_entries,
        "excluded_entries": excluded_entries,
        "reconciliation": {
            "total_entries": len(entries),
            "single_hit": single_hit,
            "multi_hit": multi_hit,
            "unmatched_total": unmatched_no_ref + unmatched_cand_visible + unmatched_cand_hidden,
            "unmatched_no_ref": unmatched_no_ref,
            "unmatched_candidate_visible": unmatched_cand_visible,
            "unmatched_candidate_hidden": unmatched_cand_hidden,
            "distinct_registered_hits": len(distinct_hits),
            "readonly_card_count": len(readonly_entries),
            "visible_candidates": len(visible_candidates),
        },
    }


def category_members(
    snapshot: Snapshot,
    kind: str,
    name: str,
    guide_projection: dict[str, object] | None = None,
) -> dict[str, object]:
    """Single shared member resolver for both card:<kind>:<name> and <kind>:<name> desktop."""
    rule = next((r for r in snapshot.category_rules if r.kind == kind and r.name == name), None)
    pinned = list(rule.pin) if rule else []
    hidden_set = set(rule.hide) if rule else set()
    hints = (guide_projection or {}).get("registered_hints") or {}
    readonly_list = (guide_projection or {}).get("readonly_entries") or []

    registered = {
        p.id: p for p in snapshot.products
        if not p.hidden and not p.unassigned and p.role != "organizer"
    }
    all_products = {p.id: p for p in snapshot.products if not p.hidden and not p.unassigned}
    items: list[dict[str, object]] = []
    seen: set[str] = set()

    # 1. Ordered manually pinned members first (display-only; does not alter formal registration).
    for pid in pinned:
        if pid in hidden_set or pid not in all_products or pid in seen:
            continue
        seen.add(pid)
        items.append({"id": pid, "source": "pinned", "readonly": False})

    # 2. Formal registered members, part_of-inherited partners, and authorized guide hints.
    for pid, prod in registered.items():
        if pid in hidden_set or pid in seen:
            continue
        if kind == "domain":
            if name in prod.domains:
                seen.add(pid)
                items.append({"id": pid, "source": "formal", "readonly": False})
                continue
            if not prod.domains and not prod.domains_cleared and name in (hints.get(pid, {}).get("domains") or []):
                seen.add(pid)
                items.append({"id": pid, "source": "guide_hint", "readonly": False})
        else:
            direct = partners(prod)
            if name in direct:
                seen.add(pid)
                items.append({"id": pid, "source": "formal", "readonly": False})
                continue
            via = [row for row in inherited_partners(snapshot, pid) if row["partner"] == name]
            if via:
                seen.add(pid)
                items.append({"id": pid, "source": "inherited", "readonly": False, "via": via})
                continue
            if prod.partners is None and not direct and name in (hints.get(pid, {}).get("partners") or []):
                seen.add(pid)
                items.append({"id": pid, "source": "guide_hint", "readonly": False})

    # 3. Read-only guide entries matching this category (never writable).
    for entry in readonly_list:
        gid = str(entry["id"])
        if gid in hidden_set or gid in seen:
            continue
        values = entry["domains"] if kind == "domain" else entry["partners"]
        if name in values:
            seen.add(gid)
            items.append({
                "id": gid,
                "guide_id": entry["guide_id"],
                "title": entry["title"],
                "source": "guide_readonly",
                "readonly": True,
                "kind": entry["kind"],
            })

    card_space = f"card:{kind}:{name}"
    desktop_space = f"{kind}:{name}"
    return {
        "kind": kind,
        "name": name,
        "organizer_id": rule.organizer_id if rule else None,
        "member_ids": [str(row["id"]) for row in items],
        "items": items,
        "card_space_id": card_space,
        "desktop_space_id": desktop_space,
        "all_space_id": f"all:{kind}",
        "card_layouts": [l.model_dump(mode="json", exclude_none=True) for l in snapshot.layouts if l.space_id == card_space],
        "desktop_layouts": [l.model_dump(mode="json", exclude_none=True) for l in snapshot.layouts if l.space_id == desktop_space],
    }


def list_categories(
    snapshot: Snapshot,
    kind: str,
    guide_projection: dict[str, object] | None = None,
) -> dict[str, object]:
    """List all categories of a kind with shared membership and independent card/desktop/all layouts."""
    names: list[str] = list(snapshot.domain_names if kind == "domain" else snapshot.partner_names)
    for r in snapshot.category_rules:
        if r.kind == kind and r.name not in names:
            names.append(r.name)
    for p in snapshot.products:
        if p.hidden or p.unassigned or p.role == "organizer":
            continue
        vals = p.domains if kind == "domain" else partners(p)
        for v in vals:
            if v not in names:
                names.append(v)
    hints = (guide_projection or {}).get("registered_hints") or {}
    for info in hints.values():
        for v in (info.get("domains" if kind == "domain" else "partners") or []):
            if v not in names:
                names.append(v)
    for entry in (guide_projection or {}).get("readonly_entries") or []:
        for v in (entry["domains"] if kind == "domain" else entry["partners"]):
            if v not in names:
                names.append(v)
    all_space = f"all:{kind}"
    return {
        "kind": kind,
        "all_space_id": all_space,
        "all_layouts": [l.model_dump(mode="json", exclude_none=True) for l in snapshot.layouts if l.space_id == all_space],
        "categories": [category_members(snapshot, kind, name, guide_projection) for name in names],
    }


def _groups(
    item: ProductSnapshot,
    query: Query,
    parent: WorkInfo | None = None,
    containers_by_member: Mapping[str, list[str]] | None = None,
    inherited: Mapping[str, list[dict[str, object]]] | None = None,
) -> list[str]:
    stamp = _time(item, query)
    partner_vals = list(dict.fromkeys([
        *partners(item, parent),
        *(str(row["partner"]) for row in (inherited or {}).get(item.id, ())),
    ]))
    cluster_vals = (
        list(containers_by_member.get(item.id, ()))
        if containers_by_member is not None
        else ([item.cluster_id] if item.cluster_id else [])
    )
    return {
        "cluster": cluster_vals,
        "domain": item.domains, "tag": item.tags, "partner": partner_vals,
        "client": [item.client] if item.client else [],
        "organization": [item.organization] if item.organization else [],
        "month": [stamp.strftime("%Y-%m")] if stamp else [],
        "none": [],
    }[query.group_by] or [""]


def browse(snapshot: Snapshot, request: Browse, roots: Mapping[str, str | Path] | None = None) -> dict:
    view = next((v for v in snapshot.views if v.id == request.view_id), None)
    if request.view_id and not view:
        raise ValueError("Unknown view")
    query = request.query or (view.query if view else Query())
    v2 = snapshot.schema_version >= 2
    clusters = {c.id: c for c in snapshot.clusters}
    items = {p.id: p for p in snapshot.products if not p.hidden and p.unassigned == query.candidates}
    members = set(view.desktop_ids) if view and view.desktop_ids is not None else None
    if members is not None:
        items = {key: p for key, p in items.items() if key in members}
    containers_by_member: dict[str, list[str]] | None = None
    if v2:
        containers_by_member = defaultdict(list)
        for p in snapshot.products:
            if not p.hidden and not p.unassigned and p.member_ids:
                for mid in p.member_ids:
                    if p.id not in containers_by_member[mid]:
                        containers_by_member[mid].append(p.id)
    inherited_by_id: dict[str, list[dict[str, object]]] = {
        pid: inherited_partners(snapshot, pid) for pid in items
    } if v2 and not query.candidates else {}
    visible_groups = {p.cluster_id for p in items.values()}
    visible_groups.update(c.parent_id for c in clusters.values() if c.id in visible_groups)
    tab_space = f"tab:{request.view_id}" if request.view_id else None
    layouts = [l for l in snapshot.layouts if l.view_id == request.view_id or (tab_space and l.space_id == tab_space)]
    positions = {
        (l.section, "product" if l.space_id is not None else l.entity_type, l.product_id if l.space_id is not None else l.entity_id): l
        for l in layouts
    }
    children, related, uses = defaultdict(set), defaultdict(set), {}
    for edge in snapshot.relations:
        src, dst = edge.source_id, edge.target_id
        if src not in items or dst not in items:
            continue
        related[src].add(dst)
        related[dst].add(src)
        if edge.type == RelationType.PART_OF:
            children[dst].add(src)
        if edge.type == RelationType.USES:
            uses[src, dst] = edge.checked_version

    def matches(item: ProductSnapshot, rule: Query) -> bool:
        cluster = clusters.get(item.cluster_id)
        item_partners = list(dict.fromkeys([
            *partners(item, cluster),
            *(str(row["partner"]) for row in inherited_by_id.get(item.id, ())),
        ]))
        if rule.partner and rule.partner not in item_partners:
            return False
        if rule.cluster_id is not None:
            if v2:
                if rule.cluster_id not in (containers_by_member or {}).get(item.id, ()):
                    return False
            elif item.cluster_id != rule.cluster_id:
                return False
        if rule.parent_id and item.id not in children[rule.parent_id]:
            return False
        if rule.related_to and item.id not in related[rule.related_to]:
            return False
        if rule.uses:
            if (item.id, rule.uses) not in uses:
                return False
            version = items[rule.uses].version
            if rule.unchecked and version and uses[item.id, rule.uses] == version:
                return False
        if rule.unfinished and item.status in ("completed", "archived"):
            return False
        if rule.status and item.status != rule.status:
            return False
        if rule.tag and rule.tag not in item.tags:
            return False
        if rule.domain:
            if v2:
                if rule.domain not in item.domains:
                    return False
            elif rule.domain not in item.domains and not any(b.role == rule.domain for b in item.bindings):
                return False
        for attr in ("client", "organization", "participation", "project", "subject"):
            expected = getattr(rule, attr)
            actual = getattr(item, attr) or getattr(cluster, attr, None)
            if expected and expected != actual:
                return False
        if rule.since or rule.until:
            stamp = _time(item, rule)
            if not stamp or (rule.since and stamp.date() < rule.since) or (rule.until and stamp.date() > rule.until):
                return False
        if (rule.payment or rule.party) and not any(_money(item, rule)):
            return False
        if rule.q:
            values = [
                item.id, item.name, item.note, item.summary, item.ai_summary, item.organization,
                item.client, item.owner, item.project, item.subject, item.version,
                *item_partners, *item.background, *item.tags, *item.domains,
                *(f.rel_path for f in item.recent_files),
                *(entry.party for entry in item.payments),
            ]
            if cluster:
                values.extend([cluster.name, cluster.client, cluster.organization])
            for doc in item.memory_docs:
                values.extend([doc.summary, doc.stage, doc.blocker, doc.next, doc.excerpt])
            haystack = _fold(" ".join(filter(None, values)))
            if not all(term in haystack for term in _fold(rule.q).split()):
                return False
        return True

    def order(key: str, section: str, kind: str = "product"):
        layout = positions.get((section, kind, key))
        default = clusters[key].order if kind == "cluster" and key in clusters else 0
        return (not (layout and layout.pinned), layout.order if layout else default)

    def sorted_items(rows, rule, section):
        rows = list(rows)
        if rule.sort in ("worked", "updated"):
            dated = [(p, _time(p, rule)) for p in rows]
            valid = [(p, stamp) for p, stamp in dated if stamp]
            valid.sort(key=lambda pair: pair[1], reverse=rule.descending)
            rows = [p for p, _ in valid] + [p for p, stamp in dated if not stamp]
        elif rule.sort == "name":
            rows.sort(key=lambda p: _fold(p.name), reverse=rule.descending)
        rows.sort(key=lambda p: order(p.id, section) if rule.sort == "manual" else order(p.id, section)[0])
        return rows

    rows = sorted_items((p for p in items.values() if matches(p, query)), query, "")
    grouped = defaultdict(list)
    for item in rows:
        for key in dict.fromkeys(_groups(item, query, clusters.get(item.cluster_id), containers_by_member, inherited_by_id)):
            grouped[key].append(item)
    # A named product section may sit beside company groups and draw from
    # any object still in the outer query scope (e.g. users of a component).
    if view and not query.candidates:
        for key, rule in view.sections.items():
            if key.startswith("product:") and (rule.uses or rule.related_to or rule.parent_id):
                grouped[key] = rows
    if query.group_by == "cluster" and not query.candidates:
        for key in clusters:
            if view and view.desktop_ids is not None and key not in visible_groups:
                continue
            if query == Query(group_by="cluster") and not request.section:
                grouped.setdefault(key, [])
    groups = []
    for key, members in grouped.items():
        rule = view.sections.get(key) if view else None
        if rule:
            members = [p for p in members if matches(p, rule)]
        members = sorted_items(members, rule or query, key)
        ids = [p.id for p in members]
        subgroups = defaultdict(list)
        if rule and rule.group_by != "none":
            for p in members:
                for label in dict.fromkeys(_groups(p, rule, clusters.get(p.cluster_id), containers_by_member, inherited_by_id)):
                    subgroups[label].append(p.id)
        groups.append({"key": key, "count": len(ids), "ids": ids,
                       "preview": ids[:request.preview_limit], "subgroups": dict(subgroups)})
    if query.group_by == "cluster":
        def group_order(group):
            key = group["key"]
            if key.startswith("product:") and key not in clusters:
                return order(key.removeprefix("product:"), "")
            return order(key, "", "cluster")
        groups.sort(key=group_order)
    if request.section:
        chosen = next((g for g in groups if g["key"] == request.section), None)
        rows = [items[i] for i in chosen["ids"]] if chosen else []
        groups = [chosen] if chosen else []

    # Aggregate the distinct objects, deduplicating shared directories and payment IDs.
    totals = defaultdict(Counter)
    seen_payments: set[str] = set()
    for p in rows:
        for idx, entry in _money(p, query):
            pid = payment_id(p.id, idx, entry)
            if pid in seen_payments:
                continue
            seen_payments.add(pid)
            totals[entry.currency][entry.kind] += entry.amount_minor
    overview = deduplicated_overview(rows, roots=roots)
    matched_clusters = []
    cluster_totals = defaultdict(Counter)
    seen_cluster_payments: set[str] = set()
    for c in clusters.values():
        if view and view.desktop_ids is not None and c.id not in visible_groups:
            continue
        if query.partner and query.partner not in partners(c):
            continue
        if query.candidates or query.uses or query.parent_id or query.related_to:
            continue
        if request.section and query.group_by == "cluster" and c.id != request.section:
            continue
        if query.status and c.status != query.status:
            continue
        if query.unfinished and c.status in ("completed", "archived"):
            continue
        if query.tag and query.tag not in c.tags:
            continue
        if query.domain and query.domain not in c.domains:
            continue
        if (query.project and query.project != c.project) or (query.subject and query.subject != c.subject):
            continue
        if query.participation and query.participation != c.participation:
            continue
        if query.since or query.until:
            if not c.worked_at or (query.since and c.worked_at.date() < query.since) or (
                query.until and c.worked_at.date() > query.until
            ):
                continue
        if query.cluster_id and c.id != query.cluster_id:
            continue
        if query.q:
            text = _fold(" ".join(filter(None, [c.name, c.summary, c.note, c.client, c.organization])))
            if not all(t in text for t in _fold(query.q).split()):
                continue
        if query.client and query.client != c.client:
            continue
        if query.organization and query.organization != c.organization:
            continue
        if (query.party or query.payment) and not any(_money(c, query)):
            continue
        matched_clusters.append(c.id)
        for idx, entry in _money(c, query):
            pid = payment_id(f"cluster:{c.id}", idx, entry)
            if pid in seen_cluster_payments:
                continue
            seen_cluster_payments.add(pid)
            cluster_totals[entry.currency][entry.kind] += entry.amount_minor
    work_rows = [p for p in rows if p.role != "organizer"]
    organizer_rows = [p for p in rows if p.role == "organizer"]
    overview["work_count"] = len(work_rows)
    overview["organizer_count"] = len(organizer_rows)
    matched_clusters.sort(key=lambda key: order(key, "", "cluster"))
    return {
        "revision": snapshot.revision, "generated_at": snapshot.generated_at,
        "ids": [p.id for p in rows],
        "count": len(work_rows) if v2 else len(rows),
        "counts": {"work": len(work_rows), "organizer": len(organizer_rows), "total": len(rows)},
        "cluster_ids": matched_clusters,
        "cluster_totals_minor": dict(cluster_totals),
        "groups": groups, "layouts": layouts, "totals_minor": dict(totals),
        "overview": overview,
    }


def product_relations(snapshot: Snapshot, product_id: str) -> dict[str, object]:
    """Compute deterministic browsing-time relations and their explicit bases for one product."""
    visible = {p.id: p for p in snapshot.products if not p.hidden and not p.unassigned}
    current = visible.get(product_id)
    if current is None:
        raise ValueError(f"Unknown product {product_id!r}")

    containers_by_member: dict[str, list[ProductSnapshot]] = defaultdict(list)
    for p in visible.values():
        for mid in p.member_ids:
            if mid in visible:
                containers_by_member[mid].append(p)

    cur_project = (current.project or "").strip()
    cur_subject = (current.subject or "").strip()
    cur_domains = {d.strip() for d in current.domains if d and d.strip() and d.strip() != "项目"}
    cur_direct_partners = set(partners(current))
    cur_inherited = inherited_partners(snapshot, product_id)
    cur_inherited_map: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in cur_inherited:
        cur_inherited_map[str(row["partner"])].append(row)
    cur_all_partners = cur_direct_partners | set(cur_inherited_map)
    cur_containers = {c.id: c for c in containers_by_member.get(product_id, ())}

    by_project: list[dict[str, object]] = []
    by_subject: list[dict[str, object]] = []
    by_cluster: list[dict[str, object]] = []
    by_domain: list[dict[str, object]] = []
    by_partner: list[dict[str, object]] = []

    for oid, other in visible.items():
        if oid == product_id:
            continue
        if cur_project and (other.project or "").strip() == cur_project:
            by_project.append({"id": oid, "name": other.name, "basis": f"同一项目：{cur_project}"})
        if cur_subject and (other.subject or "").strip() == cur_subject:
            by_subject.append({"id": oid, "name": other.name, "basis": f"同一对象：{cur_subject}"})
        if snapshot.schema_version >= 2:
            shared_conts = [c for c in containers_by_member.get(oid, ()) if c.id in cur_containers]
            if shared_conts:
                by_cluster.append({
                    "id": oid, "name": other.name,
                    "via_clusters": [{"id": c.id, "name": c.name} for c in shared_conts],
                    "basis": "共属集群：" + "、".join(c.name for c in shared_conts),
                })
        elif current.cluster_id and other.cluster_id == current.cluster_id:
            by_cluster.append({"id": oid, "name": other.name, "basis": f"同一集群：{current.cluster_id}"})
        other_domains = {d.strip() for d in other.domains if d and d.strip() and d.strip() != "项目"}
        shared_doms = sorted(cur_domains & other_domains)
        if shared_doms:
            by_domain.append({
                "id": oid, "name": other.name, "shared_domains": shared_doms,
                "basis": "同一领域：" + "、".join(shared_doms),
            })
        if cur_all_partners:
            other_direct = set(partners(other))
            other_inh = inherited_partners(snapshot, oid)
            other_inh_map: dict[str, list[dict[str, object]]] = defaultdict(list)
            for row in other_inh:
                other_inh_map[str(row["partner"])].append(row)
            shared_p = sorted(cur_all_partners & (other_direct | set(other_inh_map)))
            if shared_p:
                sources = []
                for pname in shared_p:
                    cur_src = "直接登记" if pname in cur_direct_partners else (
                        f"沿 part_of 继承自 {cur_inherited_map[pname][0]['source_name']}"
                    )
                    oth_src = "直接登记" if pname in other_direct else (
                        f"沿 part_of 继承自 {other_inh_map[pname][0]['source_name']}"
                    )
                    sources.append({
                        "partner": pname,
                        "current_source": "direct" if pname in cur_direct_partners else "inherited",
                        "other_source": "direct" if pname in other_direct else "inherited",
                        "detail": f"{pname}（当前：{cur_src}；对方：{oth_src}）",
                    })
                by_partner.append({
                    "id": oid, "name": other.name, "shared_partners": shared_p,
                    "sources": sources,
                    "basis": "；".join(s["detail"] for s in sources),
                })

    lineage: list[dict[str, object]] = []
    manual: list[dict[str, object]] = []
    seen_lineage: set[str] = set()
    seen_manual: set[str] = set()
    for edge in snapshot.relations:
        if edge.source_id not in visible or edge.target_id not in visible:
            continue
        if edge.source_id != product_id and edge.target_id != product_id:
            continue
        other_id = edge.target_id if edge.source_id == product_id else edge.source_id
        direction = "outgoing" if edge.source_id == product_id else "incoming"
        entry = {
            "id": other_id,
            "name": visible[other_id].name,
            "type": str(edge.type),
            "direction": direction,
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "source_kind": edge.source_kind,
            "note": edge.note,
        }
        if edge.type in (RelationType.EVOLVED_FROM, RelationType.FORKED_FROM):
            if other_id not in seen_lineage:
                seen_lineage.add(other_id)
                lineage.append(entry)
        else:
            if other_id not in seen_manual:
                seen_manual.add(other_id)
                manual.append(entry)

    candidates = [
        c.model_dump(mode="json") for c in snapshot.relation_candidates
        if (c.source_id == product_id or c.target_id == product_id)
        and c.source_id in visible and c.target_id in visible
    ]
    exclusions = [
        e.model_dump(mode="json") for e in snapshot.relation_exclusions
        if (e.source_id == product_id or e.target_id == product_id)
        and e.source_id in visible and e.target_id in visible
    ]
    return {
        "product_id": product_id,
        "direct_partners": sorted(cur_direct_partners),
        "inherited_partners": cur_inherited,
        "facets": {
            "project": by_project,
            "subject": by_subject,
            "cluster": by_cluster,
            "domain": by_domain,
            "partner": by_partner,
            "lineage": lineage,
            "manual": manual,
        },
        "candidates": candidates,
        "exclusions": exclusions,
    }


_VERSION_TOKEN = re.compile(r"(?:^|[\s_-])v(\d+(?:\.\d+)?)$", re.I)


def _stem_base(name: str) -> tuple[str, str | None]:
    clean = unicodedata.normalize("NFKC", name).strip()
    m = _VERSION_TOKEN.search(clean)
    if m:
        return clean[:m.start()].strip(" _-").casefold(), m.group(1)
    return clean.casefold(), None


def discover_relation_candidates(
    snapshot: Snapshot,
    roots: Mapping[str, str | Path] | None = None,
    *,
    product_ids: set[str] | None = None,
    include_unauthorized: bool = False,
) -> list[dict[str, object]]:
    """Discover candidate relations on demand from authorized facts, directory layout, and version cues.

    Never uses existing unconfirmed relation_candidates as input evidence, and suppresses pairs matching
    persisted relation_exclusions for the same evidence signature.
    """
    pool = [
        p for p in snapshot.products
        if not p.hidden and not p.unassigned and p.role != "organizer"
        and (include_unauthorized or p.ai_allowed)
    ]
    pool_by_id = {p.id: p for p in pool}
    formal_edges = {
        (str(r.type), min(r.source_id, r.target_id), max(r.source_id, r.target_id))
        if r.type == RelationType.COMPANION_OF
        else (str(r.type), r.source_id, r.target_id)
        for r in snapshot.relations
    }
    sym_types = {str(RelationType.COMPANION_OF), "same_subject", "same_project", "same_partner"}

    def _pair_key(rtype: str, a: str, b: str) -> tuple[str, str, str]:
        return (rtype, min(a, b), max(a, b)) if rtype in sym_types else (rtype, a, b)

    exclusions_by_key: dict[tuple[str, str, str], list[str | None]] = defaultdict(list)
    for exc_item in snapshot.relation_exclusions:
        exclusions_by_key[_pair_key(str(exc_item.relation_type), exc_item.source_id, exc_item.target_id)].append(
            exc_item.evidence_signature
        )

    def _is_excluded(rtype: str, a: str, b: str, sig: str) -> bool:
        sigs = exclusions_by_key.get(_pair_key(rtype, a, b))
        if not sigs:
            return False
        return any(s is None or s == sig for s in sigs)

    discovered: dict[tuple[str, str, str], RelationCandidate] = {}

    def _emit(
        source_id: str,
        target_id: str,
        rtype: str,
        direction: str,
        evidence: list[str],
        reason: str,
        uncertainties: list[str],
        confidence: str,
        suggested_value: str | None = None,
    ) -> None:
        if source_id == target_id:
            return
        if product_ids is not None and source_id not in product_ids and target_id not in product_ids:
            return
        pk = _pair_key(rtype, source_id, target_id)
        if pk in formal_edges:
            return
        if rtype == "same_project":
            sa = (pool_by_id[source_id].project or "").strip()
            sb = (pool_by_id[target_id].project or "").strip()
            if sa and sa == sb:
                return
        if rtype == "same_subject":
            sa = (pool_by_id[source_id].subject or "").strip()
            sb = (pool_by_id[target_id].subject or "").strip()
            if sa and sa == sb:
                return
        sig = sha256(
            "|".join([pk[0], pk[1], pk[2], *sorted(evidence)]).encode("utf-8")
        ).hexdigest()[:16]
        if _is_excluded(rtype, source_id, target_id, sig):
            return
        if pk in discovered:
            return
        cid = f"cand-{sha256(f'{pk[0]}:{pk[1]}:{pk[2]}'.encode('utf-8')).hexdigest()[:12]}"
        discovered[pk] = RelationCandidate(
            id=cid,
            source_id=source_id,
            target_id=target_id,
            relation_type=rtype,  # type: ignore[arg-type]
            direction=direction,  # type: ignore[arg-type]
            origin="ai_discovery",
            evidence=evidence,
            reason=reason,
            uncertainties=uncertainties,
            confidence=confidence,  # type: ignore[arg-type]
            evidence_signature=sig,
            suggested_value=suggested_value,
        )

    # 1. Shared bound directory (e.g. shared_assets / dedicated_assets)
    by_dir: dict[str, list[tuple[ProductSnapshot, str]]] = defaultdict(list)
    for p in pool:
        for b in p.bindings:
            dkey = _canonical_dir_key(p, b.binding_id, b.path, roots)
            by_dir[dkey].append((p, b.path))
    for dkey, owners in by_dir.items():
        if len(owners) < 2 or len(owners) > 12:
            continue
        unique_owners = list({p.id: (p, path) for p, path in owners}.values())
        for i in range(len(unique_owners)):
            for j in range(i + 1, len(unique_owners)):
                pa, path_a = unique_owners[i]
                pb, path_b = unique_owners[j]
                _emit(
                    pa.id, pb.id, "companion_of", "bidirectional",
                    [f"shared_dir:{dkey}", f"binding:{path_a}", f"binding:{path_b}"],
                    f"{pa.name} 与 {pb.name} 共用授权目录",
                    ["共用素材目录可能仅代表同一合作方资源库，未必是同一作品，请确认"],
                    "medium",
                )

    # 2. Same normalized name stem / version progression (e.g. Foo v1 -> Foo v2 or vscode__Moss_Q & project__Moss_Q)
    by_stem: dict[str, list[tuple[ProductSnapshot, str | None]]] = defaultdict(list)
    for p in pool:
        stem, ver = _stem_base(p.name)
        if len(stem) >= 3:
            by_stem[stem].append((p, ver))
    for stem, entries in by_stem.items():
        if len(entries) < 2 or len(entries) > 8:
            continue
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                pa, va = entries[i]
                pb, vb = entries[j]
                if va is not None and vb is not None and va != vb:
                    try:
                        newer, older = (pa, pb) if float(va) > float(vb) else (pb, pa)
                        nver, over = (va, vb) if float(va) > float(vb) else (vb, va)
                    except ValueError:
                        newer, older, nver, over = pa, pb, va, vb
                    _emit(
                        newer.id, older.id, "evolved_from", "source_to_target",
                        [f"name_stem:{stem}", f"version:{older.id}=v{over}", f"version:{newer.id}=v{nver}"],
                        f"{newer.name} 可能是 {older.name} 的迭代版本",
                        ["仅基于命名与版本号线索推断，需人工确认是否确为演进关系"],
                        "medium",
                    )
                else:
                    _emit(
                        pa.id, pb.id, "same_project", "bidirectional",
                        [f"name_stem:{stem}", f"product:{pa.id}", f"product:{pb.id}"],
                        f"{pa.name} 与 {pb.name} 具有相同的工程主名称",
                        ["可能为同名不同实验或同一作品的不同模块，请人工确认"],
                        "low",
                        suggested_value=pa.name,
                    )

    # 3. Confirmed background facts or memory docs referencing another authorized product
    for pa in pool:
        corpus = _fold(" ".join([
            *pa.background,
            *(d.summary or "" for d in pa.memory_docs),
            *(d.excerpt or "" for d in pa.memory_docs),
        ]))
        if not corpus:
            continue
        for pb in pool:
            if pa.id == pb.id or len(pb.name.strip()) < 3:
                continue
            token = _fold(pb.name.strip())
            if token in corpus:
                _emit(
                    pa.id, pb.id, "companion_of", "bidirectional",
                    [f"confirmed_mention:{pa.id}->{pb.id}:{pb.name}"],
                    f"{pa.name} 的已确认背景/项目记忆中提及了 {pb.name}",
                    ["文本提及可能是依赖、配套或对照参考，请人工确认关系类型"],
                    "low",
                )

    return [cand.model_dump(mode="json") for cand in discovered.values()]
