"""Command-line management for the local Atlas catalog."""

import json
import webbrowser
from collections.abc import Callable
from pathlib import Path
from threading import Timer
from typing import Annotated, Literal

import typer
import uvicorn
from pydantic import BaseModel
from ruamel.yaml.error import YAMLError

from fastapi.encoders import jsonable_encoder

from .api import build_admit_guide_ops, create_app, resolve_web_dist
from .catalog import current_snapshot, run_scan
from .media import save_manual_cover
from .models import Binding, BindingPurpose, PatchDocument, PatchOp, TaskState, ValidationReport
from .paths import make_binding_id, resolve_alias_path, runtime_path
from .store import AtlasStore, _root_aliases
from .workbench import (
    Browse, browse, discover_relation_candidates, inherited_partners, list_categories,
    match_project_guide, partners, product_relations,
)
from .schedule import ScanScheduler, ScheduleUpdate
from .sync import run_sync_task
from .tasks import TaskAlreadyRunningError, TaskManager


app = typer.Typer(no_args_is_help=True, help="Manage the Project Atlas catalog.")
JsonOption = Annotated[bool, typer.Option("--json", help="Output machine-readable JSON.")]
RevisionOption = Annotated[str | None, typer.Option("--revision", help="Expected catalog revision.")]


def _execute[T](operation: Callable[[], T], as_json: bool = False) -> T:
    try:
        return operation()
    except (ValueError, OSError, YAMLError, TaskAlreadyRunningError) as exc:
        if as_json:
            _emit({"error": str(exc)}, True)
        else:
            typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


def _emit(value: BaseModel | dict[str, object], as_json: bool) -> None:
    data = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    if as_json:
        typer.echo(json.dumps(data, ensure_ascii=True))
    else:
        for key, item in data.items():
            if item is not None:
                typer.echo(f"{key.replace('_', ' ').capitalize()}  {item}")


def _emit_task(task: TaskState, as_json: bool) -> None:
    _emit(task, as_json)
    if task.status != "succeeded":
        raise typer.Exit(1)


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535)] = 8765,
    no_browser: Annotated[bool, typer.Option("--no-browser")] = False,
) -> None:
    """Start the local management server."""
    if host not in ("127.0.0.1", "localhost"):
        raise typer.BadParameter("Host must be 127.0.0.1 or localhost", param_hint="--host")
    store = AtlasStore()
    _execute(store.initialize)
    server = create_app(store)
    browser = None
    if not no_browser:
        web_dist = resolve_web_dist()
        landing = "/workbench-c2/" if (web_dist / "workbench-c2/index.html").is_file() else (
            "/" if (web_dist / "index.html").is_file() else "/docs"
        )
        browser = Timer(0.75, webbrowser.open, args=(f"http://{host}:{port}{landing}",))
        browser.daemon = True
        browser.start()
    try:
        uvicorn.run(server, host=host, port=port)
    finally:
        if browser is not None:
            browser.cancel()


@app.command()
def capabilities(as_json: JsonOption = False) -> None:
    """Show the local AI command surface, independent of web model access."""
    from .models import PatchAction
    from typing import get_args
    _emit({
        "local_ai": True, "source_files": "read-only",
        "commands": ["roots", "add-root", "remove-root", "scan", "schedule", "list", "inspect",
                     "admit", "admit-guide", "bind", "unbind", "cover", "discover-relations",
                     "categories", "relations", "query", "apply", "undo", "validate"],
        "v2_patch_actions": [a for a in get_args(PatchAction.__value__)
                             if a not in {"delete_cluster", "upsert_cluster", "move_product"}],
        "user_managed_fields": ["allow_ai", "allow_publish", "local_only"],
        "guide": str(AtlasStore().guide_path),
    }, as_json)


@app.command()
def roots(as_json: JsonOption = False) -> None:
    """List built-in and custom read-only scan roots."""
    def operation():
        store = AtlasStore()
        config, revision = store.load()
        return {"revision": revision, "roots": [
            {"alias": key, "path": str(path), "custom": key in config.roots}
            for key, path in sorted(_root_aliases(config, store.roots).items())
        ]}
    _emit(_execute(operation, as_json), as_json)


@app.command("inspect")
def inspect_products(ids: list[str], as_json: JsonOption = False) -> None:
    """Read selected local project details, notes, files and display memberships."""
    def operation():
        snapshot = current_snapshot(AtlasStore())
        products = {p.id: p for p in snapshot.products}
        unknown = set(ids) - products.keys()
        if unknown:
            raise ValueError("Unknown products: " + ", ".join(sorted(unknown)))
        return {"revision": snapshot.revision, "products": [
            {**products[pid].model_dump(mode="json"),
             "containers": [p.id for p in products.values() if pid in p.member_ids],
             "tabs": [v.id for v in snapshot.views if pid in (v.desktop_ids or [])]}
            for pid in dict.fromkeys(ids)
        ]}
    _emit(_execute(operation, as_json), as_json)


@app.command("add-root")
def add_root_cmd(
    paths: list[str], alias: Annotated[str | None, typer.Option("--alias")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None, as_json: JsonOption = False,
) -> None:
    """Register one or more absolute paths in one local operation. Does not scan."""
    _emit(_execute(lambda: AtlasStore().edit_roots(
        add=paths, alias=alias, expected_revision=revision, dry_run=dry_run,
    ), as_json), as_json)


@app.command("remove-root")
def remove_root_cmd(
    aliases: list[str], dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None, as_json: JsonOption = False,
) -> None:
    """Forget unused custom aliases without deleting any source files."""
    _emit(_execute(lambda: AtlasStore().edit_roots(
        remove=aliases, expected_revision=revision, dry_run=dry_run,
    ), as_json), as_json)


@app.command()
def schedule(
    frequency: Annotated[str | None, typer.Option("--frequency", help="off, daily or weekly")] = None,
    as_json: JsonOption = False,
) -> None:
    """Read or set the local background scan schedule."""
    def operation():
        scheduler = ScanScheduler(TaskManager(AtlasStore()))
        if frequency is None:
            return scheduler.read()
        return scheduler.update(ScheduleUpdate.model_validate({"frequency": frequency}))
    _emit(_execute(operation, as_json), as_json)


@app.command()
def admit(
    products: Annotated[list[str] | None, typer.Option("--product", help="Repeat for selected IDs.")] = None,
    aliases: Annotated[list[str] | None, typer.Option("--root", help="Repeat for selected aliases.")] = None,
    all_candidates: Annotated[bool, typer.Option("--all")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None, as_json: JsonOption = False,
) -> None:
    """Register nonempty scan candidates in a single undoable local AI batch."""
    def operation():
        if sum(map(bool, (products, aliases, all_candidates))) != 1:
            raise ValueError("Choose --product, --root or --all")
        store = AtlasStore()
        config, rev = store.load()
        if config.schema_version < 2:
            raise ValueError("Batch admission requires V2")
        if revision is not None and revision != rev:
            raise ValueError("Catalog changed, refresh the candidate list")
        known = _root_aliases(config, store.roots)
        if aliases and set(aliases) - known.keys():
            raise ValueError("Unknown scan root")
        candidates = [p for p in current_snapshot(store, (config, rev)).products
                      if p.unassigned and p.recent_files and not p.hidden]
        if aliases:
            candidates = [p for p in candidates if any(
                b.path.partition(":")[0] in aliases for b in p.bindings)]
        if products:
            missing = set(products) - {p.id for p in candidates}
            if missing:
                raise ValueError("Not eligible for admission: " + ", ".join(sorted(missing)))
            candidates = [p for p in candidates if p.id in products]
        ids = [p.id for p in candidates]
        result = {"revision": rev, "dry_run": dry_run, "product_ids": ids, "count": len(ids)}
        if ids:
            patch = PatchDocument(actor="ai", description="Batch admission",
                                  ops=[PatchOp(op="admit_product", product_id=pid) for pid in ids])
            change = store.apply_patch(patch, expected_revision=rev, dry_run=dry_run, local_ai=True)
            result["change"] = change.model_dump(mode="json")
            if not dry_run:
                result["revision"] = change.revision
        return result
    _emit(_execute(operation, as_json), as_json)


@app.command()
def scan(
    incremental: Annotated[bool, typer.Option("--incremental/--full")] = True,
    discover: Annotated[bool, typer.Option("--discover", help="Send candidate metadata to the configured AI.")] = False,
    as_json: JsonOption = False,
) -> None:
    """Refresh the cached workspace snapshot."""
    state = _execute(lambda: run_scan(TaskManager(AtlasStore()), incremental=incremental, discover=discover), as_json)
    _emit_task(state, as_json)


@app.command()
def query(request: Annotated[str, typer.Argument(help="Browse JSON or - for stdin")] = "{}") -> None:
    """Evaluate a saved or temporary view, including local-only financial totals."""
    def operation():
        raw = typer.get_text_stream("stdin").read() if request == "-" else request
        store = AtlasStore()
        config, rev = store.load()
        result = browse(
            current_snapshot(store, (config, rev)),
            Browse.model_validate_json(raw),
            roots=_root_aliases(config, store.roots),
        )
        return jsonable_encoder(result)
    _emit(_execute(operation, True), True)


def _read_local_guide(store: AtlasStore) -> dict:
    config, _ = store.load()
    path = runtime_path(store.data_dir / "project-guide.json", store.data_dir, _root_aliases(config, store.roots))
    if not path.is_file():
        return {"projects": [], "folders": {}}
    return json.loads(path.read_text(encoding="utf-8"))


@app.command("list")
def list_catalog(
    unassigned: Annotated[bool, typer.Option("--unassigned", help="Show only unassigned scan candidates.")] = False,
    role: Annotated[str | None, typer.Option("--role", help="Filter by role: work, organizer, or all.")] = None,
    as_json: JsonOption = False,
) -> None:
    """List catalog products, organizers, views, categories, relations, and candidates."""
    store = AtlasStore()
    snapshot = _execute(lambda: current_snapshot(store), as_json)
    clusters = [] if unassigned else snapshot.clusters
    products = [
        product for product in snapshot.products
        if (not unassigned or product.unassigned)
        and (role in (None, "all") or product.role == role)
    ]
    if as_json:
        fields = {
            "id", "name", "role", "member_ids", "cluster_id", "status", "progress", "next_step",
            "hidden", "local_only", "allow_ai", "allow_publish", "bindings", "unassigned",
            "note_revision", "tags", "domains", "domains_cleared", "partners", "client",
            "organization", "owner", "project", "subject", "background", "version",
            "disk_bytes", "binding_disk_bytes", "cover", "cover_version", "latest_activity",
        }
        product_rows = []
        for product in products:
            row = product.model_dump(mode="json", include=fields)
            row["ai_allowed"] = product.ai_allowed
            row["local_ai_allowed"] = True
            row["publish_allowed"] = product.publish_allowed
            row["effective_partners"] = partners(product)
            if not product.unassigned and not product.hidden:
                row["inherited_partners"] = inherited_partners(snapshot, product.id)
            product_rows.append(row)
        _emit({
            "schema_version": snapshot.schema_version,
            "revision": snapshot.revision,
            "counts": {
                "work": sum(1 for p in snapshot.products if not p.unassigned and not p.hidden and p.role != "organizer"),
                "organizer": sum(1 for p in snapshot.products if not p.unassigned and not p.hidden and p.role == "organizer"),
                "unassigned": sum(1 for p in snapshot.products if p.unassigned),
            },
            "clusters": [cluster.model_dump(mode="json") for cluster in clusters],
            "products": product_rows,
            "views": [] if unassigned else [v.model_dump(mode="json") for v in snapshot.views],
            "domain_names": [] if unassigned else list(snapshot.domain_names),
            "partner_names": [] if unassigned else list(snapshot.partner_names),
            "category_rules": [] if unassigned else [r.model_dump(mode="json") for r in snapshot.category_rules],
            "relations": [] if unassigned else [r.model_dump(mode="json") for r in snapshot.relations],
            "relation_candidates": [] if unassigned else [c.model_dump(mode="json") for c in snapshot.relation_candidates],
            "relation_exclusions": [] if unassigned else [e.model_dump(mode="json") for e in snapshot.relation_exclusions],
            "layouts": [] if unassigned else [l.model_dump(mode="json", exclude_none=True) for l in snapshot.layouts],
        }, True)
    else:
        for cluster in clusters:
            typer.echo(f"{cluster.id}\t{cluster.name}")
        for product in products:
            tag = "unassigned" if product.unassigned else (
                product.role if snapshot.schema_version >= 2 else (product.cluster_id or "unassigned")
            )
            typer.echo(f"{product.id}\t{product.name}\t{tag}")


@app.command("categories")
def list_categories_cmd(
    kind: Annotated[Literal["domain", "partner"], typer.Argument(help="domain or partner")],
    include_guide: Annotated[bool, typer.Option("--include-guide/--no-guide")] = True,
    as_json: JsonOption = False,
) -> None:
    """List domain or partner categories with shared members and layouts."""
    def operation():
        store = AtlasStore()
        config, rev = store.load()
        snap = current_snapshot(store, (config, rev))
        roots = _root_aliases(config, store.roots)
        proj = match_project_guide(snap, _read_local_guide(store), roots=roots) if include_guide else None
        return list_categories(snap, kind, proj)

    result = _execute(operation, as_json)
    if as_json:
        _emit(result, True)
    else:
        for cat in result["categories"]:
            typer.echo(f"{cat['name']}\t{len(cat['member_ids'])}\t{cat['organizer_id'] or '-'}")


@app.command("relations")
def relations_cmd(
    product_id: str,
    as_json: JsonOption = False,
) -> None:
    """Inspect deterministic relations, their bases, and candidate/exclusion records."""
    result = _execute(lambda: product_relations(current_snapshot(AtlasStore()), product_id), as_json)
    if as_json:
        _emit(result, True)
    else:
        for dim, rows in result["facets"].items():
            if rows:
                typer.echo(f"[{dim}] " + ", ".join(f"{r['id']}({r['name']})" for r in rows))


@app.command("discover-relations")
def discover_relations_cmd(
    products: Annotated[str | None, typer.Option("--products", help="Comma-separated product IDs.")] = None,
    include_unauthorized: Annotated[bool, typer.Option("--include-unauthorized/--authorized-only", help="Include all local products.")] = True,
    as_json: JsonOption = False,
) -> None:
    """Discover read-only relation candidates with evidence and uncertainties."""
    def operation():
        store = AtlasStore()
        config, rev = store.load()
        snap = current_snapshot(store, (config, rev))
        roots = _root_aliases(config, store.roots)
        ids = {s.strip() for s in products.split(",") if s.strip()} if products else None
        return {
            "revision": snap.revision,
            "candidates": discover_relation_candidates(
                snap, roots=roots, product_ids=ids, include_unauthorized=include_unauthorized,
            ),
        }

    result = _execute(operation, as_json)
    if as_json:
        _emit(result, True)
    else:
        for cand in result["candidates"]:
            typer.echo(f"{cand['id']}\t{cand['source_id']} -[{cand['relation_type']}]-> {cand['target_id']}\t{cand['reason']}")


@app.command("authorize")
def authorize_cmd(
    products: Annotated[str, typer.Option("--products", help="Comma-separated product IDs to update.")],
    allow_ai: Annotated[bool | None, typer.Option("--allow-ai/--no-allow-ai")] = None,
    allow_publish: Annotated[bool | None, typer.Option("--allow-publish/--no-allow-publish")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None,
    as_json: JsonOption = False,
) -> None:
    """Human-only scoped authorization for per-product AI and publish permissions."""
    def operation() -> BaseModel:
        if allow_ai is None and allow_publish is None:
            raise ValueError("Specify --allow-ai/--no-allow-ai and/or --allow-publish/--no-allow-publish")
        ids = [s.strip() for s in products.split(",") if s.strip()]
        if not ids:
            raise ValueError("Provide at least one product ID in --products")
        changes: dict[str, object] = {}
        if allow_ai is not None:
            changes["allow_ai"] = allow_ai
        if allow_publish is not None:
            changes["allow_publish"] = allow_publish
        ops = [PatchOp(op="update_product", product_id=pid, changes=changes) for pid in ids]
        store = AtlasStore()
        require_rev = store.load()[0].schema_version >= 2
        return store.apply_patch(
            PatchDocument(actor="human", ops=ops, description=f"authorize {','.join(ids)}"),
            expected_revision=revision, dry_run=dry_run, require_revision=require_rev,
        )

    _emit(_execute(operation, as_json), as_json)


@app.command("bind")
def bind_cmd(
    product_id: str,
    alias_path: str,
    purpose: Annotated[BindingPurpose, typer.Option("--purpose")] = "shared_assets",
    binding_id: Annotated[str | None, typer.Option("--binding-id")] = None,
    ai: Annotated[bool, typer.Option("--ai")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None,
    as_json: JsonOption = False,
) -> None:
    """Trusted local command to bind a verified directory inside an authorized scan root."""
    def operation() -> BaseModel:
        store = AtlasStore()
        config, _ = store.load()
        roots = _root_aliases(config, store.roots)
        resolved = resolve_alias_path(alias_path, roots)
        if not resolved.is_dir():
            raise ValueError(f"Authorized directory does not exist: {resolved}")
        bid = binding_id or make_binding_id(f"{product_id}:{alias_path}")
        op = PatchOp(
            op="add_binding", product_id=product_id,
            binding=Binding(binding_id=bid, path=alias_path, purpose=purpose),
        )
        return store.apply_patch(
            PatchDocument(actor="ai" if ai else "human", ops=[op], description=f"bind {alias_path} ({purpose}) -> {product_id}"),
            expected_revision=revision, dry_run=dry_run, local_ai=ai, require_revision=config.schema_version >= 2,
        )

    _emit(_execute(operation, as_json), as_json)


@app.command("unbind")
def unbind_cmd(
    product_id: str,
    binding_id: str,
    ai: Annotated[bool, typer.Option("--ai")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None,
    as_json: JsonOption = False,
) -> None:
    """Trusted local command to remove one directory binding without touching disk or other products."""
    def operation() -> BaseModel:
        store = AtlasStore()
        config, _ = store.load()
        op = PatchOp(op="remove_binding", product_id=product_id, binding_id=binding_id)
        return store.apply_patch(
            PatchDocument(actor="ai" if ai else "human", ops=[op], description=f"unbind {binding_id} from {product_id}"),
            expected_revision=revision, dry_run=dry_run, local_ai=ai, require_revision=config.schema_version >= 2,
        )

    _emit(_execute(operation, as_json), as_json)


@app.command("admit-guide")
def admit_guide_cmd(
    guide_id: str,
    product_id: Annotated[str | None, typer.Option("--product-id", help="Optional stable product ID override.")] = None,
    ai: Annotated[bool, typer.Option("--ai")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    revision: RevisionOption = None,
    as_json: JsonOption = False,
) -> None:
    """Convert one local project-guide.json read-only entry into a formal V2 work product."""
    def operation():
        store = AtlasStore()
        guide = _read_local_guide(store)
        pid, ops = build_admit_guide_ops(store, guide, guide_id, product_id=product_id)
        # The guide builder sets explicit private defaults. Let the V2 editor supply
        # those same defaults without granting the CLI permission to edit them.
        if ai:
            for op in ops:
                if op.product:
                    op.product = type(op.product).model_validate(op.product.model_dump(
                        exclude={"local_only", "allow_ai", "allow_publish"}, exclude_unset=True,
                    ))
        require_rev = store.load()[0].schema_version >= 2
        change = store.apply_patch(
            PatchDocument(actor="ai" if ai else "human", ops=ops, description=f"admit guide:{guide_id} -> {pid}"),
            expected_revision=revision, dry_run=dry_run, local_ai=ai, require_revision=require_rev,
        )
        return {"product_id": pid, "guide_id": guide_id, "change": change.model_dump(mode="json")}

    _emit(_execute(operation, as_json), as_json)


@app.command("undo")
def undo_cmd(
    undo_id: Annotated[str | None, typer.Option("--undo-id", help="Specific undo entry ID.")] = None,
    revision: RevisionOption = None,
    as_json: JsonOption = False,
) -> None:
    """Undo the latest (or specified) committed catalog batch."""
    def operation() -> BaseModel:
        store = AtlasStore()
        require_rev = store.load()[0].schema_version >= 2
        return store.undo(undo_id=undo_id, expected_revision=revision, require_revision=require_rev)

    _emit(_execute(operation, as_json), as_json)


@app.command()
def validate(as_json: JsonOption = False) -> None:
    """Validate the YAML catalog and its paths and references."""
    try:
        report = AtlasStore().validate_config()
    except (ValueError, OSError, YAMLError) as exc:
        report = ValidationReport(valid=False, errors=[str(exc)])
    if as_json:
        _emit(report, True)
    elif report.valid:
        typer.echo("Catalog is valid.")
    else:
        for error in report.errors:
            typer.echo(error, err=True)
    if not report.valid:
        raise typer.Exit(1)


@app.command()
def apply(
    patch_file: Annotated[str, typer.Argument(help="Patch JSON file or - for standard input.")],
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    ai: Annotated[bool, typer.Option("--ai", help="Local AI organization operations across all projects.")] = False,
    scope_products: Annotated[str | None, typer.Option("--scope-products", help="Restrict edits to comma-separated product IDs.")] = None,
    scope_ops: Annotated[str | None, typer.Option("--scope-ops", help="Restrict edits to comma-separated op names.")] = None,
    revision: RevisionOption = None,
    as_json: JsonOption = False,
) -> None:
    """Validate and apply a patch or preview its changes."""
    def operation() -> BaseModel:
        if patch_file == "-":
            raw = typer.get_text_stream("stdin").read()
        else:
            raw = Path(patch_file).read_text(encoding="utf-8-sig")
        patch = PatchDocument.model_validate_json(raw)
        if ai:
            patch.actor = "ai"
        patch.require_note_versions()
        store = AtlasStore()
        require_rev = store.load()[0].schema_version >= 2
        return store.apply_patch(
            patch, expected_revision=revision, dry_run=dry_run, require_revision=require_rev, local_ai=ai,
            scope_products={s.strip() for s in scope_products.split(",") if s.strip()} if scope_products else None,
            scope_ops={s.strip() for s in scope_ops.split(",") if s.strip()} if scope_ops else None,
        )

    _emit(_execute(operation, as_json), as_json)


@app.command()
def cover(
    entity_id: str, img_path: Path,
    entity_type: Annotated[str, typer.Option("--type", help="product or cluster")] = "product",
    revision: RevisionOption = None,
    binding: Annotated[str | None, typer.Option("--binding", help="Alias path for a temporary product.")] = None,
    ai: Annotated[bool, typer.Option("--ai", help="Import as local AI with --revision.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    as_json: JsonOption = False,
) -> None:
    """Import a manual cover and create a WebP copy."""
    kind: Literal["product", "cluster"]
    if entity_type not in ("product", "cluster"):
        raise typer.BadParameter("Choose product or cluster", param_hint="--type")
    kind = entity_type
    _emit(_execute(lambda: save_manual_cover(
        AtlasStore(), kind, entity_id, img_path, expected_revision=revision, temp_binding_path=binding,
        local_ai=ai, dry_run=dry_run,
    ), as_json), as_json)


@app.command()
def sync(
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    skip_scan: Annotated[bool, typer.Option("--skip-scan")] = False,
    local_only_build: Annotated[bool, typer.Option("--local-only-build")] = False,
    as_json: JsonOption = False,
) -> None:
    """Build, preview, or deploy the public catalog."""
    state = _execute(lambda: run_sync_task(
        TaskManager(AtlasStore()), dry_run=dry_run, skip_scan=skip_scan, local_only_build=local_only_build,
    ), as_json)
    if state.status == "succeeded" and isinstance(state.result, dict):
        _emit(state.result, as_json)
    else:
        _emit_task(state, as_json)


if __name__ == "__main__":
    app()
