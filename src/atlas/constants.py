"""Project Atlas defaults and the vocabulary shared by its backend and CLI."""

import json
import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType


DEFAULT_DATA_DIR = Path(r"D:\_ProjectAtlas")
DEFAULT_ROOTS: Mapping[str, Path] = MappingProxyType({
    "vscode": Path(r"D:\code\VS Code"),
    "project": Path(r"D:\project"),
    "pio": Path(r"D:\code\PlatformIO"),
})


def location_file() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "BoneDeck" / "storage.json"


def get_data_dir() -> Path:
    """Explicit process overrides isolate preview servers from the user's library."""
    if override := os.environ.get("ATLAS_DATA_DIR"):
        return Path(override)
    try:
        raw = location_file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return DEFAULT_DATA_DIR
    target = Path(json.loads(raw)["data_dir"])
    if not target.is_absolute() or not (target / "atlas.yaml").is_file():
        raise ValueError(f"核心数据库不可用，请检查磁盘或存储设置 {location_file()}：{target}")
    return target


def get_roots(overrides: Mapping[str, str | Path] | None = None) -> dict[str, Path]:
    """Merge defaults, ATLAS_ROOTS JSON, per-alias env vars, and explicit roots.

    Per-alias overrides use names such as ``ATLAS_ROOT_PROJECT``. Explicit
    overrides take precedence, and aliases omitted at each level are inherited.
    """
    roots = dict(DEFAULT_ROOTS)
    raw = os.environ.get("ATLAS_ROOTS")
    if raw:
        try:
            values = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("ATLAS_ROOTS must be a JSON object of root paths") from exc
        if not isinstance(values, dict) or any(
            not isinstance(path, str) or not path for path in values.values()
        ):
            raise ValueError("ATLAS_ROOTS must be a JSON object of nonempty root paths")
        roots.update({alias: Path(path) for alias, path in values.items()})
    for alias in roots:
        if value := os.environ.get(f"ATLAS_ROOT_{alias.upper()}"):
            roots[alias] = Path(value)
    if overrides:
        roots.update({alias: Path(path) for alias, path in overrides.items()})
    return roots


ATLAS_DATA_DIR = get_data_dir()

DIRECTORY_BLACKLIST = frozenset({
    "node_modules", ".venv", "venv", "dist", "build", "build_host", ".git",
    ".vscode", "__pycache__", ".pnpm-store", ".local-runtime", ".pio",
    ".tmp-tests", "test-results", "tmp", "logs", "out", "output", "scratch",
})
NOISE_FILE_EXTENSIONS = frozenset({".log", ".tmp", ".lock", ".blend1"})
NOISE_FILE_NAMES = frozenset({".ds_store", "thumbs.db"})
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"})

THUMB_MAX_DEPTH = 4
THUMB_MAX_CANDIDATES_PER_DIRECTORY = 200
THUMB_MAX_CANDIDATES_PER_PRODUCT = 400
THUMB_MAX_GALLERY_IMAGES = 4
THUMB_COVER_MAX_SIZE = 800
THUMB_GALLERY_MAX_SIZE = 600
THUMB_WEBP_QUALITY = 78
THUMB_BUDGET_BYTES = 18 * 1024 * 1024
COVER_UPLOAD_MAX_BYTES = 20 * 1024 * 1024
COVER_UPLOAD_MAX_DIMENSION = 12_000
COVER_UPLOAD_MAX_PIXELS = 80_000_000
COVER_WEBP_MAX_SIZE = 1_200
COVER_WEBP_QUALITY = 84


class ProductStatus(StrEnum):
    """Lifecycle state of a cataloged product."""

    INCUBATING = "incubating"
    ACTIVE = "active"
    MAINTAINING = "maintaining"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class BindingRole(StrEnum):
    """Role played by a directory bound to a product."""

    CODE = "code"
    FIRMWARE = "firmware"
    DESIGN = "design"
    THREE_D = "3d"
    MEDIA = "media"
    MISC = "misc"


class RelationType(StrEnum):
    """Product links, with companion links treated as symmetric."""

    EVOLVED_FROM = "evolved_from"
    COMPANION_OF = "companion_of"
    FORKED_FROM = "forked_from"
    PART_OF = "part_of"
    USES = "uses"
