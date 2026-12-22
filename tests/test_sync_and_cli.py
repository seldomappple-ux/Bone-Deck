"""Exercise public bundle generation, SSH failure handling, and CLI entry points."""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from atlas.cli import app
from atlas.models import MemoryDoc
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore
from atlas.sync import PublishResult, SyncError, build_publish_bundle, deploy_via_ssh
from atlas.tasks import TaskAlreadyRunningError, TaskManager


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AtlasStore:
    roots = {alias: tmp_path / alias for alias in ("vscode", "project", "pio")}
    for alias, root in roots.items():
        root.mkdir()
        monkeypatch.setenv(f"ATLAS_ROOT_{alias.upper()}", str(root))
    monkeypatch.setenv("ATLAS_ROOTS", json.dumps({alias: str(root) for alias, root in roots.items()}))
    monkeypatch.setenv("ATLAS_DATA_DIR", str(tmp_path / "runtime"))
    return AtlasStore()


def cluster(key: str, **fields) -> dict:
    return {"op": "upsert_cluster", "cluster": {"id": key, "name": key, **fields}}


def product(key: str, **fields) -> dict:
    return {"op": "upsert_product", "product": {"id": key, "name": key, **fields}}


def webp(path: Path, color: str = "blue") -> None:
    Image.new("RGB", (40, 30), color).save(path, format="WEBP")


def tree(path: Path) -> dict[str, bytes]:
    return {file.relative_to(path).as_posix(): file.read_bytes() for file in path.rglob("*") if file.is_file()}


def test_publish_whitelist_hashes_and_exact_dry_run(store: AtlasStore):
    store.initialize()
    store.config_path.write_text(
        "roots: {other: 'D:/should-not-publish'}\n"
        "sync: {host: private.example, user: admin, remote_dir: /srv/private, ssh_key: 'D:/identity'}\n",
        encoding="utf-8",
    )
    store.apply_patch({"ops": [
        cluster("public", cover="covers/group.webp"), cluster("private-group", local_only=True),
        product("one", cluster_id="public", cover="covers/one.webp"),
        product("two", cluster_id="public", cover="covers/two.webp", hidden=True),
        product("withdrawn", cover="covers/withdrawn.webp"),
        product("private-item", local_only=True, cover="covers/private.webp"),
        product("in-private-group", cluster_id="private-group", cover="covers/private.webp"),
        product("original-ref", cover="covers/originals/original.webp"),
        {"op": "ignore_path", "path": "project:ignored"},
        {"op": "set_note", "product_id": "one", "note": "Public note\n" + r"D:\sensitive\file.md" + "\n" + "x" * 3000 + "END"},
        {"op": "add_relation", "relation": {"source_id": "one", "target_id": "two", "type": "evolved_from"}},
        {"op": "add_relation", "relation": {"source_id": "one", "target_id": "private-item", "type": "companion_of"}},
    ]})
    for name in ("group", "one", "two", "withdrawn", "private", "unreferenced"):
        webp(store.covers_dir / f"{name}.webp")
    webp(store.originals_dir / "original.webp")
    webp(store.thumbs_dir / "one-thumb.webp")
    webp(store.thumbs_dir / "private-thumb.webp")
    (store.thumbs_dir / "fake.webp").write_bytes(b"not an image")
    store.dist_web_dir.joinpath("index.html").write_text("<html>shell</html>", encoding="utf-8")
    snapshot = scan_workspace(store)
    # Add enrichment with local path text and both valid and invalid image references.
    one = next(item for item in snapshot.products if item.id == "one")
    one.thumbs = ["thumbs/one-thumb.webp", "thumbs/fake.webp", "covers/originals/original.webp"]
    one.memory_docs = [MemoryDoc(
        source_path="D:/sensitive/raw.md", summary="Public summary",
        excerpt="Excerpt\n" + r"read D:\secret\private.md" + "\n" + "x" * 3000 + "RAW_END",
    )]
    next(item for item in snapshot.products if item.id == "private-item").thumbs = ["thumbs/private-thumb.webp"]
    store.cache_dir.joinpath("snapshot.json").write_text(snapshot.model_dump_json(), encoding="utf-8")

    result = build_publish_bundle(store)
    assert isinstance(result, PublishResult)
    assert result.added_products == ["one", "original-ref", "two", "withdrawn"]
    baseline = tree(store.dist_web_dir)
    assert set(baseline) == {
        "index.html", "data/snapshot.json", "data/publish_manifest.json", "data/thumbs/one-thumb.webp",
        "data/covers/group.webp", "data/covers/one.webp", "data/covers/two.webp", "data/covers/withdrawn.webp",
    }
    raw = baseline["data/snapshot.json"].decode()
    for forbidden in (
        "ignored_paths", "project:ignored", "D:/", "D:\\", "ssh_key", "private.example", "private-group",
        "private-item", "covers/originals", "RAW_END", "xxxxEND",
    ):
        assert forbidden not in raw
    public = json.loads(raw)
    assert {item["id"] for item in public["clusters"]} == {"public"}
    assert [(rel["source_id"], rel["target_id"]) for rel in public["relations"]] == [("one", "two")]
    assert next(item for item in public["products"] if item["id"] == "two")["hidden"]
    manifest = json.loads(baseline["data/publish_manifest.json"])
    assert manifest["files"] == {
        name.removeprefix("data/"): hashlib.sha256(data).hexdigest()
        for name, data in baseline.items() if name.startswith("data/") and not name.endswith("publish_manifest.json")
    }
    unchanged = build_publish_bundle(store, dry_run=True)
    assert unchanged.updated_files == unchanged.updated_products == []

    store.apply_patch({"ops": [
        {"op": "update_product", "product_id": "withdrawn", "changes": {"local_only": True}},
        {"op": "update_product", "product_id": "one", "changes": {"name": "Updated"}},
        product("new", cover="covers/new.webp"),
    ]})
    webp(store.covers_dir / "new.webp")
    webp(store.covers_dir / "two.webp", "green")
    dry_run = build_publish_bundle(store, dry_run=True)
    assert tree(store.dist_web_dir) == baseline
    assert dry_run.added_products == ["new"] and dry_run.removed_products == ["withdrawn"]
    assert dry_run.updated_products == ["one", "two"]
    assert dry_run.added_files == ["covers/new.webp"]
    assert dry_run.updated_files == ["covers/two.webp", "publish_manifest.json", "snapshot.json"]
    assert dry_run.removed_files == ["covers/withdrawn.webp"]
    built = build_publish_bundle(store)
    assert built.removed_files == dry_run.removed_files
    assert not (store.dist_web_dir / "data/covers/withdrawn.webp").exists()
    assert tree(store.dist_web_dir)["index.html"] == baseline["index.html"]


def test_current_privacy_flags_override_a_stale_snapshot(store: AtlasStore):
    store.apply_patch({"ops": [cluster("group"), product("group-member", cluster_id="group"), product("single")]})
    stale = scan_workspace(store)
    store.apply_patch({"ops": [
        cluster("group", local_only=True),
        {"op": "update_product", "product_id": "single", "changes": {"local_only": True}},
    ]})
    built = build_publish_bundle(store, snapshot=stale)
    assert isinstance(built, PublishResult) and built.product_count == 0
    assert json.loads((store.dist_web_dir / "data/snapshot.json").read_bytes())["clusters"] == []


class FakeProcess:
    def __init__(self, returncode=0, *, stdout=None, receive=None):
        self.returncode = returncode
        self.stdout = stdout
        self.receive = receive
        self.terminated = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    def communicate(self, input: bytes):
        assert self.receive is not None
        self.receive(input)


class FakeSSH:
    """Simulate remote staging, verification and moves without a network."""

    def __init__(self, local: Path, remote: Path, failure: str | None):
        self.local = local
        self.live = remote / "public site"
        self.stage = remote / "public site.tmp"
        self.backup = remote / "public site.bak"
        self.live.mkdir(parents=True)
        (self.live / "old.html").write_bytes(b"live content")
        self.failure = failure
        self.calls: list[list[str]] = []
        self.pipe = BytesIO(b"streamed tar")
        self.tar = FakeProcess(stdout=self.pipe)

    def __call__(self, args, **kwargs):
        assert kwargs["shell"] is False
        self.calls.append(args)
        if args[0] == "tar":
            assert args == ["tar", "-cf", "-", "-C", str(self.local), "."]
            assert kwargs["stdout"] == subprocess.PIPE
            return self.tar

        assert args[0] == "ssh"
        assert args[args.index("-p") + 1] == "2202"
        assert "StrictHostKeyChecking=accept-new" in args
        assert args[-2] == "atlas@example.test"
        command = args[-1]
        if "tar -xf" in command:
            assert shlex.split(command)[3] == "/srv/public site.tmp"
            assert kwargs["stdin"] is self.pipe and self.pipe.read()
            assert tree(self.live) == {"old.html": b"live content"}
            if self.failure and self.failure != "verification":
                self.stage.mkdir()
                (self.stage / "partial").write_bytes(b"incomplete")
                if self.failure == "broken-pipe":
                    raise BrokenPipeError("connection dropped")
                if self.failure == "tar":
                    self.tar.returncode = 2
                    return FakeProcess()
                self.tar.returncode = None
                return FakeProcess(255)
            shutil.copytree(self.local, self.stage)
            return FakeProcess()
        if "sha256sum" in command:
            assert command.index("sha256sum") < command.index("mv --")
            assert "mv -- '/srv/public site.tmp' '/srv/public site'" in command
            if self.failure == "verification":
                return FakeProcess(1, receive=lambda checksums: None)
            return FakeProcess(receive=self.activate)
        assert command == "rm -rf -- '/srv/public site.tmp'"
        shutil.rmtree(self.stage)
        return FakeProcess()

    def activate(self, checksums: bytes) -> None:
        staged = tree(self.stage)
        assert set(staged) == {line.split("  ", 1)[1] for line in checksums.decode().splitlines()}
        for line in checksums.decode().splitlines():
            digest, name = line.split("  ", 1)
            assert hashlib.sha256(staged[name]).hexdigest() == digest
        self.live.rename(self.backup)
        self.stage.rename(self.live)
        shutil.rmtree(self.backup)


@pytest.mark.parametrize("failure", [None, "network", "broken-pipe", "tar", "verification"])
def test_ssh_stream_verify_and_activate(store: AtlasStore, tmp_path: Path, failure: str | None):
    store.apply_patch({"ops": [product("demo")]})
    (store.dist_web_dir / "index.html").write_bytes(b"new shell")
    build_publish_bundle(store)
    ssh = FakeSSH(store.dist_web_dir, tmp_path / "remote", failure)
    config = {
        "host": "example.test", "user": "atlas", "port": 2202, "remote_dir": "/srv/public site",
        "ssh_key": tmp_path / "id_atlas", "strict_host_key_checking": "accept-new",
    }
    if failure:
        with pytest.raises(SyncError):
            deploy_via_ssh(store, config, runner=ssh)
        assert tree(ssh.live) == {"old.html": b"live content"}
        if failure != "verification":
            assert all("mv --" not in call[-1] for call in ssh.calls)
        if failure == "network":
            assert ssh.tar.terminated
    else:
        assert deploy_via_ssh(store, config, runner=ssh)
        assert tree(ssh.live) == tree(store.dist_web_dir)
        assert b"./data/snapshot.json" in (ssh.live / "index.html").read_bytes()
    expected_calls = ["tar", "ssh", "ssh"]
    if failure == "verification":
        expected_calls.append("ssh")
    assert [call[0] for call in ssh.calls] == expected_calls
    assert not ssh.stage.exists() and not ssh.backup.exists()


@pytest.mark.parametrize("fields", [
    {"host": "-ProxyCommand=bad"}, {"user": "a@b"}, {"remote_dir": "/srv/../live"},
    {"remote_dir": "/"}, {"remote_dir": "relative"}, {"port": 0}, {"strict_host_key_checking": "invalid"},
])
def test_rejects_invalid_ssh_settings(store: AtlasStore, fields: dict):
    def unexpected(*args, **kwargs):
        pytest.fail("Invalid SSH settings launched a subprocess")

    config = {"host": "example.test", "user": "atlas", "remote_dir": "/srv/site", **fields}
    with pytest.raises(SyncError):
        deploy_via_ssh(store, config, runner=unexpected)


def test_cli_catalog_patch_scan_cover_and_publish(store: AtlasStore, tmp_path: Path):
    runner = CliRunner()

    def invoke(*args: str, **kwargs):
        result = runner.invoke(app, list(args), **kwargs)
        assert result.exit_code == 0, (result.output, result.exception)
        return result

    store.apply_patch({"ops": [cluster("tools"), product("registered", cluster_id="tools")]})
    (tmp_path / "project" / "new workspace").mkdir()
    listing = json.loads(invoke("list", "--json").stdout)
    assert listing["clusters"][0]["id"] == "tools"
    assert listing["products"][0]["id"] == "registered"
    assert json.loads(invoke("validate", "--json").stdout)["valid"]
    scan = json.loads(invoke("scan", "--full", "--json").stdout)
    assert scan["status"] == "succeeded" and scan["result"]["unassigned"] == 1
    temporary = json.loads(invoke("list", "--unassigned", "--json").stdout)["products"]
    assert [item["id"] for item in temporary] == ["project__new workspace"]
    assert "project__new workspace" in invoke("list", "--unassigned").stdout

    patch = {"ops": [{"op": "update_product", "product_id": "registered", "changes": {"name": "Changed"}}]}
    patch_path = tmp_path / "patch.json"
    patch_path.write_text(json.dumps(patch), encoding="utf-8")
    start = store.load()[1]
    preview = json.loads(invoke("apply", "-", "--dry-run", "--revision", start, "--json", input=json.dumps(patch)).stdout)
    assert preview["dry_run"] and store.load()[1] == start
    invoke("apply", str(patch_path), "--revision", start)
    conflict = runner.invoke(app, ["apply", str(patch_path), "--revision", start, "--json"])
    assert conflict.exit_code != 0 and "Expected revision" in json.loads(conflict.stdout)["error"]

    image = tmp_path / "upload.png"
    Image.new("RGB", (30, 30), "blue").save(image)
    invoke("cover", "project__new workspace", str(image), "--binding", "project:new workspace", "--revision", store.load()[1])
    invoke("cover", "tools", str(image), "--type", "cluster")
    with Image.open(store.covers_dir / "project__new workspace.webp") as converted:
        assert converted.format == "WEBP"
    assert (store.covers_dir / "cluster~tools.webp").is_file()
    before = tree(store.dist_web_dir)
    preview = json.loads(invoke("sync", "--dry-run", "--json").stdout)
    assert preview["dry_run"] and preview["added_products"] == ["project__new workspace", "registered"]
    assert tree(store.dist_web_dir) == before
    invoke("sync", "--skip-scan", "--local-only-build")
    assert json.loads(invoke("sync", "--dry-run", "--skip-scan", "--json").stdout)["updated_files"] == []

    store.config_path.write_text("products: []\nproducts: []\n", encoding="utf-8")
    validation = runner.invoke(app, ["validate", "--json"])
    assert validation.exit_code != 0 and not json.loads(validation.stdout)["valid"]


def test_cli_serve_rejects_external_host_and_initializes(store: AtlasStore, monkeypatch: pytest.MonkeyPatch):
    calls = []
    monkeypatch.setattr("atlas.cli.uvicorn.run", lambda app, **options: calls.append(options))
    runner = CliRunner()
    result = runner.invoke(app, ["serve", "--host", "0.0.0.0", "--no-browser"])
    assert result.exit_code != 0 and not store.data_dir.exists()
    result = runner.invoke(app, ["serve", "--host", "localhost", "--port", "9876", "--no-browser"])
    assert result.exit_code == 0
    assert calls == [{"host": "localhost", "port": 9876}]
    assert store.guide_path.is_file()


def test_task_lease_is_shared_across_processes_and_recovers_after_exit(store: AtlasStore):
    code = (
        "from atlas.store import AtlasStore\n"
        "from atlas.tasks import TaskManager\n"
        "import os, sys\n"
        "def work(progress):\n"
        "    progress('Scanning in child', 0.25)\n"
        "    sys.stdin.read(1)\n"
        "    os._exit(0)\n"
        "TaskManager(AtlasStore()).run('scan', work)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    manager = TaskManager(store)
    with subprocess.Popen([sys.executable, "-c", code], shell=False, env=env, stdin=subprocess.PIPE) as child:
        try:
            for _ in range(200):
                scan = manager.status()["scan"]
                if scan.message == "Scanning in child":
                    break
                assert child.poll() is None
                time.sleep(0.02)
            else:
                pytest.fail("Child did not acquire scan lease")
            assert scan.pid != os.getpid() and scan.progress == 0.25
            with pytest.raises(TaskAlreadyRunningError):
                manager.run("scan", lambda _: None)
        finally:
            child.stdin.close()
            child.wait(timeout=5)
    stale = manager.status()["scan"]
    assert stale.status == "failed" and "exited" in stale.error
    outcome = manager.run("scan", lambda _: {"scanned": 1})
    assert outcome.status == "succeeded" and outcome.result == {"scanned": 1}
    assert outcome.task_id != stale.task_id
