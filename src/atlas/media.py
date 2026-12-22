"""Read-only image sampling and guarded Atlas WebP writes."""

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Literal

from PIL import Image, ImageOps

from .constants import (
    COVER_UPLOAD_MAX_BYTES, COVER_UPLOAD_MAX_DIMENSION, COVER_UPLOAD_MAX_PIXELS,
    COVER_WEBP_MAX_SIZE, COVER_WEBP_QUALITY, DIRECTORY_BLACKLIST, IMAGE_EXTENSIONS,
    THUMB_BUDGET_BYTES, THUMB_COVER_MAX_SIZE, THUMB_GALLERY_MAX_SIZE,
    THUMB_MAX_CANDIDATES_PER_DIRECTORY, THUMB_MAX_CANDIDATES_PER_PRODUCT,
    THUMB_MAX_DEPTH, THUMB_MAX_GALLERY_IMAGES, THUMB_WEBP_QUALITY, BindingRole, get_roots,
)
from .models import ApplyResult, PatchDocument, PatchOp
from .paths import atomic_write, read_scan_stat, runtime_path, validate_filename
from .store import AtlasStore, CoverUpload

_VISUAL_ROLES = {BindingRole.DESIGN, BindingRole.THREE_D, BindingRole.MEDIA}
_NAME_HINTS = ("cover", "thumb", "preview", "render", "hero", "final")
_AFTER_DIR = re.compile(r"(?:^|[\s_-])(?:after|aftt?)(?![a-z])", re.I)
PhotoSource = Literal["after", "alternate", "ordinary"]
_IMAGE_ERRORS = (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError)
_ORIGINAL_EXTENSIONS = {"jpeg": ".jpg", "tiff": ".tif", "jpeg2000": ".jp2"}


@dataclass(frozen=True, slots=True)
class ImageCandidate:
    path: Path
    role: BindingRole
    mtime_ns: int
    size: int


def image_role_priority(role: BindingRole) -> int:
    return 0 if role in _VISUAL_ROLES else 1


def _name_priority(name: str) -> int:
    stem = Path(name).stem.casefold()
    return next((index for index, hint in enumerate(_NAME_HINTS) if hint in stem), len(_NAME_HINTS))


def _candidate_priority(candidate: ImageCandidate) -> tuple[int, int, int, str]:
    return (
        image_role_priority(candidate.role), _name_priority(candidate.path.name),
        -candidate.mtime_ns, str(candidate.path).casefold(),
    )


def photo_source(name: str) -> PhotoSource:
    """Distinguish the main edited folder from named delivery/copy variants."""
    if name.strip().casefold() in {"after", "aft"}:
        return "after"
    return "alternate" if _AFTER_DIR.search(name) else "ordinary"


def collect_image_candidates(
    directory: Path, role: BindingRole = BindingRole.MISC, *,
    max_depth: int = THUMB_MAX_DEPTH,
    max_per_directory: int = THUMB_MAX_CANDIDATES_PER_DIRECTORY,
    max_per_product: int = THUMB_MAX_CANDIDATES_PER_PRODUCT,
    skip_directory: Callable[[Path], bool] | None = None,
    source: PhotoSource | None = None,
    nef_preview: bool = False,
) -> list[ImageCandidate]:
    """Apply the photo selection before the sampling cap, including nested shoots."""
    limit = min(max_per_directory, max_per_product)
    if limit <= 0 or max_depth < 0:
        return []
    candidates: list[ImageCandidate] = []
    extensions = {".nef"} if nef_preview else IMAGE_EXTENSIONS
    pending = [(directory, 0, photo_source(directory.name))]
    while pending and len(candidates) < limit:
        parent, depth, edited = pending.pop()
        if source is not None and edited not in ("ordinary", source):
            continue
        if skip_directory is not None and skip_directory(parent):
            continue
        if (info := read_scan_stat(parent)) is None or not S_ISDIR(info.st_mode):
            continue
        try:
            children = sorted(parent.iterdir(), key=lambda path: (
                path.suffix.casefold() not in extensions, _name_priority(path.name),
                path.name.casefold(),
            ))
        except OSError:
            continue
        subdirs: list[tuple[Path, int, PhotoSource]] = []
        for child in children:
            image_name = child.suffix.casefold() in extensions and (source is None or edited == source)
            descend = depth < max_depth and child.name.casefold() not in DIRECTORY_BLACKLIST
            if not (image_name or descend) or (info := read_scan_stat(child)) is None:
                continue
            if image_name and S_ISREG(info.st_mode) and info.st_size:
                candidates.append(ImageCandidate(child, role, info.st_mtime_ns, info.st_size))
                if len(candidates) == limit:
                    break
            elif descend and S_ISDIR(info.st_mode):
                group = photo_source(child.name) if source and edited == "ordinary" else edited
                subdirs.append((child, depth + 1, group))
        pending.extend(reversed(subdirs))
    return sorted(candidates, key=_candidate_priority)


def _check_dimensions(image: Image.Image) -> None:
    width, height = image.size
    if (
        max(width, height) > COVER_UPLOAD_MAX_DIMENSION
        or width * height > COVER_UPLOAD_MAX_PIXELS
        or min(width, height) < 1
    ):
        raise ValueError("Image dimensions exceed the permitted limits")


def _encode_webp(image: Image.Image, max_size: int, quality: int) -> bytes:
    normalized = ImageOps.exif_transpose(image)
    has_alpha = "A" in normalized.getbands() or "transparency" in normalized.info
    normalized = normalized.convert("RGBA" if has_alpha else "RGB")
    normalized.info.clear()
    normalized.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    output = BytesIO()
    normalized.save(output, format="WEBP", quality=quality)
    return output.getvalue()


def generate_product_thumbnails(
    data_dir: Path, product_id: str, candidates: Sequence[ImageCandidate], *,
    incremental: bool = True, roots: Mapping[str, Path] | None = None,
) -> list[str]:
    """Return data-relative WebP paths with the primary auto-cover first."""
    data_dir = data_dir.resolve()
    roots = get_roots(roots)
    thumbs_dir = runtime_path(data_dir / "thumbs", data_dir, roots)
    thumbs: list[str] = []
    seen: set[Path] = set()
    for candidate in sorted(candidates, key=_candidate_priority)[:THUMB_MAX_CANDIDATES_PER_PRODUCT]:
        if candidate.path in seen:
            continue
        seen.add(candidate.path)
        max_size = THUMB_GALLERY_MAX_SIZE if thumbs else THUMB_COVER_MAX_SIZE
        values = (product_id, candidate.path, candidate.mtime_ns, candidate.size, max_size)
        key = sha256("\0".join(map(str, values)).encode("utf-8")).hexdigest()
        path = runtime_path(thumbs_dir / f"{key}.webp", data_dir, roots)
        info = read_scan_stat(candidate.path)
        if (
            info is None or not S_ISREG(info.st_mode)
            or (info.st_mtime_ns, info.st_size) != (candidate.mtime_ns, candidate.size)
        ):
            continue
        if not (incremental and path.is_file() and path.stat().st_size):
            try:
                with Image.open(candidate.path) as image:
                    _check_dimensions(image)
                    encoded = _encode_webp(image, max_size, THUMB_WEBP_QUALITY)
            except _IMAGE_ERRORS:
                continue
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(path, encoded, data_dir, roots)
        thumbs.append(f"thumbs/{path.name}")
        if len(thumbs) == 1 + THUMB_MAX_GALLERY_IMAGES:
            break
    return thumbs


def enforce_thumb_budget(
    data_dir: Path, products_thumbs: Mapping[str, Sequence[str]],
    max_bytes: int = THUMB_BUDGET_BYTES, *, roots: Mapping[str, Path] | None = None,
    prune: bool = True,
) -> dict[str, list[str]]:
    """Drop galleries first, then shrink covers as needed without dropping any."""
    if max_bytes < 0:
        raise ValueError("The thumbnail budget cannot be negative")
    data_dir = data_dir.resolve()
    roots = get_roots(roots)
    thumbs_dir = runtime_path(data_dir / "thumbs", data_dir, roots)
    paths: dict[str, Path] = {}
    sizes: dict[str, int] = {}
    surviving: dict[str, list[str]] = {}
    for product, references in products_thumbs.items():
        surviving[product] = []
        for reference in references:
            prefix, _, name = reference.partition("/")
            if prefix != "thumbs" or Path(validate_filename(name)).suffix != ".webp":
                raise ValueError(f"Invalid thumbnail reference {reference!r}")
            path = runtime_path(thumbs_dir / name, data_dir, roots)
            if path.is_file():
                paths[reference] = path
                sizes[reference] = path.stat().st_size
                surviving[product].append(reference)

    primaries = {references[0] for references in surviving.values() if references}
    galleries = sorted(sizes.keys() - primaries, key=lambda ref: (-sizes[ref], ref))
    total = sum(sizes.values())
    dropped: set[str] = set()
    for reference in galleries:
        if total <= max_bytes:
            break
        total -= sizes[reference]
        dropped.add(reference)
        if prune:
            runtime_path(paths[reference], data_dir, roots).unlink(missing_ok=True)
    if dropped:
        surviving = {
            product: [ref for ref in references if ref not in dropped]
            for product, references in surviving.items()
        }

    for max_size in (640, 480, 320, 240, 160, 96, 48, 24, 8, 1):
        if total <= max_bytes:
            break
        for reference in sorted(primaries, key=lambda ref: (-sizes[ref], ref)):
            path = runtime_path(paths[reference], data_dir, roots)
            try:
                with Image.open(path) as image:
                    if max(image.size) <= max_size:
                        continue
                    encoded = _encode_webp(image, max_size, THUMB_WEBP_QUALITY)
            except _IMAGE_ERRORS:
                continue
            if len(encoded) < sizes[reference]:
                atomic_write(path, encoded, data_dir, roots)
                total += len(encoded) - sizes[reference]
                sizes[reference] = len(encoded)
            if total <= max_bytes:
                break
    return surviving


def save_manual_cover(
    store: AtlasStore, entity_type: Literal["product", "cluster"], entity_id: str,
    source_bytes_or_path: bytes | str | Path, filename: str | None = None,
    expected_revision: str | None = None, temp_binding_path: str | None = None,
    *, local_ai: bool = False, dry_run: bool = False,
) -> ApplyResult:
    """Validate an upload and commit its original, encoded cover, and catalog edit."""
    if entity_type not in ("product", "cluster"):
        raise ValueError(f"Unknown cover entity type {entity_type!r}")
    if entity_type == "cluster" and store.load()[0].schema_version >= 2:
        raise ValueError("Legacy cluster cover upload is disabled in schema_version 2; upload to product/organizer ID")
    safe_id = validate_filename(entity_id).replace("~", "~~")
    if entity_type == "cluster":
        safe_id = f"cluster~{safe_id}"
    if isinstance(source_bytes_or_path, bytes):
        original = source_bytes_or_path
    else:
        source = Path(source_bytes_or_path)
        try:
            with source.open("rb") as handle:
                original = handle.read(COVER_UPLOAD_MAX_BYTES + 1)
        except OSError as exc:
            raise ValueError("Cannot read the uploaded image") from exc
        filename = filename or source.name
    if not original or len(original) > COVER_UPLOAD_MAX_BYTES:
        raise ValueError("Image upload must be between 1 byte and 20 MiB")

    try:
        with Image.open(BytesIO(original)) as image:
            _check_dimensions(image)
            image_format = image.format
            image.verify()
        with Image.open(BytesIO(original)) as image:
            encoded = _encode_webp(image, COVER_WEBP_MAX_SIZE, COVER_WEBP_QUALITY)
    except _IMAGE_ERRORS as exc:
        raise ValueError(f"Invalid cover image: {exc}") from exc
    if image_format is None:
        raise ValueError("Cannot identify cover image format")
    extension = Path(filename or "").suffix.casefold()
    if Image.registered_extensions().get(extension) != image_format:
        identifier = image_format.casefold()
        extension = _ORIGINAL_EXTENSIONS.get(identifier, f".{identifier}")

    relative = f"covers/{safe_id}.webp"
    patch = PatchDocument(actor="ai" if local_ai else "human", ops=[PatchOp(
        op="set_cover", entity_type=entity_type, entity_id=entity_id, cover=relative,
        temp_binding_path=temp_binding_path,
    )])
    upload = CoverUpload(validate_filename(f"{safe_id}{extension}"), original, encoded)
    return store.apply_patch(
        patch, expected_revision=expected_revision, cover_upload=upload,
        local_ai=local_ai, require_revision=local_ai, dry_run=dry_run,
    )
