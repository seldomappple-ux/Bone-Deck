"""Round-trip catalog storage, optimistic writes, and field-level undo."""

import errno
import os
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import BinaryIO, cast
from uuid import uuid4

from pydantic import JsonValue, TypeAdapter
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from .constants import RelationType, get_data_dir, get_roots
from .guide import AGENT_GUIDE
from .models import (
    ApplyResult, AtlasConfig, Binding, CategoryRule, Cluster, PatchDocument, PatchOp, Product,
    Layout, ProductUpdate, Relation, RelationCandidate, RelationExclusion, UndoChange, UndoEntry,
    ValidationReport, View,
)
from .paths import (
    atomic_write, ensure_outside_roots, make_binding_id, parse_alias_path, resolve_alias_path,
    runtime_path, temp_product_binding_path, validate_filename, validate_relative_path,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl


type State = dict[str, JsonValue]
_COLLECTIONS = (
    "clusters", "products", "relations", "relation_candidates", "relation_exclusions",
    "ignored_paths", "views", "layouts", "domain_names", "partner_names", "category_rules",
)
_SEQUENCES = (*_COLLECTIONS, "bindings")
_UNDO_LOG = TypeAdapter(list[UndoEntry])
_SYMMETRIC_CANDIDATE_TYPES = frozenset({
    str(RelationType.COMPANION_OF), "same_subject", "same_project", "same_partner",
})


def _exclusion_key(exclusion: RelationExclusion) -> tuple[str, str, str]:
    kind = str(exclusion.relation_type)
    source, target = exclusion.source_id, exclusion.target_id
    if kind in _SYMMETRIC_CANDIDATE_TYPES and source > target:
        source, target = target, source
    return kind, source, target


def _candidate_pair_key(candidate: RelationCandidate) -> tuple[str, str, str]:
    kind = str(candidate.relation_type)
    source, target = candidate.source_id, candidate.target_id
    if kind in _SYMMETRIC_CANDIDATE_TYPES and source > target:
        source, target = target, source
    return kind, source, target


@dataclass(frozen=True, slots=True)
class CoverUpload:
    """Encoded cover and private original staged alongside a set_cover patch."""

    original_name: str
    original: bytes
    webp: bytes


class ConflictError(ValueError):
    """The supplied revision or an undo's expected field value is stale."""


def _relation_key(relation: Relation) -> tuple[str, str, str]:
    source, target = relation.source_id, relation.target_id
    if relation.type == RelationType.COMPANION_OF and source > target:
        source, target = target, source
    return str(relation.type), source, target


def _root_aliases(config: AtlasConfig, overrides: Mapping[str, Path] | None) -> dict[str, Path]:
    return get_roots({**config.roots, **(overrides or {})})


def validate_config(
    config: AtlasConfig, roots: Mapping[str, Path] | None = None,
) -> ValidationReport:
    """Report invalid references, unsafe paths, duplicate identities, and cycles.

    Binding paths are checked by both alias spelling and resolved location.
    Missing scan directories are permitted so moved or offline projects still
    have editable metadata. Companion edges are deduplicated symmetrically.
    """
    roots = _root_aliases(config, roots)
    errors: list[str] = []

    def unique(label: str, value: str, seen: set[str]) -> None:
        key = value.casefold()
        if key in seen:
            errors.append(f"Duplicate {label}: {value!r}")
        seen.add(key)

    def check_path(path: str) -> Path | None:
        try:
            return resolve_alias_path(path, roots)
        except ValueError as exc:
            errors.append(str(exc))
            return None

    for alias in roots:
        try:
            parse_alias_path(f"{alias}:directory")
        except ValueError:
            errors.append(f"Invalid scan root alias: {alias!r}")

    cluster_ids = {cluster.id for cluster in config.clusters}
    product_ids = {product.id for product in config.products}
    if config.schema_version >= 2 and config.clusters:
        errors.append("Legacy clusters are not permitted in schema_version 2")
    for label, entities in (("cluster", config.clusters), ("product", config.products)):
        ids: set[str] = set()
        for entity in entities:
            unique(f"{label} ID", entity.id, ids)
            try:
                validate_filename(entity.id)
                if entity.cover is not None:
                    validate_relative_path(entity.cover)
            except ValueError as exc:
                errors.append(f"{label.title()} {entity.id!r}: {exc}")

    parents = {c.id: c.parent_id for c in config.clusters}
    for key, parent in parents.items():
        if parent is None:
            continue
        if parent not in parents:
            errors.append(f"Unknown parent cluster {parent!r}")
        elif parents[parent] is not None:
            errors.append(f"Cluster cycle or depth exceeds two levels: {key}")

    display = TopologicalSorter[str]()
    containment = TopologicalSorter[str]()
    for product in config.products:
        parent = product.display_parent_id
        if parent is not None:
            if parent not in product_ids:
                errors.append(f"Unknown display parent {parent!r}")
            display.add(product.id, parent)
        if len(set(product.member_ids)) != len(product.member_ids):
            errors.append(f"Duplicate member in product {product.id!r}")
        for member_id in product.member_ids:
            if member_id not in product_ids:
                errors.append(f"Unknown member {member_id!r} in product {product.id!r}")
            elif member_id == product.id:
                errors.append(f"Self-containment in product {product.id!r}")
            else:
                containment.add(product.id, member_id)
    try:
        display.prepare()
    except CycleError:
        errors.append("Display parent cycle")
    try:
        containment.prepare()
    except CycleError as exc:
        errors.append("Member containment cycle: " + " -> ".join(exc.args[1]))

    binding_ids: set[str] = set()
    binding_paths: dict[str, str] = {}
    locations: dict[Path, str] = {}
    for product in config.products:
        if product.cluster_id is not None and product.cluster_id not in cluster_ids:
            errors.append(f"Unknown cluster {product.cluster_id!r} for product {product.id!r}")
        # In v2, multiple products may share an authorized directory; paths deduplicate within the same product.
        product_paths: set[str] = set()
        product_locations: set[Path] = set()
        for binding in product.bindings:
            unique("binding ID", binding.binding_id, binding_ids)
            location = check_path(binding.path)
            key = binding.path.casefold()
            if config.schema_version >= 2:
                if key in product_paths or (location is not None and location in product_locations):
                    errors.append(f"Duplicate binding path {binding.path!r} in product {product.id!r}")
                product_paths.add(key)
                if location is not None:
                    product_locations.add(location)
            else:
                owner = binding_paths.get(key)
                if location is not None:
                    owner = owner or locations.get(location)
                    locations.setdefault(location, product.id)
                if owner is not None:
                    errors.append(
                        f"Duplicate binding path {binding.path!r} in products {owner!r} and {product.id!r}"
                    )
                binding_paths.setdefault(key, product.id)

    ignored: set[str] = set()
    for path in config.ignored_paths:
        unique("ignored path", path, ignored)
        check_path(path)

    for cluster in config.clusters:
        if cluster.entry_binding_id and cluster.entry_binding_id not in {
            b.binding_id for p in config.products for b in p.bindings
        }:
            errors.append(f"Unknown cluster entry: {cluster.entry_binding_id}")
    if len(set(config.domain_names)) != len(config.domain_names):
        errors.append("Duplicate domain name")
    if len(set(config.partner_names)) != len(config.partner_names):
        errors.append("Duplicate partner name")
    products_by_id = {p.id: p for p in config.products}
    seen_rules: set[str] = set()
    seen_cat_orgs: set[str] = set()
    for rule in config.category_rules:
        unique("category rule", f"{rule.kind}:{rule.name}", seen_rules)
        for pid in rule.pin:
            if pid not in product_ids:
                errors.append(f"Unknown pinned member {pid!r} in {rule.kind}:{rule.name}")
        for pid in rule.hide:
            if pid not in product_ids and not pid.startswith("guide:"):
                errors.append(f"Unknown hidden member {pid!r} in {rule.kind}:{rule.name}")
        if rule.organizer_id is not None:
            org = products_by_id.get(rule.organizer_id)
            if org is None:
                errors.append(f"Unknown organizer {rule.organizer_id!r} in {rule.kind}:{rule.name}")
            elif org.role != "organizer":
                errors.append(f"Category organizer {rule.organizer_id!r} must have role 'organizer'")
            if rule.organizer_id in seen_cat_orgs:
                errors.append(f"Duplicate category organizer {rule.organizer_id!r}")
            seen_cat_orgs.add(rule.organizer_id)
    view_ids: set[str] = set()
    for view in config.views:
        unique("view ID", view.id, view_ids)
        if view.desktop_ids is not None:
            if len(set(view.desktop_ids)) != len(view.desktop_ids) or not set(view.desktop_ids) <= product_ids:
                errors.append(f"Duplicate or unknown desktop member in {view.id}")
        for section in view.sections:
            if section.startswith("product:") and section.removeprefix("product:") not in product_ids:
                errors.append(f"Unknown product section in view {view.id}")
        for query in (view.query, *view.sections.values()):
            if query.cluster_id is not None and query.cluster_id not in cluster_ids:
                errors.append(f"Unknown cluster in view {view.id}")
            for ref in (query.parent_id, query.related_to, query.uses):
                if ref is not None and ref not in product_ids:
                    errors.append(f"Unknown product in view {view.id}")
    allowed_views = {v.id for v in config.views}
    layouts: set[str] = set()
    for item in config.layouts:
        unique("layout", _member_key("layouts", item.model_dump()), layouts)
        if item.space_id is not None:
            if config.schema_version < 2:
                errors.append(f"v2 layout space_id {item.space_id!r} requires schema_version 2")
            if item.space_id == "all:domain":
                if not item.product_id or not item.product_id.startswith("domain:") or not item.product_id.removeprefix("domain:"):
                    errors.append(f"all:domain layout requires domain:<name> key, got {item.product_id!r}")
            elif item.space_id == "all:partner":
                if not item.product_id or not item.product_id.startswith("partner:") or not item.product_id.removeprefix("partner:"):
                    errors.append(f"all:partner layout requires partner:<name> key, got {item.product_id!r}")
            elif item.space_id.startswith(("domain:", "partner:", "card:domain:", "card:partner:")):
                cat_name = item.space_id.rsplit(":", 1)[-1]
                if not cat_name:
                    errors.append(f"Empty category space_id {item.space_id!r}")
                if item.product_id not in product_ids and not (item.product_id and item.product_id.startswith("guide:")):
                    errors.append(f"Unknown layout product {item.product_id!r}")
            elif item.space_id.startswith("tab:"):
                if item.product_id not in product_ids:
                    errors.append(f"Unknown layout product {item.product_id!r}")
                if item.space_id.removeprefix("tab:") not in allowed_views:
                    errors.append(f"Unknown layout tab space {item.space_id!r}")
            elif item.space_id.startswith("inside:"):
                if item.product_id not in product_ids:
                    errors.append(f"Unknown layout product {item.product_id!r}")
                if item.space_id.removeprefix("inside:") not in product_ids:
                    errors.append(f"Unknown layout container space {item.space_id!r}")
            else:
                errors.append(f"Unsupported layout space_id {item.space_id!r}")
        else:
            if item.view_id not in allowed_views:
                errors.append(f"Unknown view {item.view_id}")
            if item.entity_id not in (cluster_ids if item.entity_type == "cluster" else product_ids):
                errors.append(f"Unknown layout target {item.entity_id}")

    edges: set[tuple[str, str, str]] = set()
    graph = TopologicalSorter[str]()
    composition = TopologicalSorter[str]()
    for relation in config.relations:
        kind, source, target = _relation_key(relation)
        edge = kind, source, target
        if edge in edges:
            errors.append(f"Duplicate relation: {edge!r}")
        edges.add(edge)
        if source not in product_ids or target not in product_ids:
            errors.append(f"Unknown product in relation: {edge!r}")
        if source == target:
            errors.append(f"Self-loop in relation: {edge!r}")
        elif kind == RelationType.PART_OF:
            composition.add(source, target)
        elif kind in (RelationType.EVOLVED_FROM, RelationType.FORKED_FROM):
            graph.add(source, target)
    try:
        graph.prepare()
        composition.prepare()
    except CycleError as exc:
        errors.append("Relation cycle: " + " -> ".join(exc.args[1]))

    candidate_ids: set[str] = set()
    for cand in config.relation_candidates:
        unique("relation candidate ID", cand.id, candidate_ids)
        if cand.source_id not in product_ids or cand.target_id not in product_ids:
            errors.append(f"Unknown product in relation candidate {cand.id!r}")
        if cand.source_id == cand.target_id:
            errors.append(f"Self-loop in relation candidate {cand.id!r}")

    exclusion_keys: set[tuple[str, str, str]] = set()
    for exc_item in config.relation_exclusions:
        key = _exclusion_key(exc_item)
        if key in exclusion_keys:
            errors.append(f"Duplicate relation exclusion: {key!r}")
        exclusion_keys.add(key)
        if exc_item.source_id not in product_ids or exc_item.target_id not in product_ids:
            errors.append(f"Unknown product in relation exclusion: {key!r}")
        if exc_item.source_id == exc_item.target_id:
            errors.append(f"Self-loop in relation exclusion: {key!r}")
    return ValidationReport(valid=not errors, errors=errors)


def _read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _revision(raw: bytes | None) -> str:
    return sha256(raw or b"").hexdigest()


def _yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.allow_duplicate_keys = False
    yaml.preserve_quotes = True
    return yaml


def _parse_document(raw: bytes | None) -> tuple[CommentedMap, AtlasConfig, str]:
    source = raw.decode("utf-8-sig") if raw is not None else ""
    document = _yaml().load(source)
    prefix = ""
    if document is None and all(
        not line.strip() or line.lstrip().startswith("#") for line in source.splitlines()
    ):
        document = CommentedMap()
        prefix = source
    if not isinstance(document, CommentedMap):
        raise ValueError("atlas.yaml must contain a YAML mapping")
    return document, AtlasConfig.model_validate(document), prefix


def _serialize_document(document: CommentedMap, prefix: str, raw: bytes | None = None) -> bytes:
    stream = StringIO()
    if prefix:
        stream.write(prefix)
        if not prefix.endswith("\n"):
            stream.write("\n")
    yaml = _yaml()
    for key in _COLLECTIONS:
        sequence = document.get(key)
        if not isinstance(sequence, CommentedSeq) or not sequence or sequence.fa.flow_style():
            continue
        if not sequence.lc.data or key not in (document.lc.data or {}):
            continue
        _, key_column = document.lc.key(key)
        _, dash_column = document.lc.value(key)
        _, item_column = next(iter(sequence.lc.data.values()))
        yaml.indent(sequence=max(2, item_column - key_column), offset=max(0, dash_column - key_column))
        break
    yaml.dump(document, stream)
    updated = stream.getvalue().encode("utf-8")
    if raw and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""):
        updated = updated.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if raw and raw.startswith(b"\xef\xbb\xbf"):
        updated = b"\xef\xbb\xbf" + updated
    return updated


def _member_key(collection: str, entry: JsonValue) -> str:
    if collection in ("ignored_paths", "domain_names", "partner_names"):
        return str(entry)
    if collection == "category_rules":
        rule = CategoryRule.model_validate(entry)
        return repr((rule.kind, rule.name))
    if collection == "layouts":
        item = Layout.model_validate(entry)
        if item.space_id is not None:
            return repr(("v2", item.space_id, item.section, item.product_id))
        return repr((item.view_id, item.section, item.entity_type, item.entity_id))
    if collection == "relations":
        return repr(_relation_key(Relation.model_validate(entry)))
    if collection == "relation_exclusions":
        return repr(_exclusion_key(RelationExclusion.model_validate(entry)))
    record = cast(State, entry)
    return cast(str, record["binding_id" if collection == "bindings" else "id"])


def _key_entries(collection: str, entries: list[JsonValue]) -> State:
    keyed: State = {}
    for entry in entries:
        key = _member_key(collection, entry)
        if collection == "products":
            product = cast(State, entry)
            bindings = cast(list[JsonValue], product["bindings"])
            entry = {**product, "bindings": _key_entries("bindings", bindings)}
        keyed[key] = entry
    return keyed


def _key_config(config: AtlasConfig) -> dict[str, State]:
    data = config.model_dump(mode="json")
    return {collection: _key_entries(collection, data[collection]) for collection in _COLLECTIONS}


def _unkey_member(collection: str, entry: JsonValue) -> JsonValue:
    if collection == "products":
        product = cast(State, entry)
        return {**product, "bindings": list(cast(State, product["bindings"]).values())}
    if collection == "layouts" and isinstance(entry, dict):
        if entry.get("space_id") is not None:
            return {k: v for k, v in entry.items() if k not in ("view_id", "entity_id", "entity_type") and v is not None}
        return {k: v for k, v in entry.items() if k not in ("space_id", "product_id")}
    return entry


def _unkey_config(original: AtlasConfig, keyed: dict[str, State]) -> AtlasConfig:
    data = original.model_dump(mode="json", exclude=set(_COLLECTIONS))
    for collection in _COLLECTIONS:
        data[collection] = [_unkey_member(collection, entry) for entry in keyed[collection].values()]
    return AtlasConfig.model_validate(data)


def _sync_yaml(mapping: CommentedMap, before: State, after: State) -> None:
    """Modify the round-trip tree only where the validated data has changed."""
    for field, value in after.items():
        if before.get(field) == value:
            continue
        if field in _SEQUENCES:
            if field not in mapping:
                mapping[field] = CommentedSeq()
            _sync_sequence(mapping[field], field, cast(State, before[field]), cast(State, value))
        else:
            mapping[field] = value


def _sync_sequence(sequence: CommentedSeq, collection: str, before: State, after: State) -> None:
    for index in range(len(sequence) - 1, -1, -1):
        key = _member_key(collection, sequence[index])
        if key not in after:
            del sequence[index]
    current = {_member_key(collection, entry): entry for entry in sequence}
    for index, (key, value) in enumerate(after.items()):
        if key not in current:
            sequence.insert(index, _unkey_member(collection, value))
        elif isinstance(value, dict):
            _sync_yaml(current[key], cast(State, before[key]), value)


def _field_changes(before: State, after: State, path: tuple[str, ...] = ()) -> Iterator[UndoChange]:
    for key in dict.fromkeys((*before, *after)):
        old, new = before.get(key), after.get(key)
        if isinstance(old, dict) and isinstance(new, dict):
            yield from _field_changes(old, new, (*path, key))
        elif old != new or (key in before) != (key in after):
            index = list(before).index(key) if key not in after else None
            yield UndoChange(
                path=(*path, key), before=old, after=new, index=index,
                before_exists=key in before, after_exists=key in after,
            )


def _reverse_change(state: State, change: UndoChange) -> None:
    parent = state
    for segment in change.path[:-1]:
        nested = parent.get(segment)
        if not isinstance(nested, dict):
            raise ConflictError(f"Cannot undo change to {' / '.join(change.path)}")
        parent = nested
    key = change.path[-1]
    current = key in parent, parent.get(key)
    if current == (change.before_exists, change.before):
        return
    if current != (change.after_exists, change.after):
        raise ConflictError(f"Value changed since the recorded edit: {' / '.join(change.path)}")
    if not change.before_exists:
        del parent[key]
    elif change.index is not None:
        items = list(parent.items())
        items.insert(change.index, (key, change.before))
        parent.clear()
        parent.update(items)
    else:
        parent[key] = change.before


def _summary(changes: list[UndoChange]) -> list[str]:
    items = []
    for change in changes:
        action = "Changed"
        if not change.before_exists:
            action = "Added"
        elif not change.after_exists:
            action = "Removed"
        items.append(f"{action} {' / '.join(change.path)}")
    return items


@contextmanager
def _file_lock(path: Path, timeout: float) -> Iterator[None]:
    """Lock byte zero without truncating or unlinking the shared lock file."""
    with path.open("a+b") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _lock_byte(handle, acquire=True)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for {path}") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            _lock_byte(handle, acquire=False)


def _lock_byte(handle: BinaryIO, *, acquire: bool) -> None:
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        flags = fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN
        fcntl.flock(handle.fileno(), flags)


def _required[T](value: T | None, label: str) -> T:
    if value is None:
        raise ValueError(f"Patch operation requires {label}")
    return value


def note_revision(note: str | None) -> str:
    return "missing" if note is None else sha256(note.encode("utf-8")).hexdigest()


def _effective_partners(prod: Product) -> list[str]:
    if prod.partners is not None:
        return list(prod.partners)
    vals = (prod.client, prod.organization)
    return list(dict.fromkeys(v.strip() for v in vals if v and v.strip()))


def _affected_products_for_category(config: AtlasConfig, kind: str, name: str) -> list[Product]:
    clean = name.strip()
    affected: list[Product] = []
    seen: set[str] = set()
    for p in config.products:
        vals = p.domains if kind == "domain" else _effective_partners(p)
        if clean in vals and p.id not in seen:
            affected.append(p)
            seen.add(p.id)
    for rule in config.category_rules:
        if rule.kind == kind and rule.name == clean and rule.organizer_id:
            org = next((p for p in config.products if p.id == rule.organizer_id), None)
            if org is not None and org.id not in seen:
                affected.append(org)
                seen.add(org.id)
    return affected


def _op_touched_product_ids(config: AtlasConfig, op: PatchOp) -> set[str]:
    touched: set[str] = set()
    if op.product_id:
        touched.add(op.product_id)
    if op.container_id:
        touched.add(op.container_id)
    if op.entity_id and op.entity_type != "cluster":
        touched.add(op.entity_id)
    touched.update(op.product_ids)
    if op.product:
        if any(p.id == op.product.id for p in config.products):
            touched.add(op.product.id)
        touched.update(op.product.member_ids)
    if op.relation:
        touched.add(op.relation.source_id)
        touched.add(op.relation.target_id)
    if op.candidate:
        touched.add(op.candidate.source_id)
        touched.add(op.candidate.target_id)
    if op.candidate_id:
        cand = next((c for c in config.relation_candidates if c.id == op.candidate_id), None)
        if cand:
            touched.add(cand.source_id)
            touched.add(cand.target_id)
    if op.exclusion:
        touched.add(op.exclusion.source_id)
        touched.add(op.exclusion.target_id)
    if op.op == "delete_domain" and op.name:
        touched.update(p.id for p in _affected_products_for_category(config, "domain", op.name))
    elif op.op == "delete_partner" and op.name:
        touched.update(p.id for p in _affected_products_for_category(config, "partner", op.name))
    elif op.op == "rename_category" and op.category_kind and op.name:
        touched.update(p.id for p in _affected_products_for_category(config, op.category_kind, op.name))
    elif op.op in ("delete_desktop", "rename_desktop") and op.view_id:
        view = next((v for v in config.views if v.id == op.view_id and v.desktop_ids is not None), None)
        if view:
            touched.update(view.desktop_ids)
    elif op.op == "reorder_members":
        if op.container_id:
            cont = next((p for p in config.products if p.id == op.container_id), None)
            if cont:
                touched.update(cont.member_ids)
        elif op.view_id:
            view = next((v for v in config.views if v.id == op.view_id and v.desktop_ids is not None), None)
            if view:
                touched.update(view.desktop_ids)
    return touched


def _ai_guard(config: AtlasConfig, op: PatchOp, candidates: set[str], batch_created: set[str] | None = None, *, local_ai: bool = False) -> None:
    """Limit model edits to authorized products and organization ops (fail-closed)."""
    # Local CLI capability is supplied by the caller, never by a JSON patch.
    # V2 catalog edits still pass through the editor, validation and undo log.
    if local_ai and config.schema_version >= 2:
        permissions = {"allow_ai", "allow_publish", "local_only"}
        if permissions.intersection(op.changes or {}) or (
            op.product and permissions.intersection(op.product.model_fields_set)
        ):
            raise ValueError("Local AI cannot change model or publishing permissions")
        return

    def allowed(item: Product) -> bool:
        return local_ai or item.ai_allowed

    created = batch_created or set()
    if any((op.temp_binding_path, op.source_temp_binding_path, op.target_temp_binding_path)):
        raise ValueError("AI cannot supply filesystem bindings")
    if config.schema_version >= 2 and op.op in ("upsert_cluster", "delete_cluster", "move_product"):
        raise ValueError(f"Legacy operation {op.op!r} is disabled in schema_version 2")
    if config.schema_version >= 2 and op.op == "set_cover" and (
        op.entity_type == "cluster" or op.cluster_id is not None
    ):
        raise ValueError("Legacy cluster cover upload is disabled in schema_version 2")
    product = next((p for p in config.products if p.id == op.product_id), None)
    products_by_id = {p.id: p for p in config.products}
    if op.op in ("create_desktop", "add_to_desktop", "remove_from_desktop",
                 "add_domain", "assign_domain", "unassign_domain",
                 "add_partner", "assign_partner", "unassign_partner"):
        if op.product_ids and not all(
            (op.op == "add_to_desktop" and pid in created)
            or ((p := products_by_id.get(pid)) is not None and allowed(p))
            for pid in op.product_ids
        ):
            raise ValueError("AI cannot modify unauthorized products")
        return
    if op.op in ("rename_desktop", "delete_desktop"):
        view = next((v for v in config.views if v.id == op.view_id and v.desktop_ids is not None), None)
        if view is not None and not all((p := products_by_id.get(pid)) is not None and allowed(p) for pid in view.desktop_ids):
            raise ValueError("AI cannot modify a desktop containing unauthorized products")
        return
    if op.op in ("delete_domain", "delete_partner", "rename_category"):
        kind = "domain" if op.op == "delete_domain" else ("partner" if op.op == "delete_partner" else op.category_kind)
        if kind and op.name:
            affected = _affected_products_for_category(config, kind, op.name)
            if not all(allowed(p) for p in affected):
                raise ValueError("AI cannot modify a category affecting unauthorized products")
        return
    if op.op in ("pin_category_member", "hide_category_member", "clear_category_exception"):
        targets = list(op.product_ids) if op.product_ids else ([op.product_id] if op.product_id else [])
        if targets and all(
            (pid.startswith("guide:") and op.op != "pin_category_member")
            or ((p := products_by_id.get(pid)) is not None and allowed(p))
            for pid in targets
        ):
            return
    if op.op == "attach_category_organizer":
        return
    if op.op in ("add_member", "remove_member", "reorder_members"):
        if op.container_id is not None:
            container = products_by_id.get(op.container_id)
            targets = list(op.product_ids) if op.product_ids else ([op.product_id] if op.product_id else [])
            existing_ok = True if op.op != "reorder_members" else all(
                (p := products_by_id.get(pid)) is not None and allowed(p) for pid in (container.member_ids if container else ())
            )
            if (container and allowed(container) and existing_ok and targets
                    and all((p := products_by_id.get(pid)) is not None and allowed(p) for pid in targets)):
                return
        elif op.op == "reorder_members" and op.view_id is not None:
            view = next((v for v in config.views if v.id == op.view_id and v.desktop_ids is not None), None)
            if (view and all((p := products_by_id.get(pid)) is not None and allowed(p) for pid in view.desktop_ids)
                    and all((p := products_by_id.get(pid)) is not None and allowed(p) for pid in op.product_ids)):
                return
    if (op.op == "upsert_product" and op.product and op.product.role == "organizer"
            and op.product.model_fields_set <= {"id", "name", "role", "member_ids"}
            and all(p.id.casefold() != op.product.id.casefold() for p in config.products)
            and all((p := products_by_id.get(pid)) is not None and allowed(p) for pid in op.product.member_ids)):
        return
    if op.op == "admit_product" and op.product_id in candidates and product is None:
        return
    if (op.op == "upsert_cluster" and op.cluster
            and op.cluster.model_fields_set <= {"id", "name"}
            and all(c.id.casefold() != op.cluster.id.casefold() for c in config.clusters)):
        return
    if op.op == "move_product" and product and allowed(product) and any(c.id == op.cluster_id for c in config.clusters):
        return
    if op.op in ("remember_fact", "forget_fact") and product and allowed(product):
        return
    if op.op == "add_tags" and product and allowed(product):
        return
    if op.op == "set_cover" and product and allowed(product) and isinstance(op.cover, str) and op.cover.startswith("thumbs/") and op.cover.endswith(".webp"):
        validate_relative_path(op.cover)
        return
    if op.op == "update_product" and product and allowed(product) and op.changes:
        allowed_fields = {"ai_summary", "progress", "next_step", "project", "subject", "domains",
                          "partners", "owner", "client", "organization"}
        for field in ("owner", "client", "organization"):
            value = op.changes.get(field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"Use a name or null for {field}")
        if set(op.changes) <= allowed_fields:
            if "ai_summary" in op.changes and not (isinstance(op.changes["ai_summary"], str) and op.changes["ai_summary"].strip()):
                raise ValueError("AI summary must be nonempty")
            return
    if op.op in ("add_relation", "remove_relation") and op.relation and op.relation.checked_version is None:
        src = products_by_id.get(op.relation.source_id)
        dst = products_by_id.get(op.relation.target_id)
        if src and dst and allowed(src) and allowed(dst):
            return
    if op.op == "propose_relation_candidate" and op.candidate:
        src = products_by_id.get(op.candidate.source_id)
        dst = products_by_id.get(op.candidate.target_id)
        if src and dst and allowed(src) and allowed(dst):
            return
    if op.op in ("dismiss_relation_candidate", "accept_relation_candidate") and op.candidate_id:
        cand = next((c for c in config.relation_candidates if c.id == op.candidate_id), None)
        if cand:
            src = products_by_id.get(cand.source_id)
            dst = products_by_id.get(cand.target_id)
            if src and dst and allowed(src) and allowed(dst):
                return
    if op.op in ("exclude_relation", "clear_relation_exclusion") and op.exclusion:
        src = products_by_id.get(op.exclusion.source_id)
        dst = products_by_id.get(op.exclusion.target_id)
        if src and dst and allowed(src) and allowed(dst):
            return
    if op.op == "upsert_view" and op.view and op.view.desktop_ids is None and all(v.id != op.view.id for v in config.views):
        return
    raise ValueError(f"AI cannot overwrite manual data or perform {op.op}")


class _PatchEditor:
    """Apply operations to an in-memory catalog and lazily stage note edits."""

    def __init__(self, config: AtlasConfig, data_dir: Path, roots: dict[str, Path], *, local_ai: bool = False) -> None:
        self.local_ai = local_ai
        self.config = config
        self.data_dir = data_dir
        self.roots = roots
        self.old_notes: State = {}
        self.notes: State = {}

    def _product(self, product_id: str, temp_path: str | None = None) -> Product:
        for product in self.config.products:
            if product.id == product_id:
                if temp_path is not None and all(
                    binding.path.casefold() != temp_path.casefold() for binding in product.bindings
                ):
                    raise ValueError(f"Product {product_id!r} does not bind {temp_path!r}")
                return product
        if temp_path is None:
            temp_path = temp_product_binding_path(product_id)
        validate_filename(product_id)
        resolve_alias_path(temp_path, self.roots)
        _, relative = parse_alias_path(temp_path)
        product = Product(
            id=product_id, name=relative.rsplit("/", 1)[-1],
            bindings=[Binding(binding_id=make_binding_id(temp_path), path=temp_path)],
        )
        self._register(product)
        return product

    def _set_note(self, product_id: str, note: str | None) -> None:
        if product_id not in self.old_notes:
            raw = _read_optional(_note_path(product_id, self.data_dir, self.roots))
            if raw is not None:
                self.old_notes[product_id] = raw.decode("utf-8")
        if note is None:
            self.notes.pop(product_id, None)
        else:
            self.notes[product_id] = note

    def _upsert_product(self, value: Product, temp_path: str | None) -> None:
        products = self.config.products
        existing = next((item for item in products if item.id == value.id), None)
        solidifying = existing is None and (temp_path is not None or "__" in value.id)
        if solidifying:
            # A normal product ID can also contain double underscores. It is
            # temporary only when its encoded alias names a configured root.
            alias = value.id.partition("__")[0].replace("%5F", "_")
            solidifying = temp_path is not None or alias in self.roots
        if solidifying or (existing is not None and temp_path is not None):
            existing = self._product(value.id, temp_path)
        if existing is None:
            if self.config.schema_version >= 2 and value.role == "organizer":
                # Newly created organizers must default to closed AI/publish permissions instead of legacy fallback.
                if not ({"local_only", "allow_ai", "allow_publish"} & value.model_fields_set):
                    value = value.model_copy(update={"local_only": True, "allow_ai": False, "allow_publish": False})
                else:
                    updates = {}
                    if "allow_ai" not in value.model_fields_set and "local_only" not in value.model_fields_set:
                        updates["allow_ai"] = False
                    if "allow_publish" not in value.model_fields_set and "local_only" not in value.model_fields_set:
                        updates["allow_publish"] = False
                    if updates:
                        value = value.model_copy(update=updates)
            self._register(value)
            return
        fields = value.model_dump(exclude_unset=True, exclude={"bindings"})
        if "bindings" in value.model_fields_set:
            incoming = {binding.binding_id: binding for binding in value.bindings}
            if len(incoming) != len(value.bindings):
                raise ValueError(f"Duplicate binding ID in product {value.id!r}")
            if solidifying:
                initial = existing.bindings[0]
                if not any(binding.path.casefold() == initial.path.casefold() for binding in incoming.values()):
                    if initial.binding_id in incoming:
                        raise ValueError(f"Initial binding ID already used in product {value.id!r}")
                    incoming[initial.binding_id] = initial
            # Keep the relative order of retained bindings and append new ones.
            order = dict.fromkeys([*(binding.binding_id for binding in existing.bindings), *incoming])
            fields["bindings"] = [incoming[key] for key in order if key in incoming]
        products[products.index(existing)] = Product.model_validate({**existing.model_dump(), **fields})

    def _register(self, product: Product) -> None:
        if self.local_ai and self.config.schema_version >= 2:
            product.local_only = True
            product.allow_ai = product.allow_publish = False
        self.config.products.append(product)
        if self.config.schema_version >= 2:
            return
        first = next((v for v in self.config.views if v.desktop_ids is not None), None)
        if first is not None and product.id not in first.desktop_ids:
            first.desktop_ids.append(product.id)

    def _ensure_desktop(self) -> View:
        config = self.config
        existing = next((v for v in config.views if v.desktop_ids is not None), None)
        home = next((v for v in config.views if v.id == "home"), None)
        if existing:
            if home and home.desktop_ids is not None:
                return home
            return existing
        if home is None:
            home = View(id="home", name="Tab一")
            config.views.append(home)
        if home.name == "主桌面":
            home.name = "Tab一"
        home.desktop_ids = [p.id for p in config.products]
        return home

    def apply(self, operation: PatchOp) -> None:
        """Stage one operation. Validate cross-references after the whole batch."""
        config = self.config
        action = operation.op
        if action in ("create_desktop", "rename_desktop", "delete_desktop", "add_to_desktop", "remove_from_desktop"):
            key = _required(operation.view_id, "view_id")
            view = next((v for v in config.views if v.id == key), None)
            if action in ("add_to_desktop", "remove_from_desktop") and (
                not operation.product_ids or not set(operation.product_ids) <= {p.id for p in config.products}
            ):
                raise ValueError("未指定有效的项目")
            if action in ("create_desktop", "rename_desktop"):
                name = _required(operation.name, "name").strip()
                if not name or any(v.desktop_ids is not None and v.name == name and v.id != key for v in config.views):
                    raise ValueError("Tab 名称为空或已存在")
            if action == "create_desktop":
                if view or key == "home":
                    raise ValueError("Tab ID 已存在")
                # Preserve the old home layout and materialize its membership on first edit.
                self._ensure_desktop()
                if any(v.desktop_ids is not None and v.name == name for v in config.views):
                    raise ValueError("Tab 名称已存在")
                config.views.append(View(id=key, name=name, desktop_ids=list(dict.fromkeys(operation.product_ids))))
                return
            if key == "home" and not any(v.desktop_ids is not None for v in config.views):
                view = self._ensure_desktop()
            if view is None or view.desktop_ids is None:
                raise ValueError("未知 Tab")
            if action == "delete_desktop":
                config.views.remove(view)
                if not any(v.desktop_ids is not None for v in config.views):
                    config.views.append(View(id="home", name="Tab一", desktop_ids=[]))
                tab_space = f"tab:{key}"
                config.layouts = [l for l in config.layouts if l.view_id != key and l.space_id != tab_space]
            elif action == "rename_desktop":
                view.name = name
            elif action == "add_to_desktop":
                if operation.index is not None:
                    pos = min(operation.index, len(view.desktop_ids))
                    for pid in operation.product_ids:
                        if pid not in view.desktop_ids:
                            view.desktop_ids.insert(pos, pid)
                            pos += 1
                else:
                    view.desktop_ids = list(dict.fromkeys([*view.desktop_ids, *operation.product_ids]))
            else:
                removed = set(operation.product_ids)
                view.desktop_ids = [pid for pid in view.desktop_ids if pid not in removed]
                tab_space = f"tab:{key}"
                config.layouts = [l for l in config.layouts if not (
                    (l.view_id == key and l.entity_type == "product" and l.entity_id in removed)
                    or (l.space_id == tab_space and l.product_id in removed)
                )]
            return
        if action in ("add_member", "remove_member", "reorder_members"):
            if config.schema_version < 2:
                raise ValueError("Member operations require schema_version 2")
            if action == "reorder_members" and operation.view_id is not None and operation.container_id is None:
                view = next((v for v in config.views if v.id == operation.view_id and v.desktop_ids is not None), None)
                if view is None:
                    raise ValueError(f"Unknown desktop {operation.view_id!r}")
                if (len(operation.product_ids) != len(view.desktop_ids)
                        or set(operation.product_ids) != set(view.desktop_ids)):
                    raise ValueError("reorder_members must be a permutation of existing desktop members")
                view.desktop_ids = list(operation.product_ids)
                return
            container_id = _required(operation.container_id, "container_id")
            container = next((p for p in config.products if p.id == container_id), None)
            if container is None:
                raise ValueError(f"Unknown container {container_id!r}")
            targets = list(operation.product_ids) if operation.product_ids else ([operation.product_id] if operation.product_id else [])
            if action == "reorder_members":
                if len(targets) != len(container.member_ids) or set(targets) != set(container.member_ids):
                    raise ValueError("reorder_members must be a permutation of existing container members")
                container.member_ids = list(targets)
                return
            if not targets:
                raise ValueError(f"{action} requires product_id or product_ids")
            known_ids = {p.id for p in config.products}
            if not set(targets) <= known_ids:
                raise ValueError("Unknown member product")
            if action == "add_member":
                if operation.index is not None:
                    pos = min(operation.index, len(container.member_ids))
                    for pid in targets:
                        if pid not in container.member_ids:
                            container.member_ids.insert(pos, pid)
                            pos += 1
                else:
                    container.member_ids = list(dict.fromkeys([*container.member_ids, *targets]))
            else:
                removed = set(targets)
                container.member_ids = [mid for mid in container.member_ids if mid not in removed]
                inside_space = f"inside:{container_id}"
                config.layouts = [l for l in config.layouts if not (
                    l.space_id == inside_space and l.product_id in removed
                )]
            return
        if action in ("add_domain", "delete_domain", "assign_domain", "unassign_domain"):
            name = _required(operation.name, "name").strip()
            if not name or name in ("项目", "未分类", "全部领域"):
                raise ValueError("请输入具体领域名称")
            if action in ("assign_domain", "unassign_domain") and not operation.product_ids:
                raise ValueError("未指定领域关联的项目")
            if action == "delete_domain":
                has_rule = any(r.kind == "domain" and r.name == name for r in config.category_rules)
                if name not in config.domain_names and not has_rule and not any(name in p.domains for p in config.products):
                    raise ValueError("未知领域")
                config.domain_names = [d for d in config.domain_names if d != name]
                config.category_rules = [r for r in config.category_rules if not (r.kind == "domain" and r.name == name)]
                config.layouts = [l for l in config.layouts if not (
                    l.space_id in (f"domain:{name}", f"card:domain:{name}")
                    or (l.space_id == "all:domain" and l.product_id == f"domain:{name}")
                )]
            elif action != "unassign_domain" and name not in config.domain_names:
                config.domain_names.append(name)
            targets = set(operation.product_ids)
            if not targets <= {p.id for p in config.products}:
                raise ValueError("未知项目")
            for product in config.products:
                if action == "delete_domain" or (action == "unassign_domain" and product.id in targets):
                    if name in product.domains:
                        product.domains = [d for d in product.domains if d != name]
                        if not product.domains and action == "unassign_domain":
                            product.domains_cleared = True
                elif action == "assign_domain" and product.id in targets:
                    if name not in product.domains:
                        product.domains.append(name)
                    product.domains_cleared = False
            return
        if action in ("add_partner", "delete_partner", "assign_partner", "unassign_partner"):
            name = _required(operation.name, "name").strip()
            if not name or name in ("未填写", "全部合作方"):
                raise ValueError("请输入具体合作方名称")
            if action in ("assign_partner", "unassign_partner") and not operation.product_ids:
                raise ValueError("未指定合作方关联的项目")

            def _init_partners(prod: Product) -> list[str]:
                if prod.partners is not None:
                    return list(prod.partners)
                vals = (prod.client, prod.organization)
                return list(dict.fromkeys(v.strip() for v in vals if v and v.strip()))

            if action == "delete_partner":
                has_rule = any(r.kind == "partner" and r.name == name for r in config.category_rules)
                has_prod = any(name in _init_partners(p) for p in config.products)
                if name not in config.partner_names and not has_rule and not has_prod:
                    raise ValueError("未知合作方")
                config.partner_names = [v for v in config.partner_names if v != name]
                config.category_rules = [r for r in config.category_rules if not (r.kind == "partner" and r.name == name)]
                config.layouts = [l for l in config.layouts if not (
                    l.space_id in (f"partner:{name}", f"card:partner:{name}")
                    or (l.space_id == "all:partner" and l.product_id == f"partner:{name}")
                )]
            elif action != "unassign_partner" and name not in config.partner_names:
                config.partner_names.append(name)
            targets = set(operation.product_ids)
            if not targets <= {p.id for p in config.products}:
                raise ValueError("未知项目")
            for product in config.products:
                if action == "delete_partner" or (action == "unassign_partner" and product.id in targets):
                    cur = _init_partners(product)
                    if name in cur or action == "unassign_partner":
                        product.partners = [v for v in cur if v != name]
                elif action == "assign_partner" and product.id in targets:
                    cur = _init_partners(product)
                    if name not in cur:
                        cur.append(name)
                    product.partners = cur
            return
        if action == "rename_category":
            kind = _required(operation.category_kind, "category_kind")
            old_name = _required(operation.name, "name").strip()
            new_name = _required(operation.new_name, "new_name").strip()
            reserved = {"项目", "未分类", "全部领域"} if kind == "domain" else {"未填写", "全部合作方"}
            if not old_name or not new_name or new_name in reserved:
                raise ValueError("请输入有效的分类名称")
            if old_name == new_name:
                raise ValueError("新分类名称与原名称相同")

            def _prod_partners(prod: Product) -> list[str]:
                if prod.partners is not None:
                    return list(prod.partners)
                vals = (prod.client, prod.organization)
                return list(dict.fromkeys(v.strip() for v in vals if v and v.strip()))

            existing_names: set[str] = set(config.domain_names if kind == "domain" else config.partner_names)
            existing_names.update(r.name for r in config.category_rules if r.kind == kind)
            for p in config.products:
                existing_names.update(p.domains if kind == "domain" else _prod_partners(p))
            if old_name not in existing_names:
                raise ValueError(f"未知分类：{old_name}")
            if new_name in existing_names:
                raise ValueError(f"分类名称已存在，不能重名合并：{new_name}")

            if kind == "domain":
                config.domain_names = [new_name if d == old_name else d for d in config.domain_names]
                for p in config.products:
                    if old_name in p.domains:
                        p.domains = list(dict.fromkeys(new_name if d == old_name else d for d in p.domains))
            else:
                config.partner_names = [new_name if v == old_name else v for v in config.partner_names]
                for p in config.products:
                    cur = _prod_partners(p)
                    if old_name in cur:
                        p.partners = list(dict.fromkeys(new_name if v == old_name else v for v in cur))
            for rule in config.category_rules:
                if rule.kind == kind and rule.name == old_name:
                    rule.name = new_name
                    if rule.organizer_id:
                        org = next((p for p in config.products if p.id == rule.organizer_id), None)
                        if org is not None:
                            org.name = new_name
            old_desk, new_desk = f"{kind}:{old_name}", f"{kind}:{new_name}"
            old_card, new_card = f"card:{kind}:{old_name}", f"card:{kind}:{new_name}"
            all_space = f"all:{kind}"
            for l in config.layouts:
                if l.space_id == old_desk:
                    l.space_id = new_desk
                elif l.space_id == old_card:
                    l.space_id = new_card
                elif l.space_id == all_space and l.product_id == old_desk:
                    l.product_id = new_desk
            return
        if action in ("pin_category_member", "hide_category_member", "clear_category_exception"):
            if config.schema_version < 2:
                raise ValueError("Category exception operations require schema_version 2")
            kind = _required(operation.category_kind, "category_kind")
            name = _required(operation.name, "name").strip()
            targets = list(operation.product_ids) if operation.product_ids else ([operation.product_id] if operation.product_id else [])
            if not name or not targets:
                raise ValueError("请指定分类名称与成员 ID")
            known_ids = {p.id for p in config.products}
            for pid in targets:
                if pid not in known_ids and not (action != "pin_category_member" and pid.startswith("guide:")):
                    raise ValueError(f"未知成员：{pid}")
            rule = next((r for r in config.category_rules if r.kind == kind and r.name == name), None)
            if rule is None and action != "clear_category_exception":
                rule = CategoryRule(kind=kind, name=name)
                config.category_rules.append(rule)
            if rule is None:
                return
            if action == "pin_category_member":
                target_set = set(targets)
                rule.hide = [pid for pid in rule.hide if pid not in target_set]
                if operation.index is not None:
                    pos = min(operation.index, len(rule.pin))
                    for pid in targets:
                        if pid not in rule.pin:
                            rule.pin.insert(pos, pid)
                            pos += 1
                else:
                    rule.pin = list(dict.fromkeys([*rule.pin, *targets]))
            elif action == "hide_category_member":
                target_set = set(targets)
                rule.pin = [pid for pid in rule.pin if pid not in target_set]
                rule.hide = list(dict.fromkeys([*rule.hide, *targets]))
                cat_spaces = {f"{kind}:{name}", f"card:{kind}:{name}"}
                config.layouts = [l for l in config.layouts if not (
                    l.space_id in cat_spaces and l.product_id in target_set
                )]
            else:
                target_set = set(targets)
                rule.pin = [pid for pid in rule.pin if pid not in target_set]
                rule.hide = [pid for pid in rule.hide if pid not in target_set]
            if not rule.pin and not rule.hide and rule.organizer_id is None:
                config.category_rules.remove(rule)
            return
        if action == "attach_category_organizer":
            if config.schema_version < 2:
                raise ValueError("Category organizer attachment requires schema_version 2")
            kind = _required(operation.category_kind, "category_kind")
            name = _required(operation.name, "name").strip()
            if not name:
                raise ValueError("请输入具体分类名称")
            rule = next((r for r in config.category_rules if r.kind == kind and r.name == name), None)
            if rule is not None and rule.organizer_id is not None:
                return
            used = {p.id.casefold() for p in config.products}
            if operation.product_id:
                org_id = operation.product_id
                if org_id.casefold() in used:
                    raise ValueError(f"不能绑定已有项目 ID {org_id!r} 作为分类详情记录")
            else:
                base = f"cat-{kind}-{sha256(name.encode('utf-8')).hexdigest()[:8]}"
                org_id = base
                idx = 2
                while org_id.casefold() in used:
                    org_id = f"{base}-{idx}"
                    idx += 1
            validate_filename(org_id)
            config.products.append(Product(
                id=org_id, name=name, role="organizer", status=None,
                local_only=True, allow_ai=False, allow_publish=False,
            ))
            if rule is None:
                rule = CategoryRule(kind=kind, name=name, organizer_id=org_id)
                config.category_rules.append(rule)
            else:
                rule.organizer_id = org_id
            return
        if action == "upsert_view":
            view = _required(operation.view, "view")
            if view.desktop_ids is not None or any(v.id == view.id and v.desktop_ids is not None for v in config.views):
                raise ValueError("请通过 Tab 操作修改桌面")
            for index, current in enumerate(config.views):
                if current.id == view.id:
                    config.views[index] = view
                    return
            config.views.append(view)
            return
        if action == "delete_view":
            key = _required(operation.view_id, "view_id")
            if any(v.id == key and v.desktop_ids is not None for v in config.views):
                raise ValueError("请通过 Tab 操作删除桌面")
            config.views = [v for v in config.views if v.id != key]
            config.layouts = [l for l in config.layouts if l.view_id != key]
            return
        if action in {"set_layout", "clear_layout"}:
            item = _required(operation.layout, "layout")
            if item.space_id is not None and config.schema_version < 2:
                raise ValueError("v2 space_id layout requires schema_version 2")
            key = _member_key("layouts", item.model_dump())
            existing = next((l for l in config.layouts if _member_key("layouts", l.model_dump()) == key), None)
            if existing:
                if action == "clear_layout":
                    config.layouts.remove(existing)
                else:
                    config.layouts[config.layouts.index(existing)] = existing.model_copy(
                        update=item.model_dump(exclude_unset=True),
                    )
            elif action == "set_layout":
                if item.space_id is not None and item.product_id is not None:
                    if item.space_id not in ("all:domain", "all:partner") and not item.product_id.startswith("guide:"):
                        self._product(item.product_id)
                elif item.entity_type == "product" and item.entity_id is not None:
                    self._product(item.entity_id)
                config.layouts.append(item)
            return
        if action == "check_dependency":
            relation = _required(operation.relation, "relation")
            edge = next((e for e in config.relations if _relation_key(e) == _relation_key(relation)), None)
            if edge is None or edge.type != RelationType.USES:
                raise ValueError("Unknown dependency")
            edge.checked_version = relation.checked_version
            return
        if action == "upsert_cluster":
            if config.schema_version >= 2:
                raise ValueError("Legacy upsert_cluster is disabled in schema_version 2; use product/organizer operations")
            cluster = _required(operation.cluster, "cluster")
            for index, current in enumerate(config.clusters):
                if current.id == cluster.id:
                    fields = cluster.model_dump(exclude_unset=True)
                    config.clusters[index] = Cluster.model_validate({**current.model_dump(), **fields})
                    break
            else:
                config.clusters.append(cluster)
            return
        if action == "delete_cluster":
            if config.schema_version >= 2:
                raise ValueError("Legacy delete_cluster is disabled in schema_version 2; use delete_product")
            cluster_id = _required(operation.cluster_id, "cluster_id")
            config.layouts = [l for l in config.layouts if (l.entity_type, l.entity_id) != ("cluster", cluster_id)]
            config.clusters = [cluster for cluster in config.clusters if cluster.id != cluster_id]
            return
        if action == "upsert_product":
            self._upsert_product(_required(operation.product, "product"), operation.temp_binding_path)
            return
        if action == "propose_relation_candidate":
            cand = _required(operation.candidate, "candidate")
            pair_key = _candidate_pair_key(cand)
            for exc_item in config.relation_exclusions:
                if _exclusion_key(exc_item) == pair_key and (
                    exc_item.evidence_signature is None
                    or cand.evidence_signature is None
                    or exc_item.evidence_signature == cand.evidence_signature
                ):
                    raise ValueError(f"Relation candidate {cand.id!r} matches a persisted exclusion")
            for idx, existing in enumerate(config.relation_candidates):
                if existing.id == cand.id:
                    config.relation_candidates[idx] = cand
                    return
            config.relation_candidates.append(cand)
            return
        if action == "dismiss_relation_candidate":
            cid = _required(operation.candidate_id, "candidate_id")
            cand = next((c for c in config.relation_candidates if c.id == cid), None)
            if cand is None:
                raise ValueError(f"Unknown relation candidate {cid!r}")
            config.relation_candidates = [c for c in config.relation_candidates if c.id != cid]
            exc_item = RelationExclusion(
                source_id=cand.source_id, target_id=cand.target_id,
                relation_type=cand.relation_type, reason=operation.reason,
                evidence_signature=cand.evidence_signature,
            )
            key = _exclusion_key(exc_item)
            config.relation_exclusions = [e for e in config.relation_exclusions if _exclusion_key(e) != key]
            config.relation_exclusions.append(exc_item)
            return
        if action == "accept_relation_candidate":
            cid = _required(operation.candidate_id, "candidate_id")
            cand = next((c for c in config.relation_candidates if c.id == cid), None)
            if cand is None:
                raise ValueError(f"Unknown relation candidate {cid!r}")
            config.relation_candidates = [c for c in config.relation_candidates if c.id != cid]
            rtype = cand.relation_type
            if isinstance(rtype, RelationType) or rtype in {t.value for t in RelationType}:
                rel = Relation(
                    source_id=cand.source_id, target_id=cand.target_id,
                    type=RelationType(rtype), source_kind="ai_confirmed", note=cand.reason,
                )
                key = _relation_key(rel)
                if all(_relation_key(r) != key for r in config.relations):
                    config.relations.append(rel)
            elif rtype == "same_subject":
                val = cand.suggested_value
                if not val:
                    raise ValueError("same_subject candidate requires suggested_value")
                for p in config.products:
                    if p.id in (cand.source_id, cand.target_id):
                        p.subject = val
            elif rtype == "same_project":
                val = cand.suggested_value
                if not val:
                    raise ValueError("same_project candidate requires suggested_value")
                for p in config.products:
                    if p.id in (cand.source_id, cand.target_id):
                        p.project = val
            elif rtype == "same_partner":
                val = cand.suggested_value
                if not val:
                    raise ValueError("same_partner candidate requires suggested_value")
                if val not in config.partner_names:
                    config.partner_names.append(val)
                for p in config.products:
                    if p.id in (cand.source_id, cand.target_id):
                        cur = _effective_partners(p)
                        if val not in cur:
                            cur.append(val)
                        p.partners = cur
            return
        if action == "exclude_relation":
            exc_item = _required(operation.exclusion, "exclusion")
            key = _exclusion_key(exc_item)
            if isinstance(exc_item.relation_type, RelationType) or exc_item.relation_type in {t.value for t in RelationType}:
                rel_key = _relation_key(Relation(
                    source_id=exc_item.source_id, target_id=exc_item.target_id,
                    type=RelationType(exc_item.relation_type),
                ))
                config.relations = [r for r in config.relations if _relation_key(r) != rel_key]
            config.relation_candidates = [c for c in config.relation_candidates if _candidate_pair_key(c) != key]
            config.relation_exclusions = [e for e in config.relation_exclusions if _exclusion_key(e) != key]
            config.relation_exclusions.append(exc_item)
            return
        if action == "clear_relation_exclusion":
            exc_item = _required(operation.exclusion, "exclusion")
            key = _exclusion_key(exc_item)
            config.relation_exclusions = [e for e in config.relation_exclusions if _exclusion_key(e) != key]
            return
        if action in {"add_relation", "remove_relation"}:
            relation = _required(operation.relation, "relation")
            if action == "add_relation":
                source_path = operation.source_temp_binding_path
                target_path = operation.target_temp_binding_path
                if operation.temp_binding_path is not None:
                    known = {product.id for product in config.products}
                    if operation.product_id == relation.target_id or (
                        operation.product_id is None and relation.source_id in known and relation.target_id not in known
                    ):
                        target_path = target_path or operation.temp_binding_path
                    else:
                        source_path = source_path or operation.temp_binding_path
                self._product(relation.source_id, source_path)
                self._product(relation.target_id, target_path)
                config.relations.append(relation)
            else:
                key = _relation_key(relation)
                config.relations = [item for item in config.relations if _relation_key(item) != key]
            return
        if action in {"ignore_path", "unignore_path"}:
            path = _required(operation.path, "path")
            resolve_alias_path(path, self.roots)
            if action == "ignore_path":
                if all(item.casefold() != path.casefold() for item in config.ignored_paths):
                    config.ignored_paths.append(path)
            else:
                config.ignored_paths = [item for item in config.ignored_paths if item.casefold() != path.casefold()]
            return
        if action == "set_cover" and (operation.entity_type == "cluster" or operation.cluster_id is not None):
            if config.schema_version >= 2:
                raise ValueError("Legacy cluster cover upload is disabled in schema_version 2; upload to product/organizer ID")
            self._require_value(operation, "cover")
            cluster_id = _required(operation.cluster_id or operation.entity_id, "cluster_id")
            for cluster in config.clusters:
                if cluster.id == cluster_id:
                    cluster.cover = operation.cover
                    return
            raise ValueError(f"Unknown cluster {cluster_id!r}")

        product_id = _required(operation.product_id or operation.entity_id, "product_id")
        if action == "delete_product":
            if any(product.id == product_id for product in config.products):
                inside_space = f"inside:{product_id}"
                config.layouts = [l for l in config.layouts if (
                    (l.entity_type, l.entity_id) != ("product", product_id)
                    and l.product_id != product_id
                    and l.space_id != inside_space
                )]
                for view in config.views:
                    if view.desktop_ids is not None and product_id in view.desktop_ids:
                        view.desktop_ids.remove(product_id)
                for p in config.products:
                    if product_id in p.member_ids:
                        p.member_ids.remove(product_id)
                remaining_rules = []
                for rule in config.category_rules:
                    rule.pin = [pid for pid in rule.pin if pid != product_id]
                    rule.hide = [pid for pid in rule.hide if pid != product_id]
                    if rule.organizer_id == product_id:
                        rule.organizer_id = None
                    if rule.pin or rule.hide or rule.organizer_id is not None:
                        remaining_rules.append(rule)
                config.category_rules = remaining_rules
                config.products = [product for product in config.products if product.id != product_id]
                config.relations = [
                    item for item in config.relations if product_id not in (item.source_id, item.target_id)
                ]
                config.relation_candidates = [
                    item for item in config.relation_candidates if product_id not in (item.source_id, item.target_id)
                ]
                config.relation_exclusions = [
                    item for item in config.relation_exclusions if product_id not in (item.source_id, item.target_id)
                ]
                self._set_note(product_id, None)
            return

        if action == "admit_product" and any(p.id == product_id for p in config.products):
            raise ConflictError("Already registered")
        product = self._product(product_id, operation.temp_binding_path)
        match action:
            case "admit_product":
                if config.schema_version >= 2 and operation.cluster_id is not None:
                    raise ValueError("Legacy cluster_id on admit_product is disabled in schema_version 2; use add_member")
                product.cluster_id = operation.cluster_id
                product.local_only = True
                product.allow_ai = product.allow_publish = False
                product.tags = list(dict.fromkeys(operation.tags or []))
                if config.schema_version >= 2:
                    first = next((v for v in config.views if v.desktop_ids is not None), None)
                    if first is not None and product.id not in first.desktop_ids:
                        first.desktop_ids.append(product.id)
            case "add_tags":
                product.tags = list(dict.fromkeys([*product.tags, *_required(operation.tags, "tags")]))
            case "move_product":
                if config.schema_version >= 2:
                    raise ValueError("Legacy move_product is disabled in schema_version 2; use add_member / remove_member")
                self._require_value(operation, "cluster_id")
                product.cluster_id = operation.cluster_id
            case "remember_fact" | "forget_fact":
                fact = _required(operation.fact, "fact")
                previous = operation.previous_fact
                if action == "forget_fact":
                    if previous is not None or fact not in product.background:
                        raise ValueError("请指定一条已有的项目背景")
                    product.background.remove(fact)
                elif previous is not None:
                    if previous not in product.background:
                        raise ValueError("项目背景已变化，请核对原文")
                    product.background[product.background.index(previous)] = fact
                    product.background = list(dict.fromkeys(product.background))
                elif fact not in product.background:
                    product.background.append(fact)
            case "update_product":
                changes = ProductUpdate.model_validate(_required(operation.changes, "changes"))
                patch_fields = changes.model_dump(exclude_unset=True)
                if "domains" in patch_fields:
                    patch_fields["domains_cleared"] = len(patch_fields["domains"] or []) == 0
                updated = Product.model_validate({**product.model_dump(), **patch_fields})
                config.products[config.products.index(product)] = updated
            case "add_binding":
                product.bindings.append(_required(operation.binding, "binding"))
            case "remove_binding":
                binding_id = _required(operation.binding_id, "binding_id")
                product.bindings = [binding for binding in product.bindings if binding.binding_id != binding_id]
            case "set_note":
                self._require_value(operation, "note")
                self._set_note(product_id, operation.note)
            case "set_cover":
                self._require_value(operation, "cover")
                product.cover = operation.cover

    @staticmethod
    def _require_value(operation: PatchOp, field: str) -> None:
        if field not in operation.model_fields_set:
            raise ValueError(f"Patch operation {operation.op!r} requires {field}")


def _note_path(product_id: str, data_dir: Path, roots: dict[str, Path]) -> Path:
    validate_filename(product_id)
    return runtime_path(data_dir / "notes" / f"{product_id}.md", data_dir, roots)


class AtlasStore:
    """Read and mutate one Atlas runtime directory.

    Construction and loading are side-effect free. ``initialize`` or the first
    changing patch creates the layout. The shared lock spans revision checking,
    validation, note and history writes, and the final YAML replacement.
    """

    def __init__(
        self, data_dir: str | Path | None = None, *,
        roots: Mapping[str, str | Path] | None = None, lock_timeout: float = 10.0,
    ) -> None:
        """Select a runtime directory and optional scan-root overrides."""
        self.data_dir = Path(data_dir if data_dir is not None else get_data_dir()).resolve()
        self.roots = {alias: Path(path) for alias, path in (roots or {}).items()}
        self.lock_timeout = lock_timeout
        self._cached_config: tuple[bytes | None, AtlasConfig] | None = None
        self.config_path = self.data_dir / "atlas.yaml"
        self.lock_path = self.data_dir / "atlas.yaml.lock"
        self.notes_dir = self.data_dir / "notes"
        self.covers_dir = self.data_dir / "covers"
        self.originals_dir = self.covers_dir / "originals"
        self.cache_dir = self.data_dir / "cache"
        self.thumbs_dir = self.data_dir / "thumbs"
        self.dist_web_dir = self.data_dir / "dist-web"
        self.guide_path = self.data_dir / "AGENT_GUIDE.md"
        self.undo_log_path = self.cache_dir / "undo_log.json"

    def _raw_config(self) -> bytes | None:
        return _read_optional(runtime_path(self.config_path, self.data_dir, get_roots(self.roots)))

    def load(self) -> tuple[AtlasConfig, str]:
        """Read the config and SHA-256 of its exact bytes, without creating files.

        A missing catalog is empty and has the SHA-256 of an empty byte string.
        """
        raw = self._raw_config()
        cached = self._cached_config
        if cached is not None and cached[0] == raw:
            return cached[1].model_copy(deep=True), _revision(raw)
        _, config, _ = _parse_document(raw)
        self._cached_config = (raw, config.model_copy(deep=True))
        return config, _revision(raw)

    def validate_config(self, config: AtlasConfig | None = None) -> ValidationReport:
        """Validate the supplied configuration or the store's current catalog."""
        if config is None:
            config, _ = self.load()
        return validate_config(config, self.roots)

    @contextmanager
    def _locked(self, expected_revision: str | None) -> Iterator[None]:
        # Read configured roots before creating the lock. Read the catalog again
        # under the lock before using its contents or checking its revision.
        raw = self._raw_config()
        self._check_revision(raw, expected_revision)
        _, config, _ = _parse_document(raw)
        roots = _root_aliases(config, self.roots)
        ensure_outside_roots(self.data_dir, roots)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with _file_lock(runtime_path(self.lock_path, self.data_dir, roots), self.lock_timeout):
            yield

    @staticmethod
    def _check_revision(raw: bytes | None, expected_revision: str | None) -> None:
        if expected_revision is not None and expected_revision != _revision(raw):
            raise ConflictError(f"Expected revision {expected_revision}, found {_revision(raw)}")

    def _layout(self, roots: dict[str, Path]) -> None:
        for directory in self._check_layout(roots):
            directory.mkdir(parents=True, exist_ok=True)

    def _stage_guide(self, files: dict[Path, bytes | None], roots: dict[str, Path]) -> None:
        path = runtime_path(self.guide_path, self.data_dir, roots)
        # Upgrade only exact previously generated guide templates. Preserve any hand-written edits.
        previous = _read_optional(path)
        known_templates = {
            "d27764f24645cbdbc9744c2a8fc08df26b0405bd6ead567231e0ff85a7fe6702",
            "c25c59945216bb654887afd3abb416b385c0c3228fa24dc219ce23069ec82b41",
            "6e89551d92a6c2f18962ffed18ad15332bcd2d321b8e01afe48240250711447a",
            "ed5f2ee4e2804a4651a4f2ca16c162a35c34e4d6be102d0cbd5b547f15e94eac",
            "aedf16058ef9a9ae39e40a1b7fe7165801695e25a4aca06fb9cd520f0dbe3406",
            "a81c82cfa62aaf4c959c19bcb40352df3b6717a616d8810bef8c3532554a2233",
            "375e95023d0cbb58a3e77a5eecfe90a4d5caba0ea30b280f96df5c2a14c00580",
        }
        if previous is None or _revision(previous.replace(b"\r\n", b"\n")) in known_templates:
            files[path] = AGENT_GUIDE.encode("utf-8")

    def initialize(self, expected_revision: str | None = None) -> str:
        """Create the runtime layout and guide, preserving an existing catalog.

        New catalogs initialize as schema_version 2 with a default Tab一 desktop.
        """
        with self._locked(expected_revision):
            raw = self._raw_config()
            self._check_revision(raw, expected_revision)
            _, config, _ = _parse_document(raw)
            self.validate_config(config).raise_for_errors()
            roots = _root_aliases(config, self.roots)
            files: dict[Path, bytes | None] = {}
            self._stage_guide(files, roots)
            original = raw
            if raw is None:
                doc = CommentedMap({"schema_version": 2})
                for key in _COLLECTIONS:
                    if key == "views":
                        doc[key] = CommentedSeq([CommentedMap({"id": "home", "name": "Tab一", "desktop_ids": CommentedSeq()})])
                    else:
                        doc[key] = CommentedSeq()
                raw = _serialize_document(doc, "")
                files[self.config_path] = raw
            self._commit(files, roots, original)
            return _revision(raw)

    def apply_patch(
        self, patch: PatchDocument | Mapping[str, object],
        expected_revision: str | None = None, dry_run: bool = False,
        *, cover_upload: CoverUpload | None = None, require_revision: bool = False,
        scope_products: set[str] | None = None, scope_ops: set[str] | None = None,
        local_ai: bool = False,
    ) -> ApplyResult:
        """Apply and validate a batch, or preview its changes without writing."""
        patch = PatchDocument.model_validate(patch).model_copy(deep=True)
        if require_revision and not dry_run and expected_revision is None:
            raise ValueError("expected_revision is required")
        if dry_run:
            return self._apply(
                patch, expected_revision, dry_run=True, cover_upload=cover_upload,
                scope_products=scope_products, scope_ops=scope_ops, local_ai=local_ai,
            )
        with self._locked(expected_revision):
            return self._apply(
                patch, expected_revision, dry_run=False, cover_upload=cover_upload,
                scope_products=scope_products, scope_ops=scope_ops, local_ai=local_ai,
            )

    def _apply(
        self, patch: PatchDocument, expected_revision: str | None, dry_run: bool,
        cover_upload: CoverUpload | None = None,
        scope_products: set[str] | None = None, scope_ops: set[str] | None = None,
        local_ai: bool = False,
    ) -> ApplyResult:
        raw = self._raw_config()
        self._check_revision(raw, expected_revision)
        document, config, prefix = _parse_document(raw)
        self.validate_config(config).raise_for_errors()
        roots = _root_aliases(config, self.roots)
        before = _key_config(config)
        editor = _PatchEditor(config, self.data_dir, roots, local_ai=local_ai)
        candidates: set[str] = set()
        if any(op.op == "admit_product" for op in patch.ops):
            from .catalog import current_snapshot
            candidates = {p.id for p in current_snapshot(self, (config, _revision(raw))).products
                          if p.unassigned and p.recent_files}
        batch_created: set[str] = set()
        for operation in patch.ops:
            if scope_ops is not None and operation.op not in scope_ops:
                raise ValueError(f"Operation {operation.op!r} is outside authorized scope")
            if scope_products is not None:
                touched = _op_touched_product_ids(config, operation)
                outside = sorted(touched - scope_products - batch_created)
                if outside:
                    raise ValueError(f"Products outside authorized scope: {', '.join(outside)}")
            if patch.actor == "ai":
                _ai_guard(config, operation, candidates, batch_created, local_ai=local_ai)
            if operation.op == "upsert_product" and operation.product and operation.product.role == "organizer":
                if all(p.id.casefold() != operation.product.id.casefold() for p in config.products):
                    batch_created.add(operation.product.id)
            if operation.op == "admit_product" and operation.product_id not in candidates:
                raise ValueError("Only nonempty scanned candidates can be admitted")
            if operation.op == "set_note":
                key = _required(operation.product_id or operation.entity_id, "product_id")
                current = _read_optional(_note_path(key, self.data_dir, roots))
                supplied = operation.expected_note_revision
                if supplied is not None or (expected_revision is not None and current is not None):
                    actual = note_revision(current.decode("utf-8-sig") if current is not None else None)
                    if actual != supplied:
                        raise ConflictError("Note changed or missing expected_note_revision")
            editor.apply(operation)
        if cover_upload:
            op = patch.ops[0]
            entities = config.clusters if op.entity_type == "cluster" else config.products
            entity = next(item for item in entities if item.id == op.entity_id)
            entity.cover_version = _revision(cover_upload.original)
        self.validate_config(config).raise_for_errors()
        after = _key_config(config)
        changes = list(_field_changes({**before, "notes": editor.old_notes}, {**after, "notes": editor.notes}))
        new_raw = self._new_config_bytes(raw, document, prefix, before, after)
        result = ApplyResult(revision=_revision(new_raw), diff_summary=_summary(changes), dry_run=dry_run)
        result.note_revisions = {
            key: note_revision(editor.notes.get(key)) for key in editor.old_notes.keys() | editor.notes.keys()
        }
        files = self._note_writes(editor.old_notes, editor.notes, roots)
        cover_files = {}
        if cover_upload is not None:
            for path, contents in self._cover_writes(patch, cover_upload).items():
                path = runtime_path(path, self.data_dir, roots)
                previous = _read_optional(path)
                if previous != contents:
                    digest = _revision(previous) if previous is not None else None
                    cover_files[path.relative_to(self.data_dir).as_posix()] = (digest, _revision(contents))
                    if digest:
                        files[self.cache_dir / "cover-history" / digest] = previous
                    files[path] = contents
        if not changes:
            if files and not dry_run:
                self._commit(files, roots, raw)
            return result
        self._stage_guide(files, roots)
        self._check_layout(roots)
        if dry_run:
            return result
        history = self._history(roots)
        entry = UndoEntry(
            undo_id=uuid4().hex, timestamp=datetime.now(UTC),
            cover_files=cover_files, description=patch.description or ", ".join(op.op for op in patch.ops), inverse_ops=changes,
        )
        history.append(entry)
        files[self.undo_log_path] = _UNDO_LOG.dump_json(history, indent=2) + b"\n"
        if new_raw != raw:
            files[self.config_path] = new_raw
        self._commit(files, roots, raw)
        result.undo_id = entry.undo_id
        return result

    def _cover_writes(self, patch: PatchDocument, upload: CoverUpload) -> dict[Path, bytes]:
        if len(patch.ops) != 1 or patch.ops[0].op != "set_cover":
            raise ValueError("A cover upload requires a single set_cover operation")
        cover = patch.ops[0].cover
        original = Path(validate_filename(upload.original_name))
        if not cover or cover != f"covers/{original.stem}.webp" or not original.suffix:
            raise ValueError("Cover upload filenames must match the configured cover")
        return {
            self.originals_dir / original: upload.original,
            self.covers_dir / f"{original.stem}.webp": upload.webp,
        }

    def undo(
        self, undo_id: str | None = None, expected_revision: str | None = None,
        *, require_revision: bool = False,
    ) -> ApplyResult:
        """Reverse one pending entry on the current catalog and note files.

        A later edit to the same value raises ConflictError. If a field already
        has its original value, its inverse is satisfied and can be skipped.
        """
        if require_revision and expected_revision is None:
            raise ValueError("expected_revision is required")
        with self._locked(expected_revision):
            return self._undo(undo_id, expected_revision)

    def _undo(self, undo_id: str | None, expected_revision: str | None) -> ApplyResult:
        raw = self._raw_config()
        self._check_revision(raw, expected_revision)
        document, config, prefix = _parse_document(raw)
        self.validate_config(config).raise_for_errors()
        roots = _root_aliases(config, self.roots)
        history = self._history(roots)
        entry = next((item for item in reversed(history)
                      if item.undone_at is None and (undo_id is None or item.undo_id == undo_id)), None)
        if entry is None:
            raise ValueError(f"No pending undo entry: {undo_id}" if undo_id else "No pending undo entries")

        before = _key_config(config)
        notes: State = {}
        for change in entry.inverse_ops:
            if change.path[0] == "notes":
                product_id = change.path[1]
                contents = _read_optional(_note_path(product_id, self.data_dir, roots))
                if contents is not None:
                    notes[product_id] = contents.decode("utf-8")
        state: State = {**_key_config(config), "notes": notes.copy()}
        for change in entry.inverse_ops:
            # Old registration inverses predate optional workbench fields.
            if len(change.path) == 2:
                collection = change.path[0]
                model = {
                    "products": Product, "clusters": Cluster, "relations": Relation,
                    "relation_candidates": RelationCandidate, "relation_exclusions": RelationExclusion,
                    "views": View,
                }.get(collection)
                if model:
                    for record in (change.before, change.after):
                        if isinstance(record, dict):
                            validated = model.model_validate(_unkey_member(collection, record))
                            for field, default in validated.model_dump(mode="json").items():
                                record.setdefault(field, default)
            _reverse_change(state, change)
        after = {collection: cast(State, state[collection]) for collection in _COLLECTIONS}
        remaining_notes = cast(State, state["notes"])
        for product_id in before["products"].keys() - after["products"].keys():
            path = _note_path(product_id, self.data_dir, roots)
            if product_id in remaining_notes or (product_id not in notes and path.exists()):
                raise ConflictError(f"Cannot undo registration of {product_id!r} while it has a note")
        reverted = _unkey_config(config, after)
        self.validate_config(reverted).raise_for_errors()

        new_raw = self._new_config_bytes(raw, document, prefix, before, after)
        files = self._note_writes(notes, remaining_notes, roots)
        for relative, (digest, expected) in entry.cover_files.items():
            path = runtime_path(self.data_dir / validate_relative_path(relative), self.data_dir, roots)
            if path.parent not in (self.covers_dir, self.originals_dir):
                raise ValueError("Invalid cover undo target")
            if _revision(_read_optional(path)) != expected:
                raise ConflictError("Cover changed after this upload")
            previous = None
            if digest:
                backup = self.cache_dir / "cover-history" / validate_filename(digest)
                previous = runtime_path(backup, self.data_dir, roots).read_bytes()
                if _revision(previous) != digest:
                    raise ConflictError("Invalid cover history")
            files[path] = previous
        entry.undone_at = datetime.now(UTC)
        files[self.undo_log_path] = _UNDO_LOG.dump_json(history, indent=2) + b"\n"
        if new_raw != raw:
            files[self.config_path] = new_raw
        self._commit(files, roots, raw)
        changes = list(_field_changes({**before, "notes": notes}, state))
        return ApplyResult(revision=_revision(new_raw), diff_summary=_summary(changes))

    def _history(self, roots: dict[str, Path]) -> list[UndoEntry]:
        raw = _read_optional(runtime_path(self.undo_log_path, self.data_dir, roots))
        return [] if raw is None else _UNDO_LOG.validate_json(raw)

    def _note_writes(self, before: State, after: State, roots: dict[str, Path]) -> dict[Path, bytes | None]:
        return {
            _note_path(change.path[0], self.data_dir, roots): (
                change.after.encode("utf-8") if isinstance(change.after, str) else None
            )
            for change in _field_changes(before, after)
        }

    def _new_config_bytes(
        self, raw: bytes | None, document: CommentedMap, prefix: str,
        before: dict[str, State], after: dict[str, State],
    ) -> bytes | None:
        if before == after:
            return raw
        if raw is None:
            document.update({key: CommentedSeq() for key in _COLLECTIONS})
        _sync_yaml(document, before, after)
        updated = _serialize_document(document, prefix, raw)
        _, reparsed, _ = _parse_document(updated)
        if _key_config(reparsed) != after:
            raise ValueError("Round-trip YAML did not retain the intended changes")
        return updated

    def _check_layout(self, roots: dict[str, Path]) -> list[Path]:
        ensure_outside_roots(self.data_dir, roots)
        return [runtime_path(path, self.data_dir, roots) for path in (
            self.notes_dir, self.originals_dir, self.cache_dir, self.cache_dir / "cover-history", self.thumbs_dir, self.dist_web_dir,
        )]

    def _commit(
        self, files: dict[Path, bytes | None], roots: dict[str, Path], original: bytes | None,
    ) -> None:
        """Replace guarded files and roll back earlier replacements on I/O errors."""
        previous = {path: _read_optional(runtime_path(path, self.data_dir, roots)) for path in files}
        self._layout(roots)
        applied: list[Path] = []
        try:
            self._check_revision(self._raw_config(), _revision(original))
            for path, contents in files.items():
                if path == self.config_path:
                    self._check_revision(self._raw_config(), _revision(original))
                self._write_file(path, contents, roots)
                applied.append(path)
        except (OSError, ValueError) as exc:
            for path in reversed(applied):
                try:
                    self._write_file(path, previous[path], roots)
                except (OSError, ValueError) as rollback_error:
                    exc.add_note(f"Could not restore {path}: {rollback_error}")
            raise

    def list_roots(self) -> list[dict[str, object]]:
        config, _ = self.load()
        merged = _root_aliases(config, self.roots)
        return [
            {"alias": alias, "path": str(path), "custom": alias in config.roots}
            for alias, path in sorted(merged.items())
        ]

    def add_root(self, raw_path: str, alias: str | None = None) -> list[dict[str, object]]:
        self.edit_roots(add=[raw_path], alias=alias)
        return self.list_roots()

    def remove_root(self, alias: str) -> list[dict[str, object]]:
        self.edit_roots(remove=[alias])
        return self.list_roots()

    def edit_roots(
        self, *, add: list[str] | None = None, remove: list[str] | None = None,
        alias: str | None = None, expected_revision: str | None = None, dry_run: bool = False,
    ) -> dict:
        """Validate a complete root batch before replacing the catalog once."""
        import re
        if alias is not None and len(add or []) != 1:
            raise ValueError("--alias requires exactly one directory")
        with self._locked(expected_revision):
            raw = self._raw_config()
            self._check_revision(raw, expected_revision)
            document, config, prefix = _parse_document(raw)
            merged = _root_aliases(config, self.roots)
            changed = []
            roots = document.get("roots")
            if not isinstance(roots, CommentedMap):
                roots = CommentedMap({k: str(v) for k, v in config.roots.items()})
            for key in dict.fromkeys(remove or []):
                if key not in config.roots:
                    raise ValueError(f"不能移除内置默认目录或未知目录：{key}")
                users = [p.id for p in config.products if any(b.path.startswith(key + ":") for b in p.bindings)]
                if users:
                    raise ValueError(f"目录仍被项目绑定，请先解除绑定：{', '.join(users)}")
                del roots[key]
                changed.append({"action": "remove", "alias": key, "path": str(merged.pop(key))})
            for path in add or []:
                target = Path(path.strip()).expanduser()
                if not target.is_absolute():
                    raise ValueError("请提供完整的绝对路径")
                target = target.resolve()
                if not target.is_dir():
                    raise ValueError(f"目录不存在：{target}")
                if target.is_relative_to(self.data_dir) or self.data_dir.is_relative_to(target):
                    raise ValueError(f"扫描根目录不能与软件数据目录重叠：{target}")
                existing = next((k for k, v in merged.items() if v.resolve() == target), None)
                if existing:
                    if alias and alias != existing:
                        raise ValueError(f"此目录已使用别名 {existing}")
                    continue
                key = alias
                if key is None:
                    base = re.sub(r"[^a-z0-9_-]+", "_", target.name.lower()).strip("_-")[:48] or "folder"
                    if not re.match(r"[a-z]", base) or len(base) < 2:
                        base = "root_" + base
                    key = base
                    suffix = 2
                    while key in merged:
                        key = f"{base}_{suffix}"
                        suffix += 1
                parse_alias_path(f"{key}:directory")
                if key in merged:
                    raise ValueError(f"扫描目录别名已占用：{key}")
                merged[key] = target
                roots[key] = str(target)
                changed.append({"action": "add", "alias": key, "path": str(target)})
            if roots:
                document["roots"] = roots
            else:
                document.pop("roots", None)
            if changed:
                updated = _serialize_document(document, prefix, raw)
                _, reparsed, _ = _parse_document(updated)
                self.validate_config(reparsed).raise_for_errors()
                merged = _root_aliases(reparsed, self.roots)
                ensure_outside_roots(self.data_dir, merged)
                if not dry_run:
                    self._commit({self.config_path: updated}, merged, raw)
                    raw = updated
            return {"revision": _revision(raw), "dry_run": dry_run, "changes": changed,
                    "roots": [{"alias": k, "path": str(v), "custom": k in roots}
                              for k, v in sorted(merged.items())]}

    def _write_file(self, path: Path, contents: bytes | None, roots: dict[str, Path]) -> None:
        if contents is None:
            runtime_path(path, self.data_dir, roots).unlink(missing_ok=True)
        else:
            atomic_write(path, contents, self.data_dir, roots)
