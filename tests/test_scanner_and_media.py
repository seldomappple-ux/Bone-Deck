"""Exercise scanning and image writes against isolated temporary roots."""

import os
import subprocess
import zlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from struct import pack

import pytest
from PIL import Image

from atlas.constants import BindingRole
from atlas.media import collect_image_candidates, enforce_thumb_budget, save_manual_cover
from atlas.models import Snapshot
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore, ConflictError


@pytest.fixture
def workspace(tmp_path: Path) -> AtlasStore:
    roots = {alias: tmp_path / alias for alias in ("vscode", "project", "pio")}
    for root in roots.values():
        root.mkdir()
    return AtlasStore(tmp_path / "runtime", roots=roots)


def timestamp(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=UTC)


def write(path: Path, content: str | bytes = "working", day: str = "2024-01-01") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    when = timestamp(day).timestamp()
    os.utime(path, (when, when))
    return path


def directory_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def register(
    store: AtlasStore, product_id: str, *bindings: tuple[str, str, str], hidden: bool = False,
) -> None:
    store.apply_patch({"ops": [{
        "op": "upsert_product",
        "product": {
            "id": product_id, "name": product_id, "hidden": hidden,
            "bindings": [{"binding_id": key, "path": path, "role": role} for key, path, role in bindings],
        },
    }]})


def git(directory: Path, *args: str, day: str = "2024-01-01") -> None:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_DATE=f"{day}T12:00:00+00:00", GIT_COMMITTER_DATE=f"{day}T12:00:00+00:00",
    )
    subprocess.run(
        ["git", "-C", str(directory), "-c", "user.email=atlas@example.test",
         "-c", "user.name=Atlas Tests", *args],
        env=env, check=True, capture_output=True, timeout=5,
    )


def image_bytes(*, oriented=False) -> bytes:
    output = BytesIO()
    if oriented:
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = "Private description"
        Image.new("RGB", (1500, 500), "purple").save(output, "JPEG", exif=exif)
    else:
        Image.new("RGBA", (900, 500), (40, 80, 100, 100)).save(output, "PNG")
    return output.getvalue()


def test_safe_root_discovery_filters_noise_and_keeps_real_root_children(workspace: AtlasStore, tmp_path: Path):
    root = workspace.roots["vscode"]
    weird = root / "鏂板缓鏂囦欢澶筦"
    cli_like = root / "--help"
    write(weird / "src" / "keep.py", day="2024-02-01")
    write(root / "build" / "real-project.txt")
    for name in ("run.log", "edit.tmp", "task.lock", "model.blend1", ".DS_Store", "Thumbs.db"):
        write(weird / name, day="2030-01-01")
    write(weird / "empty.py", b"", "2030-01-01")
    for subtree in ("node_modules", "src/.venv", "src/build_host", "src/scratch", "skip"):
        write(weird / subtree / "private.txt", day="2030-01-01")
    write(root / "ignored" / "secret.txt")
    outside = write(tmp_path / "outside" / "render.png", image_bytes(), "2030-01-01")
    directory_link(root / "root-link", outside.parent)
    directory_link(weird / "nested-link", outside.parent)
    cli_like.mkdir()
    git(cli_like, "init", "--template=")
    unborn = root / "no-commits"
    unborn.mkdir()
    git(unborn, "init", "--template=")
    git(cli_like, "commit", "--allow-empty", "-m", "First", day="2022-03-01")
    git(cli_like, "commit", "--allow-empty", "-m", "Latest", day="2024-03-01")
    workspace.apply_patch({"ops": [
        {"op": "ignore_path", "path": "vscode:ignored"},
        {"op": "ignore_path", "path": f"vscode:{weird.name}/skip"},
    ]})
    before = {path.name for path in root.iterdir()}

    snapshot = scan_workspace(workspace)
    products = {item.name: item for item in snapshot.products}
    assert set(products) == {weird.name, "build", "--help", "no-commits"}
    product = products[weird.name]
    assert product.unassigned and product.id == f"vscode__{weird.name}"
    assert [item.rel_path for item in product.recent_files] == ["src/keep.py"]
    assert product.latest_activity.date == timestamp("2024-02-01")
    assert product.thumbs == []
    assert products["--help"].earliest_record.date == timestamp("2022-03-01T12:00:00")
    assert products["--help"].latest_activity.date == timestamp("2024-03-01T12:00:00")
    assert products["--help"].latest_activity.source == "git"
    assert products["no-commits"].latest_activity is None
    assert {path.name for path in root.iterdir()} == before
    assert set(outside.parent.iterdir()) == {outside}
    assert Snapshot.model_validate_json((workspace.cache_dir / "snapshot.json").read_bytes()) == snapshot


def test_motionlink_aggregates_roles_dates_markers_and_timeline(workspace: AtlasStore):
    vscode = workspace.roots["vscode"] / "MotionLink"
    project = workspace.roots["project"] / "MotionLink Art"
    pio = workspace.roots["pio"] / "MotionLink FW"
    write(vscode / ".agents" / "PROGRESS.md", "## Summary\nDesktop ready", "2024-04-01")
    write(vscode / "desktop.ts", day="2024-06-07")
    write(vscode / "old.py", day="2018-01-01")
    write(project / "README.md", "# MotionLink\nStarted 2019-02-03", "2024-04-02")
    write(project / "CAD" / "body.step", day="2024-06-09")
    write(project / "CAD" / "stand.stl", day="2024-06-04")
    write(project / "too" / "deep" / "to" / "probe" / "Cargo.toml", day="2024-01-02")
    write(pio / "esp32" / "stage" / "source" / "platformio.ini", "[env]", "2024-06-06")
    write(pio / "src" / "main.c", day="2024-06-08")
    write(workspace.roots["project"] / "Hidden" / "hidden.txt", day="2030-01-01")
    register(workspace, "hidden", ("hidden-path", "project:Hidden", "misc"), hidden=True)
    register(
        workspace, "motionlink", ("desktop", "vscode:MotionLink", "code"),
        ("cad", "project:MotionLink Art", "design"), ("fw", "pio:MotionLink FW", "firmware"),
    )

    snapshot = scan_workspace(workspace)
    items = {item.id: item for item in snapshot.products}
    assert set(items) == {"motionlink", "hidden"}
    product = items["motionlink"]
    assert product.earliest_record.date == timestamp("2019-02-03")
    assert product.earliest_record.path == "project:MotionLink Art/README.md"
    assert product.latest_activity.date == timestamp("2024-06-09")
    assert product.latest_progress.path == "vscode:MotionLink/.agents/PROGRESS.md"
    assert product.project_markers == ["platformio.ini"]
    assert "PlatformIO" in product.file_type_pills
    assert [(item.binding_id, item.role, item.rel_path) for item in product.recent_files] == [
        ("cad", "design", "CAD/body.step"), ("fw", "firmware", "src/main.c"),
        ("desktop", "code", "desktop.ts"), ("fw", "firmware", "esp32/stage/source/platformio.ini"),
        ("cad", "design", "CAD/stand.stl"),
    ]
    assert all(item.size > 0 for item in product.recent_files)
    assert list(snapshot.timeline) == ["2019-02", "2024-04", "2024-06"]
    assert snapshot.timeline["2024-06"].active_product_ids == ["motionlink"]
    assert snapshot.timeline["2024-06"].count == 1


def test_winstart_extracts_both_progress_docs_and_yaml_fields(workspace: AtlasStore):
    project = workspace.roots["vscode"] / "WinStart"
    write(project / ".agents" / "PROGRESS.md", "# Local\n## Summary\nDesktop agent", "2024-02-01")
    write(project / "PROGRESS.md", "# Public\n## Summary\nPublic release", "2024-05-08")
    write(
        project / ".agents" / "current.yaml",
        "summary: Packaging\nstage: Release\nblocker: Signing\nnext:\n  - Build\n  - Ship\n",
        "2024-05-09",
    )
    for day in range(1, 4):
        write(project / "Entries" / f"{day}.md", f"Entry {day}", f"2024-06-0{day}")
    product, = scan_workspace(workspace).products
    agent, current, root, first_entry, second_entry = product.memory_docs
    assert (agent.source_path, agent.updated_at, agent.summary) == (
        "vscode:WinStart/.agents/PROGRESS.md", timestamp("2024-02-01"), "Desktop agent",
    )
    assert (root.source_path, root.updated_at, root.summary) == (
        "vscode:WinStart/PROGRESS.md", timestamp("2024-05-08"), "Public release",
    )
    assert (current.summary, current.stage, current.blocker, current.next) == (
        "Packaging", "Release", "Signing", "Build\nShip",
    )
    assert first_entry.source_path.endswith("Entries/3.md")
    assert second_entry.source_path.endswith("Entries/2.md")
    assert product.latest_progress.path == agent.source_path


def test_boneflow_keeps_main_status_and_caps_candidates(workspace: AtlasStore, monkeypatch: pytest.MonkeyPatch):
    folder = workspace.roots["vscode"] / "Boneflow"
    previews = folder / "previews"
    write(folder / ".agents" / "PROGRESS.md", "**Summary:** Main release", "2024-02-01")
    write(folder / "CURRENT_STATUS.md", "Summary: Root subsystem", "2024-04-01")
    write(folder / "src" / "worker" / "CURRENT_STATUS.md", "Summary: Worker", "2024-06-01")
    write(folder / "src" / "worker" / "deeper" / "CURRENT_STATUS.md", "Too deep", "2024-07-01")
    for index in range(600):
        write(previews / f"image-{index:03}.png", b"dummy")
    write(previews / "zz-cover.png", image_bytes())
    write(folder / "build" / "cover.png", image_bytes())
    write(folder / "a" / "b" / "c" / "d" / "e" / "cover.png", image_bytes())

    real_open = Image.open
    opened: list[Path] = []

    def track_open(path, *args, **kwargs):
        opened.append(Path(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Image, "open", track_open)
    candidates = collect_image_candidates(folder)
    assert len(candidates) == 200 and not opened
    assert candidates[0].path == previews / "zz-cover.png"
    assert len(collect_image_candidates(folder, max_per_product=17)) == 17
    assert all(item.path.parent == previews for item in candidates)
    product, = scan_workspace(workspace).products
    assert len(opened) == 200
    assert len(product.thumbs) == 1
    assert product.latest_progress.date == timestamp("2024-02-01")
    assert product.memory_docs[0].summary == "Main release"
    assert {(doc.scope, doc.summary) for doc in product.memory_docs if doc.is_subsystem} == {
        ("Boneflow", "Root subsystem"), ("src/worker", "Worker"),
    }


@pytest.mark.parametrize("name", ["AFT", "aFt", "After", "aftt", "AFT自用", "现场-AFT -"])
def test_photo_edited_only_before_sampling_cap(workspace: AtlasStore, tmp_path: Path, name: str):
    folder = tmp_path / "photo" / "shoot"
    store = AtlasStore(workspace.data_dir, roots={**workspace.roots, "photo": folder.parent})
    for i in range(205):
        write(folder / f"cover-{i}.jpg", b"broken")
    write(folder / "ORI/hero.png", image_bytes(), "2026-01-01")
    write(folder / "day" / name / "web" / "frame.jpg", image_bytes(oriented=True))
    product, = scan_workspace(store).products
    assert product.thumbs == [product.cover]
    with Image.open(store.data_dir / product.cover) as cover:
        assert cover.height > cover.width


def test_photo_fallback_and_incremental_reselection(workspace: AtlasStore, tmp_path: Path):
    folder = tmp_path / "photo" / "shoot"
    store = AtlasStore(workspace.data_dir, roots={**workspace.roots, "photo": folder.parent})
    register(store, "shoot", ("shoot", "photo:shoot", "misc"))
    write(folder / "ORI/cover.png", image_bytes())
    write(folder / "After/bad.jpg", b"unreadable")
    write(folder / "AFT - 副本/bad.png", b"")
    first, = scan_workspace(store).products
    assert first.cover and first.thumbs == [first.cover]
    write(folder / "AFT - 副本/hero.png", image_bytes())
    alternate, = scan_workspace(store).products
    assert alternate.cover != first.cover
    write(folder / "After/edited.jpg", image_bytes(oriented=True))
    edited, = scan_workspace(store).products
    assert edited.cover and edited.cover not in (first.cover, alternate.cover)
    assert edited.thumbs == [edited.cover]
    with Image.open(store.data_dir / edited.cover) as cover:
        assert cover.height > cover.width


def test_other_projects_keep_original_sampling(workspace: AtlasStore):
    folder = workspace.roots["project"] / "design"
    write(folder / "cover.png", image_bytes())
    write(folder / "After/test.jpg", image_bytes(oriented=True))
    product, = scan_workspace(workspace).products
    assert len(product.thumbs) == 2
    with Image.open(workspace.data_dir / product.cover) as cover:
        assert cover.width > cover.height


def test_photo_embedded_preview_is_last_resort(workspace: AtlasStore, tmp_path: Path):
    folder = tmp_path / "photo" / "raw-only"
    store = AtlasStore(workspace.data_dir, roots={**workspace.roots, "photo": folder.parent})
    preview = BytesIO()
    Image.new("RGB", (160, 120)).save(preview, "TIFF")
    write(folder / "ORI/shot.NEF", preview.getvalue())
    first, = scan_workspace(store).products
    assert first.cover and first.thumbs == [first.cover]
    write(folder / "normal.png", image_bytes())
    second, = scan_workspace(store).products
    assert second.cover != first.cover and second.thumbs == [second.cover]


def test_thumb_budget_drops_gallery_and_downscales_while_preserving_primaries(workspace: AtlasStore):
    workspace.thumbs_dir.mkdir(parents=True)
    thumb_refs = {
        "first": ["thumbs/one.webp", "thumbs/one-gallery.webp"],
        "second": ["thumbs/two.webp", "thumbs/two-gallery.webp"],
    }
    for items in thumb_refs.values():
        for item in items:
            Image.effect_noise((800, 700), 80).save(workspace.data_dir / item, "WEBP", quality=78)
    byte_limit = 60_000
    surviving = enforce_thumb_budget(workspace.data_dir, thumb_refs, byte_limit, roots=workspace.roots)
    assert surviving == {"first": ["thumbs/one.webp"], "second": ["thumbs/two.webp"]}
    files = list(workspace.thumbs_dir.iterdir())
    assert {path.name for path in files} == {"one.webp", "two.webp"}
    assert sum(path.stat().st_size for path in files) <= byte_limit
    for path in files:
        with Image.open(path) as thumb:
            assert max(thumb.size) < 800


def test_docless_project_incremental_thumbs_manual_upload_and_note(workspace: AtlasStore, monkeypatch: pytest.MonkeyPatch):
    folder = workspace.roots["project"] / "鏈€寮烘瘺绾胯酱"
    model = "design/2024/parts/v3/deep"
    write(folder / model / "body.3mf", day="2024-03-02")
    write(folder / model / "assembly.blend", day="2024-04-06")
    src = write(folder / "images" / "hero.png", image_bytes(), "2024-03-04")
    for index in range(6):
        write(folder / "images" / f"shot-{index}.png", image_bytes())
    product, = scan_workspace(workspace).products
    assert product.memory_docs == [] and product.latest_progress is None
    assert product.file_type_pills == ["3MF", "BLEND"]
    assert product.recent_files[0].rel_path == f"{model}/assembly.blend"
    assert f"{model}/body.3mf" in {item.rel_path for item in product.recent_files}
    assert len(product.thumbs) == 5
    assert product.cover == product.thumbs[0]
    for index, thumb in enumerate(product.thumbs):
        with Image.open(workspace.data_dir / thumb) as image:
            assert image.format == "WEBP" and image.mode == "RGBA"
            assert max(image.size) == (800 if index == 0 else 600)

    with monkeypatch.context() as patch:
        def unexpected_open(*args, **kwargs):
            pytest.fail("Unchanged source was opened again")

        patch.setattr(Image, "open", unexpected_open)
        unchanged, = scan_workspace(workspace).products
        assert unchanged.thumbs == product.thumbs
    write(src, image_bytes(), "2024-04-01")
    changed, = scan_workspace(workspace).products
    assert changed.thumbs[0] != product.thumbs[0]
    assert not (workspace.data_dir / product.thumbs[0]).exists()

    upload = image_bytes(oriented=True)
    _, revision = workspace.load()
    result = save_manual_cover(
        workspace, "product", product.id, upload, filename="../../pretend.png", expected_revision=revision,
    )
    original = workspace.originals_dir / f"{product.id}.jpg"
    assert original.read_bytes() == upload
    manual = workspace.covers_dir / f"{product.id}.webp"
    with Image.open(manual) as image:
        assert image.size == (400, 1200)
        assert image.format == "WEBP" and image.mode == "RGB"
        assert "exif" not in image.info and not image.getexif()
    manual_before = manual.read_bytes()
    with pytest.raises(ConflictError):
        save_manual_cover(workspace, "product", product.id, image_bytes(), expected_revision=revision)
    assert manual.read_bytes() == manual_before
    with pytest.raises(ValueError, match="Invalid cover image"):
        save_manual_cover(workspace, "product", product.id, b"this is not a PNG", "spoof.png")
    with pytest.raises(ValueError, match="20 MiB"):
        save_manual_cover(workspace, "product", product.id, bytes(20 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match="Invalid cover image"):
        save_manual_cover(workspace, "product", product.id, upload[:150])
    assert workspace.load()[1] == result.revision
    write(workspace.notes_dir / f"{product.id}.md", "Hand-written CAD note")
    registered, = scan_workspace(workspace).products
    assert not registered.unassigned and registered.id == product.id
    assert registered.bindings[0].binding_id == product.bindings[0].binding_id
    assert registered.cover == f"covers/{product.id}.webp"
    assert registered.thumbs == changed.thumbs
    assert registered.note == "Hand-written CAD note"


def test_image_role_priority_across_bindings(workspace: AtlasStore):
    code = workspace.roots["vscode"] / "Code"
    visual = workspace.roots["project"] / "Design"
    write(code / "cover.png", image_bytes(), "2024-03-01")
    photo = write(visual / "v1.png", image_bytes(oriented=True), "2024-02-01")
    register(workspace, "art", ("code", "vscode:Code", "code"), ("design", "project:Design", "design"))
    assert collect_image_candidates(visual, BindingRole.DESIGN)[0].path == photo
    product, = scan_workspace(workspace).products
    with Image.open(workspace.data_dir / product.thumbs[0]) as cover:
        assert cover.height == 800 and cover.width < cover.height
        assert not cover.getexif()


@pytest.mark.parametrize(("width", "height"), [(12_001, 1), (9_000, 9_000)])
def test_manual_upload_rejects_over_limit_headers(workspace: AtlasStore, width: int, height: int):
    png = image_bytes()
    header = png[12:16] + pack(">II", width, height) + png[24:29]
    oversized = png[:12] + header + pack(">I", zlib.crc32(header)) + png[33:]
    with pytest.raises(ValueError, match="dimensions exceed"):
        save_manual_cover(workspace, "product", "project__example", oversized)
    assert not workspace.data_dir.exists()


def test_cluster_cover_path_upload_and_replacement(workspace: AtlasStore, tmp_path: Path):
    workspace.apply_patch({"ops": [
        {"op": "upsert_cluster", "cluster": {"id": "shared", "name": "Cluster"}},
        {"op": "upsert_product", "product": {"id": "shared", "name": "Product"}},
    ]})
    product_image = image_bytes()
    save_manual_cover(workspace, "product", "shared", product_image)
    source = write(tmp_path / "input.jpeg", image_bytes(oriented=True))
    cluster_result = save_manual_cover(workspace, "cluster", "shared", source)
    snapshot = scan_workspace(workspace)
    product_cover = workspace.data_dir / snapshot.products[0].cover
    cluster_cover = workspace.data_dir / snapshot.clusters[0].cover
    assert product_cover != cluster_cover
    with Image.open(product_cover) as image:
        assert image.mode == "RGBA"
    with Image.open(cluster_cover) as image:
        assert image.mode == "RGB"
    save_manual_cover(workspace, "cluster", "shared", product_image, expected_revision=cluster_result.revision)
    with Image.open(cluster_cover) as image:
        assert image.mode == "RGBA"


def test_runtime_guard_blocks_thumbnail_and_snapshot_redirection(workspace: AtlasStore, tmp_path: Path):
    original = write(workspace.roots["project"] / "Project" / "cover.png", image_bytes())
    workspace.data_dir.mkdir()
    destination = tmp_path / "outside"
    destination.mkdir()
    directory_link(workspace.thumbs_dir, destination)
    with pytest.raises(ValueError, match="escapes ATLAS_DATA_DIR"):
        scan_workspace(workspace)
    assert not any(destination.iterdir())
    assert original.read_bytes() == image_bytes()
