"""Build a whitelisted public catalog and deploy it through OpenSSH."""

import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Any, Protocol

from PIL import Image
from pydantic import Field, JsonValue

from .catalog import (
    aggregate_clusters,
    binding_matches_restricted,
    canonical_binding_key,
    current_snapshot,
    restricted_clusters,
    run_scan,
)
from .models import AtlasConfig, AtlasModel, Snapshot, SyncConfig, TaskState
from .paths import atomic_write, read_scan_stat, runtime_path, validate_filename
from .scanner import _timeline, scan_policy
from .store import AtlasStore, _file_lock, _root_aliases
from .tasks import Progress, TaskManager


_MANIFEST = "publish_manifest.json"
_DRIVE_PATH = re.compile(r"(?i)(?<![a-z0-9])[a-z]:[\\/]|\\\\|(?<!:)//[^/]+/")
_ORIGINALS = re.compile(r"(?i)covers[/\\]+originals(?:[/\\]|\b)")
_HASH = re.compile(r"[a-f0-9]{64}")
_SSH_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_SSH_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


class SyncError(RuntimeError):
    """The public bundle could not be built or deployed."""


class SyncPlan(AtlasModel):
    """Content changes relative to the previous publish manifest."""

    dry_run: bool = True
    added_products: list[str]
    updated_products: list[str]
    removed_products: list[str]
    added_files: list[str]
    updated_files: list[str]
    removed_files: list[str]


class PublishResult(SyncPlan):
    """The changes and totals for a completed local build."""

    dry_run: bool = False
    product_count: int
    file_count: int
    deployed: bool = False


class _Manifest(AtlasModel):
    products: dict[str, str] = Field(default_factory=dict)
    # Paths are relative to dist-web/data. The manifest cannot hash itself.
    files: dict[str, str] = Field(default_factory=dict)


class SSHRunner(Protocol):
    """Popen-compatible process launcher for tar and ssh."""

    def __call__(self, args: list[str], /, **kwargs: Any) -> subprocess.Popen[bytes]: ...


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _digest(content: bytes) -> str:
    return sha256(content).hexdigest()


def webp_reference(reference: str) -> tuple[str, str]:
    """Return the directory and filename of a flat thumbnail or cover reference."""
    directory, _, filename = reference.partition("/")
    if directory not in ("thumbs", "covers") or not validate_filename(filename).lower().endswith(".webp"):
        raise ValueError("Expected a thumbnail or cover WebP reference")
    return directory, filename


def _public_text(value: JsonValue, private_roots: tuple[str, ...]) -> JsonValue:
    if isinstance(value, str):
        return "\n".join(
            "[redacted]" if (
                _DRIVE_PATH.search(line) or _ORIGINALS.search(line)
                or re.search(r"""(?:^|[\s=（(：:"'\x60])[/\\][^/\s]""", line)
                or any(root in line.casefold() for root in private_roots)
            ) else line
            for line in value.split("\n")
        )
    if isinstance(value, list):
        return [_public_text(item, private_roots) for item in value]
    if isinstance(value, dict):
        return {key: _public_text(item, private_roots) for key, item in value.items()}
    return value


def _public_files(
    store: AtlasStore, snapshot: Snapshot, config: AtlasConfig, roots: dict[str, Path],
) -> tuple[dict[str, bytes], dict[str, str]]:
    all_clusters = [*config.clusters, *snapshot.clusters]
    private_clusters = restricted_clusters(all_clusters, "publish_allowed")
    private_products = {
        product.id for product in [*config.products, *snapshot.products]
        if not product.publish_allowed or product.cluster_id in private_clusters
    }
    ignored = {path.casefold() for path in config.ignored_paths}
    ignored_canon = {
        key for path in config.ignored_paths
        if (key := canonical_binding_key(path, roots)) is not None
    }
    clusters = [cluster.model_copy() for cluster in config.clusters if cluster.id not in private_clusters]
    cluster_ids = {cluster.id for cluster in clusters}
    registered = {p.id for p in config.products}
    private_bindings = {b.path.casefold() for p in config.products if p.id in private_products
                        for b in p.bindings}
    private_bindings_canon = {
        key for p in config.products if p.id in private_products for b in p.bindings
        if (key := canonical_binding_key(b.path, roots)) is not None
    }
    for p in snapshot.products:
        if p.id in private_products:
            for b in p.bindings:
                private_bindings.add(b.path.casefold())
                key = canonical_binding_key(b.path, roots, p.binding_resolved_paths.get(b.binding_id))
                if key is not None:
                    private_bindings_canon.add(key)
    private_media = {entity.cover for entity in [*config.products, *config.clusters]
                     if not entity.publish_allowed and entity.cover}
    private_media.update(c.cover for c in all_clusters if c.id in private_clusters and c.cover)
    private_media.update(p.cover for p in config.products if p.id in private_products and p.cover)
    private_media.update(ref for p in snapshot.products if p.id in private_products for ref in [p.cover, *p.thumbs] if ref)
    private_media = {ref.casefold() for ref in private_media}
    policy_matches = snapshot.scan_policy == scan_policy(config, roots)
    products = [
        product.model_copy(deep=True) for product in snapshot.products
        if product.id in registered and not product.unassigned and product.id not in private_products
        and (product.cluster_id is None or product.cluster_id in cluster_ids)
        and not any(
            binding_matches_restricted(
                b.path, private_bindings, private_bindings_canon,
                roots=roots, resolved=product.binding_resolved_paths.get(b.binding_id),
            )
            for b in product.bindings
        )
    ]
    product_ids = {product.id for product in products}
    for product in products:
        if product.display_parent_id not in product_ids:
            product.display_parent_id = None
        if product.member_ids:
            product.member_ids = [mid for mid in product.member_ids if mid in product_ids]
    for entity_id in cluster_ids | product_ids:
        validate_filename(entity_id)
    files: dict[str, bytes] = {}

    def include(reference: str | None, *, thumbnail: bool = False) -> str | None:
        if reference is None or reference.casefold() in private_media:
            return None
        try:
            directory, filename = webp_reference(reference)
            if thumbnail and directory != "thumbs":
                return None
            if reference not in files:
                path = runtime_path(store.data_dir / directory / filename, store.data_dir, roots)
                info = read_scan_stat(path)
                if info is None or not S_ISREG(info.st_mode):
                    return None
                raw = path.read_bytes()
                with Image.open(BytesIO(raw), formats=["WEBP"]) as image:
                    image.verify()
                files[reference] = raw
            return reference
        except (ValueError, OSError, Image.DecompressionBombError):
            return None

    aggregate_clusters(clusters, products)
    for cluster in clusters:
        cluster.cover = include(cluster.cover)
    for product in products:
        public_bindings = [
            binding for binding in product.bindings
            if not binding_matches_restricted(
                binding.path, ignored, ignored_canon,
                roots=roots, resolved=product.binding_resolved_paths.get(binding.binding_id),
            )
        ]
        product.bindings = public_bindings
        if not policy_matches:
            product.earliest_record = product.latest_activity = product.latest_progress = None
            product.memory_docs = []
            product.recent_files = []
            product.thumbs = []
            if product.cover and product.cover.startswith("thumbs/"):
                product.cover = None
        product.cover = include(product.cover)
        product.thumbs = [ref for item in product.thumbs if (ref := include(item, thumbnail=True))]
        product.note = None
        for doc in product.memory_docs:
            for field in ("summary", "stage"):
                value = getattr(doc, field)
                if value is not None:
                    setattr(doc, field, value[:1024])

    def _public_layout(row) -> bool:
        if row.space_id is not None:
            if row.product_id not in product_ids:
                return False
            if row.space_id.startswith("inside:") and row.space_id.removeprefix("inside:") not in product_ids:
                return False
            return True
        return (row.entity_id in (cluster_ids if row.entity_type == "cluster" else product_ids)
                and row.section.split("/cluster:")[-1] not in private_clusters)

    public = Snapshot(
        schema_version=config.schema_version,
        layouts=[row for row in snapshot.layouts if _public_layout(row)],
        clusters=clusters, products=products, timeline=_timeline(products),
        relations=[
            relation for relation in snapshot.relations
            if relation.source_id in product_ids and relation.target_id in product_ids
        ],
    )
    private_paths = tuple(
        path.as_posix().casefold().rstrip("/") for path in (*roots.values(), store.data_dir)
        if path.is_absolute() and len(path.as_posix().rstrip("/")) > 2
    ) + tuple(ignored)
    # Project only explicitly public fields. New local fields are private by default.
    product_fields: dict[str, Any] = {
        "progress": True, "next_step": True, "project": True, "subject": True,
        "domains": True, "display_parent_id": True,
        "id": True, "name": True, "cluster_id": True, "status": True, "hidden": True,
        "cover": True, "version": True, "bindings": True, "earliest_record": True,
        "latest_activity": True, "latest_progress": True, "recent_files": True,
        "file_type_pills": True, "project_markers": True, "thumbs": True,
        "memory_docs": {"__all__": {"summary", "stage", "updated_at", "is_subsystem", "scope"}},
    }
    layout_fields = {"view_id", "entity_type", "entity_id", "section", "pinned", "order", "x", "y", "width", "height"}
    if config.schema_version >= 2:
        product_fields.update({"role": True, "member_ids": True})
        layout_fields.update({"space_id", "product_id"})
    document = public.model_dump(mode="json", include={
        "timeline": True, "relations": {"__all__": {"source_id", "target_id", "type"}},
        "layouts": {"__all__": layout_fields},
        "clusters": {"__all__": {"parent_id", "progress", "next_step", "project", "subject", "domains",
                                  "id", "name", "order", "cover", "status", "version"}},
        "products": {"__all__": product_fields},
    })
    document = {
        key: _public_text(value, private_paths) for key, value in document.items()
    }
    files["snapshot.json"] = _json_bytes(document)
    fingerprints = {
        product.id: _digest(_json_bytes({
            "product": value, "media": {
                ref: _digest(files[ref]) for ref in set(product.thumbs + ([product.cover] if product.cover else []))
            },
        }))
        for product, value in zip(products, document["products"], strict=True)
    }
    return files, fingerprints


def _diff(previous: Mapping[str, str], upcoming: Mapping[str, str]) -> tuple[list[str], list[str], list[str]]:
    return (
        sorted(upcoming.keys() - previous.keys()),
        sorted(key for key in previous.keys() & upcoming.keys() if previous[key] != upcoming[key]),
        sorted(previous.keys() - upcoming.keys()),
    )


@contextmanager
def _publish_lock(store: AtlasStore, roots: dict[str, Path]) -> Iterator[None]:
    lock = runtime_path(store.cache_dir / "publish.lock", store.data_dir, roots)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(lock, store.lock_timeout):
        yield


def _replace_data(store: AtlasStore, target: Path, roots: dict[str, Path], files: dict[str, bytes]) -> None:
    cache = runtime_path(store.cache_dir, store.data_dir, roots)
    stage = Path(tempfile.mkdtemp(prefix="publish-", dir=cache))
    backup = stage / "previous"
    data = stage / "data"
    try:
        for directory in ("thumbs", "covers"):
            runtime_path(data / directory, store.data_dir, roots).mkdir(parents=True)
        for name, content in files.items():
            atomic_write(data / name, content, store.data_dir, roots)
        target = runtime_path(target, store.data_dir, roots)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.rename(backup)
        try:
            data.rename(target)
        except OSError:
            if backup.exists():
                backup.rename(target)
            raise
    finally:
        if not backup.exists() or target.exists():
            shutil.rmtree(stage)


def build_publish_bundle(
    store: AtlasStore, snapshot: Snapshot | None = None, dry_run: bool = False,
) -> SyncPlan | PublishResult:
    """Project the public snapshot and refresh the mobile page and generated data."""
    try:
        catalog = store.load()
        roots = _root_aliases(catalog[0], store.roots)
        with _publish_lock(store, roots):
            target = runtime_path(store.dist_web_dir / "data", store.data_dir, roots)
            manifest_path = runtime_path(target / _MANIFEST, store.data_dir, roots)
            previous_files: dict[str, str] = {}
            previous_products: dict[str, str] = {}
            if manifest_path.is_file():
                raw = manifest_path.read_bytes()
                previous = _Manifest.model_validate_json(raw)
                previous_files = {**previous.files, _MANIFEST: _digest(raw)}
                previous_products = previous.products
            scan_lock = runtime_path(store.cache_dir / "scan.lock", store.data_dir, roots)
            with _file_lock(scan_lock, store.lock_timeout):
                catalog = store.load()
                roots = _root_aliases(catalog[0], store.roots)
                target = runtime_path(target, store.data_dir, roots)
                if snapshot is None or snapshot.revision != catalog[1]:
                    snapshot = current_snapshot(store, catalog)
                files, products = _public_files(store, snapshot, catalog[0], roots)
            manifest = _Manifest(files={name: _digest(raw) for name, raw in files.items()}, products=products)
            files[_MANIFEST] = _json_bytes(manifest.model_dump())
            added_files, updated_files, removed_files = _diff(
                previous_files, {**manifest.files, _MANIFEST: _digest(files[_MANIFEST])},
            )
            added_products, updated_products, removed_products = _diff(previous_products, products)
            plan = SyncPlan(
                added_files=added_files, updated_files=updated_files, removed_files=removed_files,
                added_products=added_products, updated_products=updated_products, removed_products=removed_products,
            )
            if dry_run:
                return plan
            target.parent.mkdir(parents=True, exist_ok=True)
            page = Path(__file__).with_name("mobile.html").read_bytes()
            atomic_write(target.parent / "index.html", page, store.data_dir, roots)
            _replace_data(store, target, roots, files)
            return PublishResult(**plan.model_dump(exclude={"dry_run"}), product_count=len(products), file_count=len(files))
    except (OSError, ValueError) as exc:
        raise SyncError(f"Could not build the public bundle: {exc}") from exc


def _ssh_destination(config: SyncConfig) -> tuple[list[str], str]:
    host, user, remote = config.host, config.user, config.remote_dir
    if not host or not user or not _SSH_USER.fullmatch(user):
        raise ValueError("A valid SSH host and user are required")
    try:
        host = ipaddress.ip_address(host.removeprefix("[").removesuffix("]")).compressed
    except ValueError:
        host = host.encode("idna").decode("ascii")
        if len(host) > 253 or not all(_SSH_LABEL.fullmatch(label) for label in host.removesuffix(".").split(".")):
            raise ValueError("Invalid SSH host") from None
    if not remote or not remote.startswith("/") or any(ord(char) < 32 or char in "\\\x7f" for char in remote):
        raise ValueError("remote_dir must be an absolute POSIX directory")
    remote = remote.rstrip("/")
    if any(part in ("", ".", "..") for part in remote[1:].split("/")):
        raise ValueError("remote_dir must name a directory below / without traversal")

    args = [
        "ssh", "-T", "-p", str(config.port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
        "-o", f"StrictHostKeyChecking={config.strict_host_key_checking}",
    ]
    if config.ssh_key is not None:
        args.extend(["-i", str(config.ssh_key.expanduser().resolve())])
    args.extend(["--", f"{user}@{host}"])
    return args, remote


def _deployment_checksums(dist: Path, store: AtlasStore, roots: dict[str, Path]) -> bytes:
    manifest_path = runtime_path(dist / "data" / _MANIFEST, store.data_dir, roots)
    raw = manifest_path.read_bytes()
    manifest = _Manifest.model_validate_json(raw)
    if "snapshot.json" not in manifest.files:
        raise SyncError("The publish manifest is missing snapshot.json")
    for name, digest in manifest.files.items():
        if name != "snapshot.json":
            webp_reference(name)
        if not _HASH.fullmatch(digest):
            raise SyncError(f"Invalid publish checksum for {name}")
    expected = {f"data/{name}": digest for name, digest in manifest.files.items()}
    expected[f"data/{_MANIFEST}"] = _digest(raw)

    files: dict[str, str] = {}
    pending = [dist]
    while pending:
        for path in pending.pop().iterdir():
            validate_filename(path.name)
            name = path.relative_to(dist).as_posix()
            info = read_scan_stat(path)
            if info is None or not (S_ISDIR(info.st_mode) or S_ISREG(info.st_mode)):
                raise SyncError(f"Unsupported publish entry {name}")
            if S_ISDIR(info.st_mode):
                if _ORIGINALS.search(name):
                    raise SyncError(f"Private originals found in the deployment tree: {name}")
                pending.append(path)
                continue
            with path.open("rb") as handle:
                digest = sha256()
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
            files[name] = digest.hexdigest()
    if {name: digest for name, digest in files.items() if name.startswith("data/")} != expected:
        raise SyncError("Local publish files do not match the manifest")
    return "".join(f"{digest}  {name}\n" for name, digest in sorted(files.items())).encode("utf-8")


def _transfer(
    runner: SSHRunner, ssh: list[str], dist: Path, remote_tmp: str,
) -> None:
    command = f"rm -rf -- {remote_tmp} && mkdir -- {remote_tmp} && tar -xf - -C {remote_tmp}"
    with runner(["tar", "-cf", "-", "-C", str(dist), "."], shell=False, stdout=subprocess.PIPE) as tar:
        assert tar.stdout is not None
        try:
            with runner(
                [*ssh, command], shell=False, stdin=tar.stdout, stdout=subprocess.DEVNULL,
            ) as upload:
                tar.stdout.close()
                if upload.wait() != 0:
                    raise SyncError("SSH transfer failed")
            if tar.wait() != 0:
                raise SyncError("Local tar failed")
        except BaseException:
            tar.stdout.close()
            if tar.poll() is None:
                with suppress(ProcessLookupError):
                    tar.terminate()
            raise


def _activate(
    runner: SSHRunner, ssh: list[str], remote: str, remote_tmp: str, backup: str, checksums: bytes,
) -> None:
    # Verify the staged bytes before touching the live tree. Restore a moved
    # live tree if activation fails or the remote shell receives a signal.
    count = checksums.count(b"\n")
    command = (
        f'(cd {remote_tmp} && sha256sum --check --status && '
        f'test "$(find . -type f | wc -l)" -eq {count}) || exit 1\n'
        f'test ! -L {remote} && test ! -L {backup} || exit 1\n'
        f'if [ -e {remote} ]; then test -d {remote} || exit 1; '
        f'elif [ -d {backup} ]; then mv -- {backup} {remote} || exit 1; fi\n'
        f'rm -rf -- {backup} || exit 1\n'
        'rollback() {\n'
        f'  if [ -d {backup} ] && [ ! -e {remote} ]; then mv -- {backup} {remote}; fi\n'
        '}\n'
        "trap rollback EXIT\n"
        "trap 'exit 1' HUP INT TERM\n"
        f'if [ -d {remote} ]; then mv -- {remote} {backup} || exit 1; fi\n'
        f'mv -- {remote_tmp} {remote} || exit 1\n'
        'trap - EXIT HUP INT TERM\n'
        f'rm -rf -- {backup}'
    )
    with runner(
        [*ssh, command], shell=False, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
    ) as activate:
        activate.communicate(input=checksums)
        if activate.returncode != 0:
            raise SyncError("Remote verification or activation failed")


def deploy_via_ssh(
    store: AtlasStore, sync_config: SyncConfig | Mapping[str, object],
    dry_run: bool = False, runner: SSHRunner | None = None,
) -> bool:
    """Stream the bundle to staging and activate it only after integrity checks."""
    try:
        ssh, destination = _ssh_destination(SyncConfig.model_validate(sync_config))
        if dry_run:
            return False
        catalog, _ = store.load()
        roots = _root_aliases(catalog, store.roots)
        dist = runtime_path(store.dist_web_dir, store.data_dir, roots)
        def _default_launch(args: list[str], /, **kwargs: Any) -> subprocess.Popen[bytes]:
            if os.name == "nt":
                kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return subprocess.Popen(args, **kwargs)

        launch = runner if runner is not None else _default_launch
        remote, remote_tmp, backup = map(shlex.quote, (destination, destination + ".tmp", destination + ".bak"))
        with _publish_lock(store, roots):
            checksums = _deployment_checksums(dist, store, roots)
            try:
                _transfer(launch, ssh, dist, remote_tmp)
                _activate(launch, ssh, remote, remote_tmp, backup, checksums)
            except (SyncError, OSError, subprocess.SubprocessError):
                with suppress(OSError, subprocess.SubprocessError):
                    with launch(
                        [*ssh, f"rm -rf -- {remote_tmp}"], shell=False,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    ) as cleanup:
                        cleanup.wait()
                raise
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SyncError(f"Could not deploy the public bundle: {exc}") from exc


def run_sync(
    store: AtlasStore, dry_run: bool = False, skip_scan: bool = False,
    local_only_build: bool = False, runner: SSHRunner | None = None, *,
    progress: Progress | None = None,
) -> SyncPlan | PublishResult:
    """Refresh scan data, build or preview the bundle, then optionally deploy it."""
    if not skip_scan:
        if progress is not None:
            progress("Refreshing workspace scan", 0.1)
        scan = run_scan(TaskManager(store))
        if scan.status != "succeeded":
            raise SyncError(scan.error or "Workspace scan failed")
    if progress is not None:
        progress("Preparing public bundle", 0.5)
    result = build_publish_bundle(store, dry_run=dry_run)
    if isinstance(result, PublishResult) and not local_only_build:
        config, _ = store.load()
        if config.sync is not None and config.sync.host:
            if progress is not None:
                progress("Deploying over SSH", 0.8)
            result.deployed = deploy_via_ssh(store, config.sync, runner=runner)
    return result


def run_sync_task(
    manager: TaskManager, *, dry_run: bool = False, skip_scan: bool = False,
    local_only_build: bool = False, background: bool = False,
) -> TaskState:
    def work(progress: Progress) -> dict[str, JsonValue]:
        return run_sync(
            manager.store, dry_run=dry_run, skip_scan=skip_scan,
            local_only_build=local_only_build, progress=progress,
        ).model_dump(mode="json")

    return manager.run("sync", work, background=background)
