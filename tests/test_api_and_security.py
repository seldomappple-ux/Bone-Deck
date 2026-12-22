"""Exercise the local HTTP contract using isolated runtime and scan roots."""

import json
import os
import time
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from atlas.api import create_app
from atlas.models import Snapshot, TaskKind
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore
from atlas.tasks import TaskAlreadyRunningError, TaskManager


@pytest.fixture
def store(tmp_path: Path) -> AtlasStore:
    roots = {alias: tmp_path / alias for alias in ("vscode", "project", "pio")}
    for root in roots.values():
        root.mkdir()
    (roots["project"] / "--project folder").mkdir()
    store = AtlasStore(tmp_path / "runtime", roots=roots)
    store.apply_patch({"ops": [{"op": "upsert_product", "product": {
        "id": "app", "name": "App",
        "bindings": [{"binding_id": "primary", "path": "project:--project folder"}],
    }}]})
    return store


@pytest.fixture
def client(store: AtlasStore):
    with TestClient(create_app(store)) as client:
        yield client


def token(client: TestClient) -> dict[str, str]:
    return {"X-Atlas-Token": client.get("/api/meta").json()["write_token"]}


def test_project_guide_is_private_and_opens_only_listed_folders(store: AtlasStore, tmp_path: Path):
    calls = []
    folder = tmp_path / "设计 素材"
    folder.mkdir()
    index = store.data_dir / "project-guide.json"
    with TestClient(create_app(store, launcher=lambda args, shell: calls.append((args, shell)))) as client:
        assert client.get("/api/project-guide").json()["projects"] == []
        index.write_text(json.dumps({"projects": [], "folders": {
            "known": str(folder), "file": str(index), "missing": str(folder / "missing"),
        }}), encoding="utf8")
        headers = token(client)
        path = "/api/project-guide/open/"
        assert client.post(path + "known").status_code == 403
        for key in ("unknown", "file", "missing"):
            assert client.post(path + key, headers=headers).status_code == 404
        assert client.post(path + "known", headers=headers).status_code == 200
        assert calls == [(["explorer.exe", str(folder)], False)]
        assert str(folder) not in client.get("/api/snapshot").text


def test_guide_refreshes_photo_gallery_from_snapshot(tmp_path: Path):
    photo = tmp_path / "Photo"
    folder = photo / "shoot"
    folder.mkdir(parents=True)
    store = AtlasStore(tmp_path / "data", roots={"photo": photo, **{
        key: tmp_path / key for key in ("vscode", "project", "pio")
    }})
    store.apply_patch({"ops": [{"op": "upsert_product", "product": {
        "id": "shoot", "name": "shoot", "bindings": [{"binding_id": "b", "path": "photo:shoot"}],
    }}]})
    index = store.data_dir / "project-guide.json"
    index.write_text(json.dumps({"projects": [{"refs": ["shoot"]}, {"refs": ["other", "shoot"]}],
                                 "folders": {}}), encoding="utf8")
    Image.new("RGB", (60, 40)).save(folder / "cover.jpg")
    before = scan_workspace(store).products[0].thumbs
    with TestClient(create_app(store)) as client:
        assert client.get("/api/project-guide").json()["projects"][0]["photos"] == before
        (folder / "After").mkdir()
        Image.new("RGB", (40, 60)).save(folder / "After" / "frame.jpg")
        after = scan_workspace(store).products[0].thumbs
        assert len(after) == 1 and before != after
        projects = client.get("/api/project-guide").json()["projects"]
        assert projects[0]["photos"] == after
        assert projects[1]["albums"] == [{"id": "shoot", "name": "shoot", "images": after}]


@pytest.mark.parametrize("host", ["example.test", "localhost.evil", "127.0.0.2", "[::2]", "localhost:bad", "localhost:99999"])
def test_rejects_nonlocal_host(client: TestClient, host: str):
    assert client.get("/api/meta", headers={"Host": host}).status_code == 403


@pytest.mark.parametrize("origin", ["null", "https://localhost", "http://evil.test", "http://localhost/"])
def test_rejects_nonlocal_origin(client: TestClient, origin: str):
    headers = {**token(client), "Origin": origin}
    assert client.post("/api/config/validate", headers=headers).status_code == 403
    assert client.get("/api/meta", headers=headers).status_code == 403


def test_local_meta_and_write_token(client: TestClient, store: AtlasStore):
    meta = client.get("/api/meta", headers={"Host": "[::1]:8765", "Origin": "http://localhost:8765"}).json()
    assert meta["mode"] == "local"
    assert meta["roots"] == ["pio", "project", "vscode"]
    assert meta["counts"]["products"] == 1
    for headers in ({}, {"X-Atlas-Token": "wrong"}, {"X-Atlas-Token": "invalid\u00e9"}):
        # Header values can contain non-ASCII bytes at the HTTP boundary.
        raw_headers = {key: value.encode("latin-1") for key, value in headers.items()}
        assert client.post("/api/config/validate", headers=raw_headers).status_code == 403
    other = TestClient(create_app(store))
    assert token(other) != token(client)
    assert other.post("/api/config/validate", headers=token(client)).status_code == 403
    valid = client.post("/api/config/validate", headers={**token(client), "Origin": "http://127.0.0.1:8765"})
    assert valid.json() == {"valid": True, "errors": []}


def test_apply_preview_conflict_undo_and_merged_cache(client: TestClient, store: AtlasStore):
    scan_workspace(store)
    headers = token(client)
    before = client.get("/api/config").json()["revision"]
    patch = {"ops": [{"op": "update_product", "product_id": "app", "changes": {"name": "New name"}}]}
    preview = client.post("/api/apply", headers=headers, json={**patch, "expected_revision": before, "dry_run": True})
    assert preview.status_code == 200 and preview.json()["dry_run"]
    assert client.get("/api/snapshot").json()["revision"] == before

    external = AtlasStore(store.data_dir, roots=store.roots).apply_patch({"ops": [
        {"op": "update_product", "product_id": "app", "changes": {"status": "active"}},
    ]})
    assert client.post("/api/apply", headers=headers, json={**patch, "expected_revision": before}).status_code == 409
    result = client.post("/api/apply", headers=headers, json={**patch, "expected_revision": external.revision})
    assert result.status_code == 200
    snapshot = client.get("/api/snapshot").json()
    assert snapshot["revision"] == result.json()["revision"]
    assert snapshot["products"][0]["name"] == "New name"
    undo = {"undo_id": result.json()["undo_id"]}
    assert client.post("/api/undo", headers=headers, json={**undo, "expected_revision": before}).status_code == 409
    assert client.post(
        "/api/undo", headers=headers, json={**undo, "expected_revision": snapshot["revision"]},
    ).status_code == 200
    restored = client.get("/api/snapshot").json()["products"][0]
    assert (restored["name"], restored["status"]) == ("App", "active")
    assert client.post("/api/apply", headers=headers, json={"ops": [{"op": "bad"}]}).status_code == 422


def test_note_solidifies_temporary_product(client: TestClient, store: AtlasStore):
    (store.roots["project"] / "fresh").mkdir()
    scan_workspace(store)
    initial = client.get("/api/snapshot").json()
    temporary = next(product for product in initial["products"] if product["unassigned"])
    endpoint = "/api/notes/" + temporary["id"]
    assert client.get(endpoint).json()["note"] is None
    save = client.put(endpoint, headers=token(client), json={
        "note": "# Progress", "expected_revision": initial["revision"], "temp_binding_path": "project:fresh",
    })
    assert save.status_code == 200
    assert client.get(endpoint).json()["note"] == "# Progress"
    products = client.get("/api/snapshot").json()["products"]
    product = next(product for product in products if product["id"] == temporary["id"])
    assert not product["unassigned"]
    assert product["bindings"] == temporary["bindings"]
    assert product["note"] == "# Progress"


def image_bytes(fmt: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (40, 30), "red").save(buffer, format=fmt)
    return buffer.getvalue()


def test_cover_upload_and_media_boundary(client: TestClient, store: AtlasStore, tmp_path: Path):
    endpoint = "/api/covers/product/app"
    headers = token(client)
    valid = {"file": ("cover.png", image_bytes("PNG"), "image/png")}
    assert client.post(endpoint, headers=headers, files=valid, data={"expected_revision": "stale"}).status_code == 409
    assert client.post(endpoint, headers=headers, files={"file": ("fake.webp", b"invalid")}).status_code == 400
    assert not list(store.originals_dir.iterdir())
    response = client.post(endpoint, headers=headers, files=valid)
    assert response.status_code == 200
    assert client.get("/api/snapshot").json()["products"][0]["cover"] == "covers/app.webp"
    (store.thumbs_dir / "thumb.webp").write_bytes(image_bytes("WEBP"))
    (store.originals_dir / "private.webp").write_bytes(image_bytes("WEBP"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.webp").write_bytes(image_bytes("WEBP"))
    link = store.covers_dir / "redirect"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    for url in ("/media/covers/app.webp", "/media/thumbs/thumb.webp"):
        media = client.get(url)
        assert media.status_code == 200
        assert media.headers["content-type"] == "image/webp"
        assert Image.open(BytesIO(media.content)).format == "WEBP"
    for url in (
        "/media/covers/originals/cover.png", "/media/covers/originals%2Fprivate.webp",
        "/media/covers/%2e%2e%2Fthumbs%2Fthumb.webp", "/media/covers/..%5Cthumbs%5Cthumb.webp",
        "/media/covers/redirect%2Fprivate.webp", "/media/covers/app.webp%3Aprivate",
    ):
        assert client.get(url).status_code == 404


def test_actions_resolve_only_known_bindings(store: AtlasStore, monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[list[str], bool]] = []

    def launch(args: list[str], *, shell: bool) -> None:
        calls.append((args, shell))

    monkeypatch.setattr("atlas.api._vscode_executable", lambda: "code")
    client = TestClient(create_app(store, launcher=launch))
    headers = token(client)
    (store.roots["project"] / "unassigned").mkdir()
    scanned = scan_workspace(store)
    cached_binding = next(p.bindings[0] for p in scanned.products if p.unassigned)
    for action, binding in (("open-explorer", "primary"), ("open-vscode", cached_binding.binding_id)):
        endpoint = "/api/actions/" + action
        assert client.post(endpoint, headers=headers, json={"binding_id": "unknown"}).status_code == 404
        assert client.post(endpoint, headers=headers, json={"path": "project:unassigned"}).status_code == 422
        assert client.post(endpoint, headers=headers, json={"binding_id": binding, "path": "outside"}).status_code == 422
        assert client.post(endpoint, headers=headers, json={"binding_id": binding}).status_code == 200
    assert calls == [
        (["explorer.exe", str(store.roots["project"] / "--project folder")], False),
        (["code", "--", str(store.roots["project"] / "unassigned")], False),
    ]


def wait_for_task(manager: TaskManager, kind: TaskKind) -> dict:
    for _ in range(200):
        state = manager.status()[kind]
        if state.finished_at:
            return state.model_dump(mode="json")
        time.sleep(0.02)
    pytest.fail(f"Timed out waiting for {kind}")


def test_task_conflicts_and_status(client: TestClient, store: AtlasStore, monkeypatch: pytest.MonkeyPatch):
    entered = Event()
    released = Event()

    def blocking_scan(store: AtlasStore, incremental: bool = True) -> Snapshot:
        entered.set()
        assert released.wait(5)
        return Snapshot()

    monkeypatch.setattr("atlas.catalog.scan_workspace", blocking_scan)
    manager = TaskManager(store)
    headers = token(client)
    response = client.post("/api/tasks/scan", headers=headers)
    assert response.status_code == 202 and response.json()["status"] == "queued"
    try:
        assert entered.wait(5)
        state = client.get("/api/tasks/status").json()["scan"]
        assert state["status"] == "running" and state["message"] == "Scanning workspace"
        assert client.post("/api/tasks/scan", headers=headers).status_code == 409
        with pytest.raises(TaskAlreadyRunningError):
            manager.run("scan", lambda _: None)
        sync = client.post("/api/tasks/sync", headers=headers, json={"dry_run": True, "skip_scan": True})
        assert sync.status_code == 202
        assert wait_for_task(manager, "sync")["result"]["dry_run"]
    finally:
        released.set()
        done = wait_for_task(manager, "scan")
    assert done["status"] == "succeeded" and done["result"]["products"] == 0

def test_open_snapshot_file(store, tmp_path, monkeypatch):
    folder = store.roots["project"] / "--project folder"
    blocked = ["run." + ext for ext in "exe bat cmd ps1 vbs msi com scr sh js mjs cjs py LNK".split()]
    for name in [*blocked, "note.txt", "PROGRESS.md"]:
        (folder / name).write_text("test")
    scan_workspace(store)
    (folder / "late.txt").write_text("test")
    calls = []
    def launch(args, *, shell):
        assert not shell
        calls.append(Path(args[-1]))
    with TestClient(create_app(store, launcher=launch)) as c:
        c.headers.update(token(c))
        def attempt(name, key="primary"):
            return c.post("/api/actions/open-file", json={"binding_id":key, "rel_path":name}).status_code
        assert attempt("note.txt") == attempt("PROGRESS.md") == 200
        assert attempt("note.txt", "missing") == 404
        for name in [*blocked, "../note.txt", "late.txt", str(folder / "note.txt")]:
            assert attempt(name) == 400
        # Simulate replacing an indexed file with a link after scanning, even
        # on Windows machines without permission to create symlinks.
        resolve = Path.resolve
        def redirected(path, *args, **kwargs):
            if path == folder / "note.txt":
                return tmp_path / "outside.txt"
            return resolve(path, *args, **kwargs)
        (tmp_path / "outside.txt").write_text("outside")
        monkeypatch.setattr(Path, "resolve", redirected)
        assert attempt("note.txt") == 400
        assert calls == [folder / "note.txt", folder / "PROGRESS.md"]

