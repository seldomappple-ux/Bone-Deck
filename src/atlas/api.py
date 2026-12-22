"""Loopback-only FastAPI catalog management."""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Literal, Protocol

from fastapi import Body, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import StrictBool
from ruamel.yaml.error import YAMLError

from . import __version__, assistant
from .workbench import (
    Browse, browse, discover_relation_candidates, inherited_partners, list_categories,
    match_project_guide, partners, product_relations,
)
from .catalog import current_snapshot, run_scan
from .constants import COVER_UPLOAD_MAX_BYTES
from .storage import migrate, selectable
from .media import save_manual_cover
from .models import (
    ApplyResult, AtlasConfig, AtlasModel, Binding, BindingPurpose, PatchDocument, PatchOp,
    Product, RelationCandidate, Snapshot, TaskKind, TaskState, ValidationReport,
)
from .paths import (
    atomic_write, make_binding_id, resolve_alias_path, runtime_path, validate_filename,
    validate_relative_path,
)
from .store import AtlasStore, ConflictError, _root_aliases
from .sync import run_sync_task, webp_reference
from .schedule import ScanScheduler, ScheduleUpdate, ScanSchedule
from .tasks import TaskAlreadyRunningError, TaskManager


_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]|testserver)(?::([0-9]{1,5}))?", re.I)
_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?", re.I)
_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
_REPO_FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
WEB_DIST = _REPO_FRONTEND / "dist"


def resolve_web_dist() -> Path:
    override = os.environ.get("ATLAS_WEB_DIST")
    if override:
        return Path(override).resolve()
    c2_dist = _REPO_FRONTEND / "dist-c2"
    if (c2_dist / "workbench-c2" / "index.html").is_file():
        return c2_dist
    return WEB_DIST


def _folder_to_alias_path(folder: str, roots: dict[str, Path]) -> str | None:
    target = Path(folder).resolve()
    best: tuple[int, str, str] | None = None
    for alias, root in roots.items():
        try:
            r = root.resolve()
            rel = target.relative_to(r)
        except (OSError, ValueError):
            continue
        if not rel.parts:
            continue
        rel_str = "/".join(rel.parts)
        depth = len(r.parts)
        if best is None or depth > best[0]:
            best = (depth, alias, rel_str)
    return f"{best[1]}:{best[2]}" if best else None


def _guide_purpose(label: str) -> BindingPurpose:
    text = (label or "").strip()
    if "共用" in text:
        return "shared_assets"
    if "素材" in text or "专属" in text:
        return "dedicated_assets"
    if "参考" in text:
        return "reference"
    if "交付" in text:
        return "delivery"
    return "work"


def build_admit_guide_ops(
    store: AtlasStore, guide: dict, guide_id: str, *, product_id: str | None = None,
) -> tuple[str, list[PatchOp]]:
    """Build an atomic V2 patch converting one local guide entry into a formal work Product."""
    config, rev = store.load()
    roots = _root_aliases(config, store.roots)
    entries = list((guide or {}).get("projects") or [])
    folders = dict((guide or {}).get("folders") or {})
    item = next((e for e in entries if str(e.get("id")) == guide_id), None)
    if item is None:
        raise ValueError(f"Unknown guide entry {guide_id!r}")

    refs = list(item.get("refs") or [])
    pid = (product_id or (refs[0] if len(refs) == 1 else guide_id)).strip()
    validate_filename(pid)
    if any(p.id == pid for p in config.products):
        raise ConflictError(f"Product {pid!r} is already registered")

    raw_rows: list[tuple[str, str]] = []
    for row in (item.get("paths") or []):
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            label = str(row[0] or "工作目录").strip()
            if label in ("待核关联", "关联工程"):
                continue
            raw_rows.append((label, str(row[1])))
    for row in (item.get("units") or []):
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            raw_rows.append(("工作目录", str(row[1])))

    bindings: list[Binding] = []
    seen_paths: set[str] = set()
    missing_roots: list[str] = []
    for label, fkey in raw_rows:
        fpath = folders.get(fkey)
        if not fpath:
            continue
        alias_path = _folder_to_alias_path(fpath, roots)
        if alias_path is None:
            missing_roots.append(fpath)
            continue
        if alias_path.casefold() in seen_paths:
            continue
        seen_paths.add(alias_path.casefold())
        bindings.append(Binding(
            binding_id=make_binding_id(f"{pid}:{alias_path}"),
            path=alias_path,
            purpose=_guide_purpose(label),
        ))
    if not bindings and missing_roots:
        raise ValueError(
            "目录尚未纳入授权扫描根，请先授权扫描根目录后再收录：" + "、".join(missing_roots[:3])
        )

    domains = [str(d).strip() for d in (item.get("domains") or []) if str(d).strip() and str(d).strip() != "项目"]
    partner_label = str(item.get("partnerLabel") or "").strip()
    partner_list = [partner_label] if partner_label and not partner_label.endswith("（待核）") else None
    facts = [str(t).strip() for t in (item.get("advice") or []) if str(t).strip()]
    product = Product(
        id=pid,
        name=str(item.get("title") or pid).strip(),
        role="work",
        status=None,
        local_only=True,
        allow_ai=False,
        allow_publish=False,
        domains=domains,
        partners=partner_list,
        background=facts[:10],
        bindings=bindings,
    )
    ops: list[PatchOp] = [PatchOp(op="upsert_product", product=product)]
    first_desk = next((v for v in config.views if v.desktop_ids is not None), None)
    if first_desk is not None:
        ops.append(PatchOp(op="add_to_desktop", view_id=first_desk.id, product_ids=[pid]))

    guide_key = f"guide:{guide_id}"
    for rule in config.category_rules:
        if guide_key in rule.hide:
            ops.append(PatchOp(
                op="clear_category_exception", category_kind=rule.kind, name=rule.name, product_ids=[guide_key],
            ))
            ops.append(PatchOp(
                op="hide_category_member", category_kind=rule.kind, name=rule.name, product_ids=[pid],
            ))
    for l in config.layouts:
        if l.space_id is not None and l.product_id == guide_key:
            ops.append(PatchOp(op="clear_layout", layout=l))
            ops.append(PatchOp(op="set_layout", layout=l.model_copy(update={"product_id": pid})))
    return pid, ops


class Launcher(Protocol):
    def __call__(self, args: list[str], /, *, shell: bool) -> object: ...


class DesktopSettings(AtlasModel):
    auto_fill: StrictBool
    hide_empty_groups: StrictBool = True
    gesture: Literal["B", "C"]


class ApplyRequest(PatchDocument):
    expected_revision: str | None = None
    dry_run: bool = False
    scope_products: list[str] | None = None
    scope_ops: list[str] | None = None


class DiscoverRelationsRequest(AtlasModel):
    product_ids: list[str] | None = None
    include_unauthorized: bool = False
    persist: bool = False
    expected_revision: str | None = None


class AdmitGuideRequest(AtlasModel):
    product_id: str | None = None
    expected_revision: str | None = None
    dry_run: bool = False


class UndoRequest(AtlasModel):
    undo_id: str | None = None
    expected_revision: str | None = None


class NoteRequest(AtlasModel):
    note: str | None
    expected_note_revision: str = "missing"
    expected_revision: str | None = None
    temp_binding_path: str | None = None


class ScanRequest(AtlasModel):
    discover: bool = False
    incremental: bool = True


class SyncRequest(AtlasModel):
    dry_run: bool = False
    skip_scan: bool = False
    local_only_build: bool = False


class BindingRequest(AtlasModel):
    binding_id: str


class StorageRequest(AtlasModel):
    source: str
    path: str
    revision: str


class RootRequest(AtlasModel):
    path: str
    alias: str | None = None


class FileRequest(BindingRequest):
    rel_path: str


# Positive list also excludes shortcuts, shell handlers and unknown script types.
_OPEN_TYPES = frozenset(".txt .md .yaml .yml .json .log .pdf .png .jpg .jpeg .webp .gif .bmp .csv .mp3 .mp4 .wav".split())


def _vscode_executable() -> str:
    if os.name == "nt":
        if executable := shutil.which("Code.exe"):
            return executable
        if wrapper := shutil.which("code.cmd"):
            executable = Path(wrapper).parent.parent / "Code.exe"
            if executable.is_file():
                return str(executable)
    return "code"


def _local_header(value: str, pattern: re.Pattern[str]) -> bool:
    match = pattern.fullmatch(value)
    return match is not None and (match[1] is None or int(match[1]) <= 65535)


def create_app(store: AtlasStore | None = None, *, launcher: Launcher | None = None) -> FastAPI:
    """Create a local manager with an instance-specific write token."""
    store = store if store is not None else AtlasStore()
    manager = TaskManager(store)
    write_token = secrets.token_urlsafe(32)
    token_bytes = write_token.encode("ascii")
    scheduler = ScanScheduler(manager)
    app = FastAPI(lifespan=scheduler.lifespan, title="Project Atlas", version=__version__)
    moving = False
    writes = 0

    @app.middleware("http")
    async def local_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        nonlocal moving, writes
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or not _local_header(hosts[0], _HOST):
            return JSONResponse({"detail": "Host must be local"}, status_code=403)
        mutating = request.method in _MUTATING
        if mutating or request.url.path == "/api/meta":
            origins = request.headers.getlist("origin")
            if origins and (len(origins) != 1 or not _local_header(origins[0], _ORIGIN)):
                return JSONResponse({"detail": "Origin must be local"}, status_code=403)
        if mutating:
            tokens = request.headers.getlist("x-atlas-token")
            if len(tokens) != 1 or not secrets.compare_digest(tokens[0].encode("utf-8"), token_bytes):
                return JSONResponse({"detail": "Invalid Atlas write token"}, status_code=403)
        switching = request.method == "POST" and request.url.path == "/api/settings/storage"
        if mutating and (moving or (switching and writes)):
            return JSONResponse({"detail": "正在保存数据，请稍后重试"}, status_code=423)
        if mutating:
            writes += 1
            moving = switching
        try:
            response = await call_next(request)
        finally:
            if mutating:
                writes -= 1
                if switching:
                    moving = False
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ConflictError)
    @app.exception_handler(TaskAlreadyRunningError)
    async def conflict(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    @app.exception_handler(YAMLError)
    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.get("/api/meta")
    def meta(response: Response) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        config, revision = store.load()
        snapshot = current_snapshot(store, (config, revision))
        return {
            "mode": "local", "version": __version__, "revision": revision, "write_token": write_token,
            "data_dir": str(store.data_dir), "roots": sorted(_root_aliases(config, store.roots)),
            "counts": {
                "clusters": len(snapshot.clusters), "products": len(snapshot.products),
                "unassigned": sum(product.unassigned for product in snapshot.products),
                "relations": len(snapshot.relations),
            },
            "tasks": manager.status(),
        }

    @app.get("/api/snapshot")
    def snapshot() -> Snapshot:
        return current_snapshot(store)

    def local_guide() -> dict:
        # Private folder index, deliberately separate from snapshots, AI and publishing.
        config, _ = store.load()
        path = runtime_path(store.data_dir / "project-guide.json", store.data_dir,
                            _root_aliases(config, store.roots))
        if not path.is_file():
            return {"projects": [], "folders": {}}
        return json.loads(path.read_text(encoding="utf-8"))

    @app.get("/api/project-guide")
    def project_guide() -> dict:
        guide = local_guide()
        if guide["projects"]:
            snap = current_snapshot(store)
            # Resolve the current gallery on each visit. Re-scans may retire old thumbnails.
            photos = {p.id: p for p in snap.products
                      if not p.hidden and not p.unassigned and p.thumbs
                      and any(b.path.startswith("photo:") for b in p.bindings)}
            for item in guide["projects"]:
                refs = item.get("refs", [])
                if len(refs) == 1 and refs[0] in photos:
                    item["photos"] = photos[refs[0]].thumbs
                elif len(refs) > 1:
                    albums = [{"id": key, "name": photos[key].name, "images": photos[key].thumbs}
                              for key in refs if key in photos]
                    if albums:
                        item["albums"] = albums
            guide["projection"] = match_project_guide(
                snap, guide, roots=_root_aliases(store.load()[0], store.roots),
            )
        return guide

    @app.get("/api/categories/{kind}")
    def get_categories(kind: Literal["domain", "partner"], include_guide: bool = True) -> dict:
        config, rev = store.load()
        snap = current_snapshot(store, (config, rev))
        roots = _root_aliases(config, store.roots)
        proj = match_project_guide(snap, local_guide(), roots=roots) if include_guide else None
        return list_categories(snap, kind, proj)

    @app.get("/api/products/{product_id}/partners")
    def get_product_partners(product_id: str) -> dict:
        validate_filename(product_id)
        snap = current_snapshot(store)
        prod = next((p for p in snap.products if p.id == product_id and not p.hidden and not p.unassigned), None)
        if prod is None:
            raise HTTPException(404, "Unknown product")
        return {
            "product_id": product_id,
            "formal": partners(prod),
            "explicit": prod.partners is not None,
            "inherited": inherited_partners(snap, product_id),
        }

    @app.get("/api/products/{product_id}/relations")
    def get_product_relations(product_id: str) -> dict:
        validate_filename(product_id)
        snap = current_snapshot(store)
        try:
            return product_relations(snap, product_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/relations/discover")
    def discover_relations(body: DiscoverRelationsRequest | None = None) -> dict:
        req = body or DiscoverRelationsRequest()
        config, rev = store.load()
        snap = current_snapshot(store, (config, rev))
        roots = _root_aliases(config, store.roots)
        candidates = discover_relation_candidates(
            snap, roots=roots,
            product_ids=set(req.product_ids) if req.product_ids else None,
            include_unauthorized=req.include_unauthorized,
        )
        result: dict[str, object] = {
            "revision": snap.revision,
            "candidates": candidates,
            "persisted": False,
        }
        if req.persist and candidates:
            ops = [
                PatchOp(op="propose_relation_candidate", candidate=RelationCandidate.model_validate(c))
                for c in candidates
            ]
            change = store.apply_patch(
                PatchDocument(actor="human", ops=ops, description="discover relation candidates"),
                expected_revision=req.expected_revision,
                require_revision=config.schema_version >= 2,
            )
            result["persisted"] = True
            result["change"] = change.model_dump(mode="json")
        return result

    @app.post("/api/project-guide/admit/{guide_id}")
    def admit_guide(guide_id: str, body: AdmitGuideRequest | None = None) -> dict:
        req = body or AdmitGuideRequest()
        guide = local_guide()
        pid, ops = build_admit_guide_ops(store, guide, guide_id, product_id=req.product_id)
        require_rev = store.load()[0].schema_version >= 2
        change = store.apply_patch(
            PatchDocument(actor="human", ops=ops, description=f"admit guide:{guide_id} -> {pid}"),
            expected_revision=req.expected_revision,
            dry_run=req.dry_run,
            require_revision=require_rev,
        )
        return {"product_id": pid, "guide_id": guide_id, "change": change.model_dump(mode="json")}

    @app.post("/api/project-guide/open/{key}")
    def open_guide_folder(key: str) -> dict[str, bool]:
        # Accept only opaque IDs from the local index, never a caller-supplied path.
        folder = local_guide()["folders"].get(key)
        if not folder:
            raise HTTPException(404, "目录不在索引中")
        target = Path(folder)
        if (not target.is_absolute() or target == target.parent or
                (os.name == "nt" and not re.fullmatch("[A-Za-z]:", target.drive)) or
                ".." in target.parts or target.resolve() != target or
                not target.is_dir()):
            raise HTTPException(404, "目录已移动、断开或路径发生重定向")
        launch = launcher if launcher is not None else subprocess.Popen
        try:
            launch(["explorer.exe", str(target)], shell=False)
        except OSError as exc:
            raise HTTPException(503, "无法打开文件资源管理器") from exc
        return {"opened": True}

    @app.post("/api/query")
    def query(body: Browse) -> dict:
        config, rev = store.load()
        return browse(current_snapshot(store, (config, rev)), body, roots=_root_aliases(config, store.roots))

    @app.get("/api/settings/ai")
    def get_ai() -> dict:
        return assistant.settings(store)

    @app.put("/api/settings/ai")
    def put_ai(body: assistant.Settings) -> dict:
        return assistant.settings(store, body)

    @app.put("/api/settings/ai/access")
    def put_ai_access(body: assistant.AccessUpdate) -> dict:
        return assistant.set_access(store, body)

    @app.post("/api/settings/ai/test")
    def test_ai(body: assistant.Settings | None = None) -> dict:
        return assistant.test_connection(store, body)

    @app.post("/api/settings/ai/models")
    def list_ai_models(body: assistant.ModelProbe | None = None) -> dict:
        return assistant.list_models(store, body)

    @app.get("/api/settings/roots")
    def get_roots() -> dict:
        return {"roots": store.list_roots()}

    @app.post("/api/settings/roots")
    def post_root(body: RootRequest) -> dict:
        return {"roots": store.add_root(body.path, body.alias)}

    @app.delete("/api/settings/roots/{alias}")
    def delete_root(alias: str) -> dict:
        return {"roots": store.remove_root(alias)}

    @app.get("/api/settings/storage")
    def storage_info() -> dict:
        return {"path": str(store.data_dir), "selectable": selectable(store)}

    @app.post("/api/settings/storage")
    def change_storage(body: StorageRequest) -> dict:
        nonlocal store, manager
        try:
            new = migrate(manager, body.source, body.path, body.revision)
        except (TaskAlreadyRunningError, TimeoutError) as exc:
            raise HTTPException(423, "扫描、同步或写入正在进行，请稍后重试") from exc
        except OSError as exc:
            raise HTTPException(422, f"无法复制数据，当前库未切换：{exc}") from exc
        store = scheduler.store = new
        manager = scheduler.manager = TaskManager(new)
        return {"path": str(new.data_dir)}

    @app.post("/api/settings/roots/pick")
    def pick_root(storage: bool = False) -> dict:
        if os.name != "nt":
            raise HTTPException(501, "Folder picker is only supported on Windows")
        title = "选择核心数据存储文件夹" if storage else "选择要授权给 Bone Deck 扫描的文件夹"
        script = (
            "import ctypes, tkinter as tk; from tkinter import filedialog; "
            "ctypes.windll.shcore.SetProcessDpiAwareness(1) if hasattr(ctypes.windll, 'shcore') else None; "
            "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True); "
            "root.update(); "
            f"p = filedialog.askdirectory(parent=root, title={title!r}); "
            "root.destroy(); print(p or '', end='')"
        )
        try:
            py = Path(sys.executable)
            py_cli = py.with_name("python.exe")
            exe = str(py_cli if py_cli.is_file() else py)
            proc = subprocess.run(
                [exe, "-X", "utf8", "-c", script],
                capture_output=True, text=True, encoding="utf-8", timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            raw = proc.stdout.strip()
            picked = os.path.normpath(raw) if raw else None
            return {"path": picked}
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, f"无法打开文件夹选择弹窗：{exc}") from exc

    @app.post("/api/ai/chat")
    def chat(body: assistant.Chat) -> dict:
        return assistant.chat(store, body)

    @app.post("/api/ai/chat/stream")
    def chat_stream(body: assistant.Chat) -> StreamingResponse:
        return StreamingResponse(
            assistant.chat_stream(store, body),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/config")
    def config() -> dict[str, object]:
        value, revision = store.load()
        return {"config": value, "revision": revision}

    @app.post("/api/config/validate")
    def validate(value: Annotated[dict[str, object] | None, Body()] = None) -> ValidationReport:
        try:
            candidate = AtlasConfig.model_validate(value) if value is not None else None
            return store.validate_config(candidate)
        except (ValueError, YAMLError) as exc:
            return ValidationReport(valid=False, errors=[str(exc)])

    @app.post("/api/apply")
    def apply(body: ApplyRequest) -> ApplyResult:
        body.require_note_versions()
        require_rev = store.load()[0].schema_version >= 2
        return store.apply_patch(
            PatchDocument(actor=body.actor, ops=body.ops, description=body.description),
            expected_revision=body.expected_revision, dry_run=body.dry_run,
            require_revision=require_rev,
            scope_products=set(body.scope_products) if body.scope_products is not None else None,
            scope_ops=set(body.scope_ops) if body.scope_ops is not None else None,
        )

    @app.post("/api/undo")
    def undo(body: UndoRequest | None = None) -> ApplyResult:
        body = body or UndoRequest()
        require_rev = store.load()[0].schema_version >= 2
        return store.undo(
            undo_id=body.undo_id, expected_revision=body.expected_revision,
            require_revision=require_rev,
        )

    @app.get("/api/notes/{product_id}")
    def get_note(product_id: str) -> dict[str, str | None]:
        validate_filename(product_id)
        snapshot = current_snapshot(store)
        product = next((product for product in snapshot.products if product.id == product_id), None)
        if product is None:
            raise HTTPException(404, "Unknown product")
        return {"product_id": product_id, "note": product.note, "revision": snapshot.revision,
                "note_revision": product.note_revision}

    @app.put("/api/notes/{product_id}")
    def put_note(product_id: str, body: NoteRequest) -> ApplyResult:
        patch = PatchDocument(ops=[PatchOp(
            op="set_note", product_id=product_id, note=body.note, temp_binding_path=body.temp_binding_path,
            expected_note_revision=body.expected_note_revision,
        )])
        require_rev = store.load()[0].schema_version >= 2
        return store.apply_patch(
            patch, expected_revision=body.expected_revision, require_revision=require_rev,
        )

    @app.post("/api/covers/{entity_type}/{entity_id}")
    def upload_cover(
        entity_type: Literal["product", "cluster"], entity_id: str, file: UploadFile,
        expected_revision: Annotated[str | None, Form()] = None,
        temp_binding_path: Annotated[str | None, Form()] = None,
    ) -> ApplyResult:
        try:
            contents = file.file.read(COVER_UPLOAD_MAX_BYTES + 1)
            return save_manual_cover(
                store, entity_type, entity_id, contents, filename=file.filename,
                expected_revision=expected_revision, temp_binding_path=temp_binding_path,
            )
        except ConflictError:
            raise
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/tasks/scan", status_code=202)
    def scan(body: ScanRequest | None = None) -> TaskState:
        options = body or ScanRequest()
        return run_scan(manager, incremental=options.incremental, discover=options.discover, background=True)

    @app.post("/api/tasks/sync", status_code=202)
    def sync(body: SyncRequest | None = None) -> TaskState:
        options = body or SyncRequest()
        return run_sync_task(
            manager, dry_run=options.dry_run, skip_scan=options.skip_scan,
            local_only_build=options.local_only_build, background=True,
        )

    @app.get("/api/tasks/status")
    def task_status() -> dict[TaskKind, TaskState]:
        return manager.status()

    @app.post("/api/actions/open-file")
    def open_file(body: FileRequest) -> dict[str, bool]:
        return open_binding(body.binding_id, vscode=False, rel=body.rel_path)

    def open_binding(binding_id: str, *, vscode: bool, rel: str | None = None) -> dict[str, bool]:
        config, revision = store.load()
        snapshot = current_snapshot(store, (config, revision))
        binding = next(
            (binding for product in snapshot.products for binding in product.bindings if binding.binding_id == binding_id),
            None,
        )
        if binding is None:
            raise HTTPException(404, "Unknown binding")
        try:
            target = resolve_alias_path(binding.path, _root_aliases(config, store.roots))
        except ValueError as exc:
            raise HTTPException(404, "Binding target is unavailable") from exc
        if not target.is_dir():
            raise HTTPException(404, "Binding target is unavailable")
        if rel is not None:
            owner = next(p for p in snapshot.products if binding in p.bindings)
            listed = any(f.binding_id == binding_id and f.rel_path == rel for f in owner.recent_files)
            documented = any(d.source_path == f"{binding.path}/{rel}" for d in owner.memory_docs)
            try:
                validate_relative_path(rel)
            except ValueError as exc:
                raise HTTPException(400, "文件路径受限") from exc
            if not (listed or documented) or Path(rel).suffix.lower() not in _OPEN_TYPES:
                raise HTTPException(400, "文件未收录或类型受限，请定位目录")
            try:
                root = target.resolve(strict=True)
                target = (root / rel).resolve(strict=True)
                if root not in target.parents or target.suffix.lower() not in _OPEN_TYPES or not target.is_file():
                    raise HTTPException(400, "文件路径或类型受限")
            except (OSError, ValueError, RuntimeError) as exc:
                raise HTTPException(404, "文件不可用") from exc
        launch = launcher if launcher is not None else subprocess.Popen
        command = [_vscode_executable(), "--"] if vscode else ["explorer.exe"]
        try:
            launch([*command, str(target)], shell=False)
        except OSError as exc:
            raise HTTPException(503, "Could not launch the local application") from exc
        return {"opened": True}

    @app.post("/api/actions/open-explorer")
    def open_explorer(body: BindingRequest) -> dict[str, bool]:
        return open_binding(body.binding_id, vscode=False)

    @app.post("/api/actions/open-vscode")
    def open_vscode(body: BindingRequest) -> dict[str, bool]:
        return open_binding(body.binding_id, vscode=True)

    def desktop_paths():
        roots = _root_aliases(store.load()[0], store.roots)
        return runtime_path(store.data_dir / "desktop-settings.json", store.data_dir, roots), roots

    @app.get("/api/settings/desktop")
    def desktop_settings() -> DesktopSettings:
        path, _ = desktop_paths()
        try:
            return DesktopSettings.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return DesktopSettings(auto_fill=True, gesture="B")

    @app.put("/api/settings/desktop")
    def save_desktop_settings(body: DesktopSettings) -> DesktopSettings:
        path, roots = desktop_paths()
        if "hide_empty_groups" not in body.model_fields_set:
            body.hide_empty_groups = desktop_settings().hide_empty_groups
        atomic_write(path, body.model_dump_json(indent=2).encode(), store.data_dir, roots)
        return body

    @app.get("/api/settings/scan-schedule")
    def schedule() -> ScanSchedule:
        return scheduler.read()

    @app.put("/api/settings/scan-schedule")
    def set_schedule(body: ScheduleUpdate) -> ScanSchedule:
        return scheduler.update(body)

    @app.get("/preview/{asset:path}")
    def preview(asset: str) -> Response:
        name = asset or "index.html"
        headers = {"Cache-Control": "no-store"}
        try:
            if name not in {"index.html", "data/snapshot.json"}:
                if not name.startswith("data/"):
                    raise ValueError
                webp_reference(name[5:])
            roots = _root_aliases(store.load()[0], store.roots)
            path = runtime_path(store.dist_web_dir / name, store.data_dir, roots)
        except ValueError as exc:
            raise HTTPException(404) from exc
        if not path.is_file():
            if name == "index.html":
                return Response("尚未构建手机预览，请在工作台设置中选择「构建本地手机预览」。",
                                media_type="text/plain", headers=headers)
            raise HTTPException(404)
        return FileResponse(path, headers=headers)

    @app.get("/media/{directory}/{filename}")
    def media(directory: Literal["thumbs", "covers"], filename: str) -> FileResponse:
        try:
            webp_reference(f"{directory}/{filename}")
            config, _ = store.load()
            target = runtime_path(
                store.data_dir / directory / filename, store.data_dir, _root_aliases(config, store.roots),
            )
        except ValueError as exc:
            raise HTTPException(404, "Media file not found") from exc
        if not target.is_file():
            raise HTTPException(404, "Media file not found")
        return FileResponse(target, media_type="image/webp", headers={"Cache-Control": "private, no-cache"})

    web_dist = resolve_web_dist()
    if (web_dist / "workbench-c2/index.html").is_file():
        @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/index.html", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/workbench", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/workbench/", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/workbench/index.html", methods=["GET", "HEAD"], include_in_schema=False)
        def desktop_entry(request: Request) -> RedirectResponse:
            query = request.url.query
            return RedirectResponse("/workbench-c2/" + ("?" + query if query else ""))

    if (web_dist / "workbench-c2/index.html").is_file() or (web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="workbench")
    return app
