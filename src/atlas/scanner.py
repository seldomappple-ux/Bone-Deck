"""Read-only workspace discovery and persistence of the local Atlas snapshot."""

import os
import re
import subprocess
from bisect import insort
from collections import Counter, defaultdict
from hashlib import sha256
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISDIR, S_ISREG

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .constants import (
    DIRECTORY_BLACKLIST, NOISE_FILE_EXTENSIONS, NOISE_FILE_NAMES,
    THUMB_MAX_CANDIDATES_PER_PRODUCT, get_roots,
)
from .media import (
    ImageCandidate, PhotoSource, collect_image_candidates, enforce_thumb_budget, generate_product_thumbnails,
    image_role_priority,
)
from .models import (
    AtlasConfig, Binding, DateRecord, MemoryDoc, Product, ProductSnapshot, RecentFile,
    Snapshot, TimelineMonth,
)
from .paths import (
    atomic_write, make_binding_id, make_temp_product_id, parse_alias_path, read_scan_stat, runtime_path,
)
from .store import AtlasStore, _file_lock, _note_path, note_revision

_PROBE_DEPTH = 3
_RECENT_LIMIT = 5
_DOC_MAX_BYTES = 256 * 1024
_MARKER_PILLS = {
    "platformio.ini": ("platformio.ini", "PlatformIO"),
    "package.json": ("package.json", "Node.js"),
    "pyproject.toml": ("pyproject.toml", "Python"),
    ".git": (".git", "Git"),
    "cargo.toml": ("Cargo.toml", "Rust"),
    "cmakelists.txt": ("CMakeLists.txt", "CMake"),
}
_TYPE_PILLS = {
    ".3mf": "3MF", ".stl": "STL", ".blend": "BLEND", ".step": "STEP", ".stp": "STEP",
    ".psd": "PSD", ".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".md": "Markdown",
}
_DOC_PRIORITY = {
    name.casefold(): rank for rank, name in enumerate((
        ".agents/PROGRESS.md", ".agents/current.yaml", ".agents/profile.yaml",
        ".agents/project.yaml", "PROGRESS.md", "START_HERE.md", "AGENTS.md",
        "README_中文.md", "README_涓枃.md", "README.md", "PRD.md", "CHANGELOG.md",
    ))
}
_ENTRY_PRIORITY = len(_DOC_PRIORITY)
_SUBSYSTEM_PRIORITY = _ENTRY_PRIORITY + 1
_DOC_FIELDS = {
    "summary": "summary", "progress": "summary", "概述": "summary", "摘要": "summary",
    "进展": "summary", "当前进展": "summary",
    "stage": "stage", "阶段": "stage", "当前阶段": "stage",
    "blocker": "blocker", "blockers": "blocker", "阻塞": "blocker", "阻塞项": "blocker",
    "next": "next", "next steps": "next", "下一步": "next",
}
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_FIELD_LINE = re.compile(r"^\s*(?:[-*+]\s+)?([\w *-]+?)\s*[:：](?:\*\*)?\s*(.+)$")
_DOC_DATE = re.compile(
    r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_THUMB_NAME = re.compile(r"[a-f0-9]{64}\.webp")


@dataclass(slots=True)
class _BindingScan:
    disk_bytes: int = 0
    days: Counter[str] = field(default_factory=Counter)
    earliest_file: DateRecord | None = None
    latest_file: DateRecord | None = None
    earliest_doc: DateRecord | None = None
    earliest_git: DateRecord | None = None
    latest_git: DateRecord | None = None
    recent: list[RecentFile] = field(default_factory=list)
    docs: list[tuple[int, MemoryDoc]] = field(default_factory=list)
    markers: set[str] = field(default_factory=set)
    pills: set[str] = field(default_factory=set)


def _datetime(value: datetime | str) -> datetime:
    timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)


def _date_key(record: DateRecord) -> datetime:
    return _datetime(record.date)


def _recent_key(recent: RecentFile) -> tuple[float, str, str]:
    return -recent.mtime.timestamp(), recent.binding_id, recent.rel_path.casefold()


def _memory_key(item: tuple[int, MemoryDoc]) -> tuple[int, float, str]:
    rank, doc = item
    return rank, -doc.updated_at.timestamp() if doc.updated_at else 0, doc.source_path


def _directory_entries(directory: Path) -> Iterator[tuple[Path, os.stat_result]]:
    try:
        for path in directory.iterdir():
            if (info := read_scan_stat(path)) is not None:
                yield path, info
    except OSError:
        return


def _git_dates(directory: Path, source_path: str) -> tuple[DateRecord, DateRecord] | None:
    # Inherited Git variables can redirect repository access or enable file tracing.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(
        GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
        GIT_CEILING_DIRECTORIES=str(directory.parent),
        GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0",
    )
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "log", "--no-show-signature", "--format=%cI", "HEAD", "--"],
            shell=False, timeout=5, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace", check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode or not result.stdout.strip():
        return None
    try:
        dates = [_datetime(line) for line in result.stdout.splitlines()]
    except ValueError:
        return None
    return (
        DateRecord(date=min(dates), source="git", path=source_path),
        DateRecord(date=max(dates), source="git", path=source_path),
    )


def _yaml_fields(text: str) -> dict[str, str]:
    try:
        values = YAML(typ="safe").load(text)
    except (YAMLError, ValueError, RecursionError):
        return {}
    if not isinstance(values, dict):
        return {}
    fields: dict[str, str] = {}
    for label, value in values.items():
        key = _DOC_FIELDS.get(str(label).strip().casefold().replace("_", " "))
        if key is None:
            continue
        if isinstance(value, str):
            fields[key] = value.strip()[:600]
        elif isinstance(value, list):
            fields[key] = "\n".join(item.strip() for item in value if isinstance(item, str))[:600]
    return fields


def _markdown_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    if text.startswith("---\n"):
        header, separator, body = text[4:].partition("\n---\n")
        if separator:
            fields = _yaml_fields(header)
            text = body
    section: str | None = None
    lines: list[str] = []
    first_line = ""
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = _HEADING.match(line)
        field_line = _FIELD_LINE.match(line)
        label = field_line[1].strip("* ").casefold() if field_line else ""
        if heading or label in _DOC_FIELDS:
            if section is not None and lines:
                fields.setdefault(section, "\n".join(lines).strip()[:600])
            lines.clear()
            section = _DOC_FIELDS.get(heading[1].casefold()) if heading else None
            if field_line and label in _DOC_FIELDS:
                fields.setdefault(_DOC_FIELDS[label], field_line[2].strip()[:600])
        elif stripped:
            if section is not None:
                lines.append(stripped)
            if not first_line:
                first_line = stripped
    if section is not None and lines:
        fields.setdefault(section, "\n".join(lines).strip()[:600])
    if first_line:
        fields.setdefault("summary", first_line[:600])
    return fields


def _extract_doc(
    path: Path, source_path: str, mtime: datetime, rank: int, scope: str | None = None,
) -> tuple[tuple[int, MemoryDoc], DateRecord | None] | None:
    try:
        with path.open("rb") as handle:
            text = handle.read(_DOC_MAX_BYTES).decode("utf-8-sig", errors="replace")
    except OSError:
        return None
    if not text.strip():
        return None
    text = text.replace("\r\n", "\n")
    fields = _yaml_fields(text) if path.suffix.casefold() == ".yaml" else _markdown_fields(text)
    doc = MemoryDoc(
        source_path=source_path, updated_at=mtime, excerpt=text.strip()[:1200],
        is_subsystem=scope is not None, scope=scope, **fields,
    )
    dates: list[datetime] = []
    for match in _DOC_DATE.finditer(text):
        try:
            dates.append(_datetime(match[0]))
        except ValueError:
            continue
    earliest = DateRecord(date=min(dates), source="doc", path=source_path) if dates else None
    return (rank, doc), earliest


def _scan_binding(
    binding: Binding, directory: Path, skip_directory: Callable[[Path], bool],
) -> _BindingScan:
    scan = _BindingScan()
    pending = [(directory, 0)]
    entries: list[RecentFile] = []
    regular_docs: list[tuple[int, RecentFile, str | None]] = []
    while pending:
        parent, depth = pending.pop()
        if skip_directory(parent):
            continue
        if (info := read_scan_stat(parent)) is None or not S_ISDIR(info.st_mode):
            continue
        for path, info in _directory_entries(parent):
            name = path.name.casefold()
            is_directory = S_ISDIR(info.st_mode)
            is_file = S_ISREG(info.st_mode) and info.st_size > 0
            if depth <= _PROBE_DEPTH and (is_file or is_directory and name == ".git"):
                if marker := _MARKER_PILLS.get(name):
                    scan.markers.add(marker[0])
                    scan.pills.add(marker[1])
                    if name == ".git" and not skip_directory(path):
                        relative = parent.relative_to(directory).as_posix()
                        source_path = binding.path if relative == "." else f"{binding.path}/{relative}"
                        if result := _git_dates(parent, source_path):
                            earliest, latest = result
                            scan.earliest_git = min(
                                filter(None, (scan.earliest_git, earliest)), key=_date_key,
                            )
                            scan.latest_git = max(
                                filter(None, (scan.latest_git, latest)), key=_date_key,
                            )
            if is_directory and name not in DIRECTORY_BLACKLIST:
                pending.append((path, depth + 1))
            if not is_file or name in NOISE_FILE_NAMES or path.suffix.casefold() in NOISE_FILE_EXTENSIONS:
                continue

            relative = path.relative_to(directory).as_posix()
            try:
                mtime = datetime.fromtimestamp(info.st_mtime, UTC)
            except (OSError, OverflowError, ValueError):
                continue
            scan.disk_bytes += info.st_size
            scan.days[mtime.date().isoformat()] += 1
            recent = RecentFile(
                role=binding.role, binding_id=binding.binding_id, rel_path=relative,
                mtime=mtime, size=info.st_size,
            )
            insort(scan.recent, recent, key=_recent_key)
            del scan.recent[_RECENT_LIMIT:]
            record = DateRecord(date=mtime, source="file", path=f"{binding.path}/{relative}")
            if scan.earliest_file is None or mtime < _date_key(scan.earliest_file):
                scan.earliest_file = record
            if scan.latest_file is None or mtime > _date_key(scan.latest_file):
                scan.latest_file = record
            if pill := _TYPE_PILLS.get(path.suffix.casefold()):
                scan.pills.add(pill)

            if (rank := _DOC_PRIORITY.get(relative.casefold())) is not None:
                regular_docs.append((rank, recent, None))
            elif depth <= 2 and name == "current_status.md":
                scope = path.parent.relative_to(directory).as_posix() if depth else directory.name
                regular_docs.append((_SUBSYSTEM_PRIORITY, recent, scope))
            elif depth == 1 and parent.name.casefold() == "entries" and path.suffix.casefold() == ".md":
                insort(entries, recent, key=_recent_key)
                del entries[2:]

    for rank, recent, scope in [*regular_docs, *((_ENTRY_PRIORITY, item, None) for item in entries)]:
        path = directory / recent.rel_path
        if (info := read_scan_stat(path)) is None or not S_ISREG(info.st_mode):
            continue
        if extracted := _extract_doc(path, f"{binding.path}/{recent.rel_path}", recent.mtime, rank, scope):
            ranked_doc, earliest = extracted
            scan.docs.append(ranked_doc)
            if earliest is not None and (
                scan.earliest_doc is None or _date_key(earliest) < _date_key(scan.earliest_doc)
            ):
                scan.earliest_doc = earliest
    return scan


def _rebind_scan(cached: _BindingScan, binding: Binding) -> _BindingScan:
    """Reuse a directory scan for another binding while preserving its own binding_id and role."""
    return _BindingScan(
        disk_bytes=cached.disk_bytes,
        days=Counter(cached.days),
        earliest_file=cached.earliest_file,
        latest_file=cached.latest_file,
        earliest_doc=cached.earliest_doc,
        earliest_git=cached.earliest_git,
        latest_git=cached.latest_git,
        recent=[
            item.model_copy(update={"binding_id": binding.binding_id, "role": binding.role})
            for item in cached.recent
        ],
        docs=list(cached.docs),
        markers=set(cached.markers),
        pills=set(cached.pills),
    )


def _timeline(products: list[ProductSnapshot]) -> dict[str, TimelineMonth]:
    months: dict[str, set[str]] = defaultdict(set)
    for product in products:
        if not product.hidden:
            for record in (product.earliest_record, product.latest_activity, product.latest_progress):
                if record is not None:
                    months[_date_key(record).strftime("%Y-%m")].add(product.id)
    return {
        month: TimelineMonth(month=month, active_product_ids=sorted(ids), count=len(ids))
        for month, ids in sorted(months.items())
    }


def scan_policy(config: AtlasConfig, roots: dict[str, Path]) -> str:
    """Invalidate derived data if scan boundaries changed, even for skip-scan."""
    nested = sorted(b.path.casefold() for p in config.products for b in p.bindings if "/" in b.path)
    policy = (sorted((k, str(v.resolve())) for k, v in roots.items()), nested, sorted(config.ignored_paths))
    return sha256(repr(policy).encode()).hexdigest()


class AtlasScanner:
    """Scan configured bindings and unassigned root children into a local snapshot."""

    def __init__(self, store: AtlasStore) -> None:
        self.store = store

    def scan(self, incremental: bool = True) -> Snapshot:
        config, revision = self.store.load()
        roots = {alias: Path(os.path.abspath(path)) for alias, path in
                 get_roots({**config.roots, **self.store.roots}).items()}
        data_dir = self.store.data_dir
        snapshot_path = runtime_path(data_dir / "cache" / "snapshot.json", data_dir, roots)
        lock_path = runtime_path(data_dir / "cache" / "scan.lock", data_dir, roots)
        thumbs_dir = runtime_path(self.store.thumbs_dir, data_dir, roots)
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        with _file_lock(lock_path, self.store.lock_timeout):
            products = self._scan_products(config, roots, incremental)
            surviving = enforce_thumb_budget(
                data_dir, {item.id: item.thumbs for item in products}, roots=roots, prune=False,
            )
            manual_covers = {item.id: item.cover for item in config.products}
            for product in products:
                product.thumbs = surviving[product.id]
                product.cover = manual_covers.get(product.id) or next(iter(product.thumbs), None)
            snapshot = Snapshot(
                schema_version=config.schema_version,
                scan_policy=scan_policy(config, roots), domain_names=config.domain_names,
                partner_names=config.partner_names, category_rules=config.category_rules,
                views=config.views, layouts=config.layouts,
                generated_at=datetime.now(UTC), revision=revision, clusters=config.clusters,
                products=products, relations=config.relations, timeline=_timeline(products),
            )
            atomic_write(
                snapshot_path, (snapshot.model_dump_json(indent=2) + "\n").encode("utf-8"), data_dir, roots,
            )
            # Keep the old snapshot's media available until its replacement is committed.
            keep = {reference for references in surviving.values() for reference in references}
            for path, info in _directory_entries(thumbs_dir):
                if S_ISREG(info.st_mode) and _THUMB_NAME.fullmatch(path.name) and f"thumbs/{path.name}" not in keep:
                    runtime_path(path, data_dir, roots).unlink(missing_ok=True)
            return snapshot

    def _scan_products(
        self, config: AtlasConfig, roots: dict[str, Path], incremental: bool,
    ) -> list[ProductSnapshot]:
        ignored = {path.casefold() for path in config.ignored_paths}

        def is_ignored(path: str) -> bool:
            relative = path.casefold()
            while relative:
                if relative in ignored:
                    return True
                relative = relative.rpartition("/")[0]
            return False

        def locate(binding: Binding) -> tuple[Path, Callable[[Path], bool]] | None:
            try:
                alias, relative = parse_alias_path(binding.path)
            except ValueError:
                return None
            if alias not in roots or is_ignored(binding.path):
                return None
            root = roots[alias]
            location = root
            for index, component in enumerate(relative.split("/")):
                location /= component
                if index and component.casefold() in DIRECTORY_BLACKLIST:
                    return None
            for path in (location, *location.parents):
                if (info := read_scan_stat(path)) is None or not S_ISDIR(info.st_mode):
                    return None
                if path == root:
                    break
            def excluded(path: Path) -> bool:
                return (path != location and path in registered) or is_ignored(
                    f"{alias}:{path.relative_to(root).as_posix()}"
                )
            return location, excluded

        registered: set[Path] = set()
        registered_aliases = {binding.path.casefold() for item in config.products for binding in item.bindings}
        products = list(config.products)
        product_ids = {item.id.casefold() for item in products}
        for product in products:
            for binding in product.bindings:
                if result := locate(binding):
                    registered.add(result[0])

        for alias, root in sorted(roots.items()):
            if (info := read_scan_stat(root)) is None or not S_ISDIR(info.st_mode):
                continue
            for child, info in sorted(_directory_entries(root), key=lambda entry: entry[0].name.casefold()):
                path = f"{alias}:{child.name}"
                if (
                    not S_ISDIR(info.st_mode) or child in registered or is_ignored(path)
                    or path.casefold() in registered_aliases
                ):
                    continue
                try:
                    product_id = make_temp_product_id(alias, child.name)
                except ValueError:
                    continue
                if product_id.casefold() in product_ids:
                    continue
                products.append(Product(id=product_id, name=child.name, bindings=[
                    Binding(binding_id=make_binding_id(path), path=path),
                ]))
                registered.add(child)
                product_ids.add(product_id.casefold())

        dir_cache: dict[Path, _BindingScan] = {}
        return [
            self._scan_product(product, index >= len(config.products), locate, roots, incremental, dir_cache)
            for index, product in enumerate(products)
        ]

    def _scan_product(
        self, product: Product, unassigned: bool,
        locate: Callable[[Binding], tuple[Path, Callable[[Path], bool]] | None],
        roots: dict[str, Path], incremental: bool,
        dir_cache: dict[Path, _BindingScan] | None = None,
    ) -> ProductSnapshot:
        scans: list[_BindingScan] = []
        binding_disk_bytes: dict[str, int] = {}
        binding_resolved_paths: dict[str, str] = {}
        locations: list[tuple[Binding, Path, Callable[[Path], bool], bool]] = []
        for binding in sorted(product.bindings, key=lambda item: image_role_priority(item.role)):
            if found := locate(binding):
                directory, skip_directory = found
                resolved_dir = directory.resolve()
                if dir_cache is not None and resolved_dir in dir_cache:
                    scanned = _rebind_scan(dir_cache[resolved_dir], binding)
                else:
                    scanned = _scan_binding(binding, directory, skip_directory)
                    if dir_cache is not None:
                        dir_cache[resolved_dir] = scanned
                scans.append(scanned)
                binding_disk_bytes[binding.binding_id] = scanned.disk_bytes
                binding_resolved_paths[binding.binding_id] = os.path.normcase(str(resolved_dir))
                alias, _ = parse_alias_path(binding.path)
                photo = alias == "photo" or roots[alias].name.casefold() == "photo"
                locations.append((binding, directory, skip_directory, photo))

        def thumbnails(source: PhotoSource | None, nef: bool = False) -> list[str]:
            candidates: list[ImageCandidate] = []
            for binding, directory, skip_directory, photo in locations:
                if not photo and (source not in (None, "ordinary") or nef):
                    continue
                candidates.extend(collect_image_candidates(
                    directory, binding.role, skip_directory=skip_directory,
                    max_per_product=THUMB_MAX_CANDIDATES_PER_PRODUCT - len(candidates),
                    source=source if photo else None, nef_preview=nef,
                ))
            return generate_product_thumbnails(
                self.store.data_dir, product.id, candidates, incremental=incremental, roots=roots,
            )

        # Never fill an edited gallery with originals. Fall through only if no
        # file decoded. Pillow can read the embedded TIFF preview in some NEFs.
        thumbs = []
        if any(photo for *_, photo in locations):
            sources: tuple[PhotoSource, ...] = ("after", "alternate", "ordinary")
            for source in sources:
                thumbs = thumbnails(source) or thumbnails(source, nef=True)
                if thumbs:
                    break
        else:
            thumbs = thumbnails(None)

        docs = [doc for _, doc in sorted((pair for scan in scans for pair in scan.docs), key=_memory_key)]
        progress = next((doc for doc in docs if not doc.is_subsystem and doc.updated_at is not None), None)
        dated_records = [record for scan in scans for record in (scan.earliest_doc, scan.earliest_git) if record]
        earliest_files = [scan.earliest_file for scan in scans if scan.earliest_file]
        latest = [record for scan in scans for record in (scan.latest_file, scan.latest_git) if record]
        data_dir = self.store.data_dir
        note_path = _note_path(product.id, data_dir, roots)
        try:
            note = note_path.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeError):
            note = None
        return ProductSnapshot(
            **product.model_dump(), unassigned=unassigned,
            earliest_record=min(dated_records or earliest_files, key=_date_key, default=None),
            latest_activity=max(latest, key=_date_key, default=None),
            latest_progress=DateRecord(
                date=progress.updated_at, source="doc", path=progress.source_path,
            ) if progress is not None and progress.updated_at is not None else None,
            recent_files=sorted((item for scan in scans for item in scan.recent), key=_recent_key)[:_RECENT_LIMIT],
            memory_docs=docs, file_type_pills=sorted({pill for scan in scans for pill in scan.pills}),
            project_markers=sorted({marker for scan in scans for marker in scan.markers}),
            thumbs=thumbs,
            note=note, note_revision=note_revision(note),
            disk_bytes=sum(s.disk_bytes for s in scans) if scans else None,
            binding_disk_bytes=binding_disk_bytes,
            binding_resolved_paths=binding_resolved_paths,
            activity_days=dict(sum((s.days for s in scans), Counter())),
        )


def scan_workspace(store: AtlasStore, incremental: bool = True) -> Snapshot:
    """Scan and atomically persist a catalog snapshot in the store's cache."""
    return AtlasScanner(store).scan(incremental=incremental)
