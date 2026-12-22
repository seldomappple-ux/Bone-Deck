"""Copy the active local library and publish its location only after verification."""

import hashlib
import json
import os
import shutil
from contextlib import ExitStack
from pathlib import Path

from .constants import get_data_dir, location_file
from .paths import atomic_write, ensure_outside_roots, runtime_path
from .store import AtlasStore, _file_lock, _root_aliases
from .tasks import TaskManager


def selectable(store: AtlasStore) -> bool:
    return not os.getenv("ATLAS_DATA_DIR") and store.data_dir == get_data_dir().resolve()


def _files(root: Path):
    for entry in root.iterdir():
        if entry.is_symlink() or entry.is_junction():
            raise ValueError(f"数据目录存在重定向，无法安全复制：{entry}")
        if entry.is_dir():
            yield from _files(entry)
        elif entry.is_file() and entry.suffix != ".lock":
            yield entry


def _digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def migrate(manager: TaskManager, source: str, path: str, revision: str) -> AtlasStore:
    store = manager.store
    origin = store.data_dir
    if not selectable(store) or str(origin) != source:
        raise ValueError("此服务使用指定的数据目录，或存储位置已变化，请刷新。")
    dest = Path(path.strip())
    if not dest.is_absolute() or str(dest).startswith(("\\\\", "//")):
        raise ValueError("请选择本机磁盘上的绝对路径")
    dest = dest.resolve()
    if str(dest).startswith(("\\\\", "//")):
        raise ValueError("请选择本机磁盘上的目录")
    pointer = location_file()
    if dest.is_relative_to(origin) or origin.is_relative_to(dest) or pointer.is_relative_to(dest):
        raise ValueError("新位置不能与当前数据目录或配置目录重叠")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError("请选择空文件夹或新建目录，不会覆盖已有文件")
    with ExitStack() as locks:
        locks.enter_context(store._locked(revision))
        config, current = store.load()
        if current != revision or not selectable(store):
            raise ValueError("数据已变化，请刷新后重试")
        roots = _root_aliases(config, store.roots)
        ensure_outside_roots(dest, roots)
        ensure_outside_roots(pointer.resolve(), roots)
        for root in roots.values():
            if root.resolve().is_relative_to(dest):
                raise ValueError("新位置不能包含项目扫描目录")
        for kind in ("scan", "sync"):
            manager._lease(kind, locks)
        for lock in ("scan-schedule.lock", "cache/tasks.lock", "cache/scan.lock", "cache/publish.lock"):
            locks.enter_context(_file_lock(runtime_path(origin / lock, origin, roots), 0))
        files = list(_files(origin))
        if not (origin / "atlas.yaml").is_file():
            raise ValueError("缺少当前数据库 atlas.yaml")
        dest.mkdir(parents=True, exist_ok=True)
        if any(dest.iterdir()):
            raise ValueError("目标文件夹已被占用")
        if shutil.disk_usage(dest).free < sum(f.stat().st_size for f in files):
            raise ValueError("目标磁盘可用空间不足")
        for src in files:
            dst = runtime_path(dest / src.relative_to(origin), dest, roots)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with src.open("rb") as reader, dst.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
            shutil.copystat(src, dst)
            if _digest(src) != _digest(dst):
                raise ValueError(f"副本校验失败：{src.name}")
        new = AtlasStore(dest, roots=store.roots)
        new.validate_config().raise_for_errors()
        if new.load()[1] != current:
            raise ValueError("副本版本不一致")
        new.initialize(expected_revision=current)
        pointer.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(pointer, json.dumps({"data_dir": str(dest)}).encode(), pointer.parent, roots)
        return new
