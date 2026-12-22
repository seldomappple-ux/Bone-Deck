# Bone Deck (Project Atlas) V1 Backend & CLI Specification

> 2026-12-13 更新。本文保留 V1 的基础约定。最新视图、搜索、归属、收支、AI、笔记并发和发布规则见 [工作台后端联调说明](WORKBENCH_API.md)。冲突处以联调说明为准。

> Repository: `D:\code\VS Code\Bone Deck`
> Runtime Data & Publish Root: `D:\_ProjectAtlas\` (configurable via `ATLAS_DATA_DIR` env var for tests; defaults strictly to `D:\_ProjectAtlas`).
> **ZERO-INTRUSION RED LINE**: Never write any file to scan roots (`D:\code\VS Code`, `D:\project`, `D:\code\PlatformIO`). All runtime writes must stay strictly inside `ATLAS_DATA_DIR`.

---

## 1. Directory Layout

### Codebase (`D:\code\VS Code\Bone Deck`)
```text
src/atlas/
├── __init__.py
├── constants.py        # Root aliases, blacklists, noise extensions, budgets, defaults
├── models.py           # Pydantic models for Cluster, Product, Binding, Relation, Snapshot, Patch, Task
├── paths.py            # Alias resolution (vscode:, project:, pio:), strict safety & normalization
├── store.py            # ruamel.yaml unified R/W, file lock, atomic replace, optimistic lock, field-level undo, solidification
├── guide.py            # Auto-generates ~30-line AGENT_GUIDE.md in ATLAS_DATA_DIR
├── scanner.py          # Safe read-only scanner, git/file dates, multi-dir aggregation, memory extraction
├── media.py            # Path-level throttled image sampling, WebP conversion, budget enforcement, cover upload
├── tasks.py            # Single-instance background task manager (scan/sync) with persisted status JSON for Web+CLI sharing
├── sync.py             # Whitelist static data publisher (dist-web/data) + Windows OpenSSH ssh+tar atomic deployment
├── api.py              # FastAPI app (127.0.0.1, Host/Origin/token checks, REST endpoints, local actions by binding_id)
└── cli.py              # Typer CLI (serve, scan, list, validate, apply, cover, sync)
tests/
├── test_paths_and_store.py
├── test_scanner_and_media.py
├── test_api_and_security.py
├── test_sync_and_cli.py
```

### Runtime Data Directory (`D:\_ProjectAtlas\`)
```text
D:\_ProjectAtlas\
├── AGENT_GUIDE.md       # Auto-generated ~30-line AI quickstart guide
├── atlas.yaml           # Human/AI-maintained config (comments preserved via ruamel.yaml)
├── notes\               # Hand-written markdown notes: notes\<product_id>.md
├── covers\              # Uploaded cover originals (covers\originals\<id>.<ext>) & WebP (covers\<id>.webp)
├── cache\
│   ├── snapshot.json    # Full local scan cache
│   ├── tasks.json       # Shared single-instance background task status (scan/sync)
│   └── undo_log.json    # Field-level undo history
├── thumbs\              # Sampled WebP thumbnails
└── dist-web\            # Static publish bundle (data/snapshot.json, data/thumbs, data/covers)
```

---

## 2. Data Model & Concurrency Rules

1. **Path Aliases** (`atlas.yaml` MUST NOT store absolute drive paths):
   - `vscode:` -> `D:\code\VS Code`
   - `project:` -> `D:\project`
   - `pio:` -> `D:\code\PlatformIO`
   - Format: `<alias>:<forward/slash/relative/path>` (e.g., `project:最强毛线轴 （最强是设计目标）`).
   - Reject absolute paths, `..` traversal, backslashes normalized to `/` or rejected cleanly.
2. **Entities**:
   - **Cluster**: `id`, `name`, `order` (int), `cover` (optional relative path), `local_only` (bool, default false).
   - **Product**: `id` (stable), `name`, `cluster_id` (optional str, None = unassigned), `status` (`incubating` | `active` | `maintaining` | `completed` | `archived`), `hidden` (bool, default false), `local_only` (bool, default false), `cover` (optional), `bindings` (list of `{binding_id, path, role}` where `role` in `code` | `firmware` | `design` | `3d` | `media` | `misc`).
   - **Unassigned Solidification**: Unregistered scanned directories get a deterministic temp ID `<alias>__<dirname>` (e.g., `project__发光卡贴`). On ANY write operation (assign cluster, bind multi-dir, set cover, write note, change status/hidden/local_only/name, add relation), automatically register it as a fixed `product_id` in `atlas.yaml` with its binding so notes/covers never become orphans.
   - **Ignored vs Archived**: Noise dirs go in `ignored_paths` (skipped by scanner); old projects use `status: archived`.
   - **Relations**: Directed acyclic graph (reject self-loops and cycles). Types: `evolved_from`, `companion_of`, `forked_from`. Note: `companion_of` is semantically bidirectional/symmetric; cycle detection must prevent directed cycles in `evolved_from`/`forked_from` and prevent duplicate/self links across all relation types (and treat `evolved_from`/`forked_from` as strict DAG).
3. **Unified Write & Concurrency**:
   - Web API and CLI share `AtlasStore`.
   - `ruamel.yaml` (`typ="rt"`) preserving comments and layout; reject duplicate YAML keys on load (`allow_duplicate_keys = False`).
   - File lock (`msvcrt.locking` on Windows / lockfile with timeout) + atomic temp-file replace (`os.replace`).
   - **Optimistic Lock**: Every read returns `revision` (SHA-256 hex digest of `atlas.yaml` content). Every mutation accepts `expected_revision`; if mismatched, raise `ConflictError` (HTTP 409) without overwriting.
   - **Field-Level Undo**: Record each mutation as an entry `{undo_id, timestamp, description, inverse_ops}` in `cache/undo_log.json`. Executing undo applies only the inverse field changes onto the current `atlas.yaml` (preserving unrelated edits made since).

---

## 3. Scanner Engine, Memory Extraction & Image Pipeline

1. **Safe Scanning**:
   - Traverse only real subdirectories under the 3 roots; skip junctions, symlinks, and reparse points (`os.path.islink` + Windows `FILE_ATTRIBUTE_REPARSE_POINT`).
   - Never skip a root child solely by directory name (e.g., `新建文件夹` must be scanned).
   - Blacklist dirs (anywhere in walk): `node_modules`, `.venv`, `venv`, `dist`, `build`, `build_host`, `.git`, `.vscode`, `__pycache__`, `.pnpm-store`, `.local-runtime`, `.pio`, `.tmp-tests`, `test-results`, `tmp`, `logs`, `out`, `output`, `scratch`.
   - Noise file extensions / names skipped when picking "latest files": `.log`, `.tmp`, `.lock`, `.blend1`, `.ds_store`, `thumbs.db`, and 0-byte empty files.
   - Limited probing: probe 2–3 levels down to detect project markers like `platformio.ini`, `package.json`, `pyproject.toml`, `.git`.
   - Subprocess safety: NEVER `shell=True`. Always pass argument lists and `--` before paths (e.g., `["git", "-C", dir_path, "log", ...]`).
2. **Dates & Recent Files**:
   - 3 dated fields with provenance (`{date, source, path?}`):
     1. `earliest_record`: earliest doc date or git first commit (`git log --reverse --format=%cI -n 1`, fallback earliest valid file mtime).
     2. `latest_activity`: max of git latest commit and filtered file mtimes.
     3. `latest_progress`: mtime or entry date of highest-priority progress doc.
   - Multi-directory aggregation: dates = union across all bound dirs; `recent_files` = top 5 across all bound dirs sorted by mtime desc, each tagged with `role`, `binding_id`, `rel_path`, `mtime`, `size`.
3. **Memory Document Extraction Priority**:
   1. `.agents/PROGRESS.md` & `.agents/current.yaml` (extract `summary`, `stage`, `blocker`, `next`)
   2. `.agents/profile.yaml` & `.agents/project.yaml`
   3. Root `PROGRESS.md` (if both `.agents/PROGRESS.md` and root `PROGRESS.md` exist — e.g. `WinStart` — extract BOTH with distinct `source_path` and `updated_at`!)
   4. `START_HERE.md` / `AGENTS.md`
   5. `README_中文.md` / `README.md` / `PRD.md`
   6. `CHANGELOG.md` / `Entries\`
   - Special subsystem status files (e.g., `CURRENT_STATUS.md` in `Boneflow` or subdirs): extract with `is_subsystem: true` and `scope` label; DO NOT overwrite main progress.
   - Fallback for doc-less projects: `file_type_pills` (e.g., `3MF`, `STL`, `BLEND`, `PSD`, `PlatformIO`, `Python`), `recent_files`, `thumbs`, and `notes/<product_id>.md`.
4. **Image Throttling & Cover Upload**:
   - Path-level throttling: per directory cap depth (e.g. max depth 4) and max candidate image files inspected (e.g. max 200 candidates per dir / 400 per product) BEFORE decoding with Pillow; sort candidates by priority (name hints like `cover`/`render`/`preview` + mtime) before decoding.
   - Budget: max 1 auto cover + 3–4 gallery images per product, encoded as WebP (e.g. max 800px cover / 600px gallery, quality 78). Total `thumbs/` budget 15–20MB (prioritize primary covers if budget tight; downscale/drop gallery first). For multi-dir products, prioritize `design`, `3d`, `media` roles.
   - Manual cover upload (`covers/`): validate real image magic/header via Pillow `verify()`, enforce size limit (e.g. 20MB) and max pixel dimensions (e.g. 12000x12000), save original to `covers/originals/<id>.<ext>`, re-encode stripping EXIF/metadata to `covers/<id>.webp` (max 1200px). Manual cover always overrides auto-sampled cover.

---

## 4. Local FastAPI Server & Security

- Bind strictly to `127.0.0.1` (default port `8765`).
- Host header check (`127.0.0.1`, `localhost`), Origin check on mutating requests, and per-session write token (`X-Atlas-Token`, returned by `GET /api/meta` when Origin/Host is local).
- Single-instance background task runner (`tasks.py`) for `scan` and `sync`, storing live state in `cache/tasks.json` so CLI and Web share task visibility and prevent overlapping runs.
- Local quick actions (`POST /api/actions/open-explorer`, `POST /api/actions/open-vscode`) ONLY accept a registered `binding_id` (looked up server-side from `atlas.yaml` / `snapshot.json`); NEVER accept arbitrary filesystem paths from the client. Use `subprocess.Popen` with `shell=False` and safe argument arrays.
- Endpoints:
  - `GET /api/meta` (mode, revision, write_token, roots, counts)
  - `GET /api/snapshot` (full local snapshot + config merged view + monthly timeline index)
  - `GET /api/config` & `POST /api/config/validate`
  - `POST /api/apply` (unified batch patch with `expected_revision`, returns new `revision` + `undo_id`)
  - `POST /api/undo` (field-level undo of last or specified `undo_id`)
  - `GET /api/notes/{product_id}` & `PUT /api/notes/{product_id}` (auto-solidifies unassigned product!)
  - `POST /api/covers/{entity_type}/{entity_id}` (multipart upload; auto-solidifies if unassigned product)
  - `POST /api/tasks/scan`, `POST /api/tasks/sync`, `GET /api/tasks/status`
  - `POST /api/actions/open-explorer`, `POST /api/actions/open-vscode`
  - Static file serving for `/media/thumbs/*` and `/media/covers/*` (and optional `dist-web` mount when present).

---

## 5. Whitelist Publish & Atomic SSH Sync

- Build `dist-web/data/`:
  - `data/snapshot.json`: filtered copy excluding `local_only: true` clusters/products, `ignored_paths`, absolute Windows paths, raw full markdown docs (keep extracted summaries/sanitized excerpts), and `covers/originals/`.
  - `data/thumbs/` & `data/covers/`: only WebP files referenced by published entities.
- `atlas sync --dry-run`: computes diff vs previous publish manifest (`dist-web/data/publish_manifest.json`) and prints added/removed/updated products and files without uploading.
- SSH deployment (configured in `atlas.yaml` under `sync:` section: `host`, `user`, `port`, `remote_dir`, `ssh_key`, etc.):
  - Uses local Windows `ssh` + `tar` pipe (`shell=False`): streams tar of `dist-web/` into `<remote_dir>.tmp`, verifies marker/manifest integrity on remote, then atomically swaps (`rm -rf <remote_dir>.bak && mv <remote_dir> <remote_dir>.bak && mv <remote_dir>.tmp <remote_dir>` or safe atomic swap when `<remote_dir>` doesn't exist yet), so interrupted transfers never corrupt live `<remote_dir>`.

---

## 6. CLI (`atlas`)

All commands use the exact same store/scanner/sync modules as FastAPI:
- `atlas serve [--host 127.0.0.1] [--port 8765] [--no-browser]`
- `atlas scan [--incremental/--full]`
- `atlas list [--unassigned] [--json]`
- `atlas validate`
- `atlas apply <patch.json> [--dry-run] [--revision <rev>]`
- `atlas cover <entity_id> <img_path> [--type product|cluster]`
- `atlas sync [--dry-run] [--skip-scan] [--local-only-build]`
