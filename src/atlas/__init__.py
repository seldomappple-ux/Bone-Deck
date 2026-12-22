"""Public entry points for the Project Atlas catalog backend."""

from .constants import BindingRole, ProductStatus, RelationType
from .guide import write_agent_guide
from .models import (
    ApplyResult, AtlasConfig, Binding, Cluster, DateRecord, MemoryDoc, PatchDocument,
    PatchOp, Product, ProductSnapshot, RecentFile, Relation, Snapshot, SyncConfig,
    TaskState, UndoEntry, ValidationReport,
)
from .paths import ensure_inside_data_dir, make_temp_product_id, parse_alias_path, resolve_alias_path
from .store import AtlasStore, ConflictError, validate_config

__version__ = "0.1.0"

__all__ = [
    "ApplyResult", "AtlasConfig", "AtlasStore", "Binding", "BindingRole", "Cluster",
    "ConflictError", "DateRecord", "MemoryDoc", "PatchDocument", "PatchOp", "Product",
    "ProductSnapshot", "ProductStatus", "RecentFile", "Relation", "RelationType",
    "Snapshot", "SyncConfig", "TaskState", "UndoEntry", "ValidationReport", "__version__",
    "ensure_inside_data_dir", "make_temp_product_id", "parse_alias_path", "resolve_alias_path",
    "validate_config", "write_agent_guide",
]
