"""Parse read-only scan paths and enforce the Atlas runtime write boundary."""

import os
import re
import tempfile
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISLNK


_ALIAS = re.compile(r"[a-z][a-z0-9_-]+")
_INVALID_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def read_scan_stat(path: Path) -> os.stat_result | None:
    """Inspect a scan entry without following links, or skip inaccessible entries."""
    try:
        info = path.lstat()
        if os.path.islink(path) or S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return None
        return info
    except OSError:
        return None


def validate_filename(name: str) -> str:
    """Return a single filename component that is safe on Windows and POSIX."""
    if (
        not name or "/" in name or _INVALID_NAME.search(name)
        or name.endswith((".", " ")) or PureWindowsPath(name).is_reserved()
    ):
        raise ValueError(f"Unsafe path component {name!r}")
    return name


def validate_relative_path(rel_path: str) -> str:
    """Require a forward-slash relative path with no traversal or drive prefix."""
    for component in rel_path.split("/"):
        validate_filename(component)
    return rel_path


def parse_alias_path(alias_path: str) -> tuple[str, str]:
    """Split an Atlas path into an alias and a safe relative path.

    Aliases use lowercase ASCII and at least two characters to distinguish them
    from drive letters. Directory names retain their original Unicode spelling.
    """
    alias, separator, relative = alias_path.partition(":")
    if not separator or not _ALIAS.fullmatch(alias):
        raise ValueError(f"Expected an alias-relative path, got {alias_path!r}")
    return alias, validate_relative_path(relative)


def resolve_alias_path(alias_path: str, roots: Mapping[str, str | Path]) -> Path:
    """Resolve an alias path within its real root, even through links or junctions.

    A directory may be unavailable or have been removed since the last scan.
    Resolution permits missing components and rejects resolved paths outside the
    root, including existing links that redirect into another tree.
    """
    alias, relative = parse_alias_path(alias_path)
    if alias not in roots:
        raise ValueError(f"Unknown path alias {alias!r}")
    try:
        root = Path(roots[alias]).resolve()
        target = (root / relative).resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve alias path {alias_path!r}") from exc
    if target == root or not target.is_relative_to(root):
        raise ValueError(f"Alias path escapes its root: {alias_path!r}")
    return target


def make_temp_product_id(alias: str, rel_path: str) -> str:
    """Build a reversible, single-component ID from an alias and relative path.

    Nested directories keep their full identity. The slash and literal percent
    are escaped so different directories with the same basename stay distinct.
    """
    parse_alias_path(f"{alias}:{rel_path}")
    # Escape double underscores in aliases to keep the separator unambiguous.
    encoded_alias = alias.replace("_", "%5F") if "__" in alias or alias.endswith("_") else alias
    encoded_path = rel_path.replace("%", "%25").replace("/", "%2F")
    return f"{encoded_alias}__{encoded_path}"


def make_binding_id(alias_path: str) -> str:
    """Keep a discovered binding's identity when its product is registered."""
    return "binding-" + sha256(alias_path.casefold().encode("utf-8")).hexdigest()[:24]


def temp_product_binding_path(product_id: str) -> str:
    """Recover the binding of a canonical temporary ID, or raise ValueError."""
    alias, separator, relative = product_id.partition("__")
    alias = alias.replace("%5F", "_")
    relative = relative.replace("%2F", "/").replace("%25", "%")
    if not separator or make_temp_product_id(alias, relative) != product_id:
        raise ValueError(f"Invalid temporary product ID {product_id!r}")
    return f"{alias}:{relative}"


def ensure_inside_data_dir(target: str | Path, data_dir: str | Path) -> Path:
    """Return a resolved write target strictly below the resolved data directory."""
    try:
        base = Path(data_dir).resolve()
        resolved = Path(target).resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve write target {target!s}") from exc
    if resolved == base or not resolved.is_relative_to(base):
        raise ValueError(f"Write target escapes ATLAS_DATA_DIR: {target!s}")
    return resolved


def ensure_outside_roots(target: Path, roots: Mapping[str, Path]) -> None:
    """Reject runtime writes within any configured read-only scan root."""
    for alias, root in roots.items():
        if target.is_relative_to(root.resolve()):
            raise ValueError(f"Write target is inside scan root {alias!r}: {target}")


def runtime_path(target: Path, data_dir: Path, roots: Mapping[str, Path]) -> Path:
    """Check a runtime path and reject redirects within the data directory too."""
    resolved = ensure_inside_data_dir(target, data_dir)
    ensure_outside_roots(resolved, roots)
    for component in (target, *target.parents):
        if component == data_dir:
            break
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if component.is_symlink() or (
            getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Runtime path contains a link or reparse point: {component}")
    return resolved


def atomic_write(target: Path, contents: bytes, data_dir: Path, roots: Mapping[str, Path]) -> None:
    """Flush a guarded sibling temporary file and replace the target atomically."""
    target = runtime_path(target, data_dir, roots)
    parent = target.parent
    if parent != data_dir:
        runtime_path(parent, data_dir, roots)
    else:
        ensure_outside_roots(parent, roots)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=parent, prefix=".atlas-", delete=False) as handle:
            temporary = Path(handle.name)
            runtime_path(temporary, data_dir, roots)
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(
            runtime_path(temporary, data_dir, roots), runtime_path(target, data_dir, roots)
        )
        temporary = None
    finally:
        if temporary is not None:
            runtime_path(temporary, data_dir, roots).unlink(missing_ok=True)
