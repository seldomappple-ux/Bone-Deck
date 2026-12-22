"""Validated configuration, scan results, and mutation records for Atlas."""

from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator, model_validator

from .constants import BindingRole, ProductStatus, RelationType


type NonemptyText = Annotated[str, StringConstraints(min_length=1)]
type ProjectFact = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]
type PatchAction = Literal[
    "create_desktop", "rename_desktop", "delete_desktop", "add_to_desktop", "remove_from_desktop",
    "add_member", "remove_member", "reorder_members",
    "add_domain", "delete_domain", "assign_domain", "unassign_domain",
    "add_partner", "delete_partner", "assign_partner", "unassign_partner",
    "rename_category", "pin_category_member", "hide_category_member", "clear_category_exception",
    "attach_category_organizer",
    "propose_relation_candidate", "dismiss_relation_candidate", "accept_relation_candidate",
    "exclude_relation", "clear_relation_exclusion",
    "remember_fact", "forget_fact", "upsert_cluster", "delete_cluster", "upsert_product", "update_product",
    "delete_product", "add_binding", "remove_binding", "add_relation",
    "upsert_view", "delete_view", "set_layout", "clear_layout", "move_product",
    "check_dependency", "add_tags", "admit_product", "remove_relation", "ignore_path", "unignore_path", "set_note", "set_cover",
]
type CategoryKind = Literal["domain", "partner"]
type BindingPurpose = Literal["work", "dedicated_assets", "shared_assets", "reference", "delivery"]
type CandidateRelationType = RelationType | Literal["same_subject", "same_project", "same_partner"]


class AtlasModel(BaseModel):
    """Reject unknown fields to surface misspelled configuration and patch keys."""

    model_config = ConfigDict(extra="forbid")


class Payment(AtlasModel):
    """Outstanding entries are current balances, not invoice totals."""
    id: NonemptyText | None = None
    kind: Literal["received", "paid", "receivable", "payable"]
    amount_minor: int = Field(strict=True, gt=0, le=9007199254740991)
    currency: str = Field(default="CNY", pattern="^[A-Z]{3}$")
    party: NonemptyText
    memo: str | None = None


class WorkInfo(AtlasModel):
    progress: int | None = Field(default=None, ge=0, le=100)
    next_step: str | None = None
    local_only: bool = False
    allow_ai: bool | None = None
    allow_publish: bool | None = None

    @property
    def ai_allowed(self) -> bool:
        return not self.local_only if self.allow_ai is None else self.allow_ai

    @property
    def publish_allowed(self) -> bool:
        return not self.local_only if self.allow_publish is None else self.allow_publish

    summary: str | None = None
    version: str | None = None
    payments: list[Payment] = Field(default_factory=list)
    domains: list[NonemptyText] = Field(default_factory=list)
    # None means never explicitly edited (compatible fallback to legacy client/organization).
    # An explicit [] means cleared by the user and must never fall back to legacy fields.
    partners: list[NonemptyText] | None = None
    tags: list[NonemptyText] = Field(default_factory=list)
    client: str | None = None
    organization: str | None = None
    project: str | None = None
    subject: str | None = None
    participation: str | None = None
    worked_at: datetime | None = None

    @field_validator("worked_at")
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("worked_at requires a timezone")
        return value


type Group = Literal["none", "cluster", "domain", "partner", "client", "organization", "month", "tag"]
type Sort = Literal["manual", "updated", "worked", "name"]


class Query(AtlasModel):
    q: str = ""
    cluster_id: str | None = None
    parent_id: str | None = None
    related_to: str | None = None
    uses: str | None = None
    unchecked: bool = False
    domain: str | None = None
    partner: str | None = None
    tag: str | None = None
    client: str | None = None
    organization: str | None = None
    project: str | None = None
    subject: str | None = None
    participation: str | None = None
    status: ProductStatus | None = None
    unfinished: bool = False
    since: date | None = None
    until: date | None = None
    payment: Literal["received", "paid", "receivable", "payable"] | None = None
    party: str | None = None
    group_by: Group = "none"
    sort: Sort = "manual"
    descending: bool = True
    candidates: bool = False

    @model_validator(mode="after")
    def valid_filters(self):
        if self.unchecked and not self.uses:
            raise ValueError("unchecked requires uses")
        if self.since and self.until and self.since > self.until:
            raise ValueError("Invalid time range")
        return self


class View(AtlasModel):
    # None denotes an ordinary saved query. An empty desktop has an explicit empty list.
    desktop_ids: list[NonemptyText] | None = None
    id: NonemptyText
    name: NonemptyText
    query: Query = Field(default_factory=Query)
    sections: dict[str, Query] = Field(default_factory=dict)


class Layout(AtlasModel):
    view_id: NonemptyText | None = None
    space_id: NonemptyText | None = None
    entity_type: Literal["product", "cluster"] = "product"
    entity_id: NonemptyText | None = None
    product_id: NonemptyText | None = None
    section: str = ""
    pinned: bool = False
    order: int = 0
    x: int | None = Field(default=None, ge=0)
    y: int | None = Field(default=None, ge=0)
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def valid_layout_target(self):
        v2 = self.space_id is not None or self.product_id is not None
        v1 = self.view_id is not None or self.entity_id is not None
        if v2 and v1:
            raise ValueError("Layout cannot mix v1 (view_id/entity_id) and v2 (space_id/product_id) keys")
        if v2:
            if not self.space_id or not self.product_id:
                raise ValueError("v2 Layout requires both space_id and product_id")
        else:
            if not self.view_id or not self.entity_id:
                raise ValueError("v1 Layout requires both view_id and entity_id")
        return self


class Cluster(WorkInfo):
    """An ordered group of products with optional local cover artwork."""

    id: NonemptyText
    name: NonemptyText
    order: int = 0
    status: ProductStatus | None = None
    note: str | None = None
    parent_id: str | None = None
    entry_binding_id: str | None = None
    cover_version: str | None = None
    cover: str | None = None


class Binding(AtlasModel):
    """A stable reference to a read-only scan directory, its legacy role, and optional purpose."""

    binding_id: NonemptyText
    path: NonemptyText
    role: BindingRole = BindingRole.MISC
    purpose: BindingPurpose | None = None


class CategoryRule(AtlasModel):
    """Sparse display exceptions and optional organizer record for one domain or partner."""

    kind: CategoryKind
    name: NonemptyText
    pin: list[NonemptyText] = Field(default_factory=list)
    hide: list[NonemptyText] = Field(default_factory=list)
    organizer_id: NonemptyText | None = None

    @model_validator(mode="after")
    def disjoint_pin_hide(self):
        if len(set(self.pin)) != len(self.pin):
            raise ValueError(f"Duplicate pinned member in {self.kind}:{self.name}")
        if len(set(self.hide)) != len(self.hide):
            raise ValueError(f"Duplicate hidden member in {self.kind}:{self.name}")
        overlap = set(self.pin) & set(self.hide)
        if overlap:
            raise ValueError(f"Member cannot be both pinned and hidden in {self.kind}:{self.name}: {sorted(overlap)}")
        return self


class Product(WorkInfo):
    """A catalog entry whose stable ID owns its note and cover files."""

    id: NonemptyText
    name: NonemptyText
    role: Literal["work", "organizer"] = "work"
    member_ids: list[NonemptyText] = Field(default_factory=list)
    domains_cleared: bool = False
    cluster_id: str | None = None
    status: ProductStatus | None = None
    background: list[ProjectFact] = Field(default_factory=list)
    cover_version: str | None = None
    owner: NonemptyText | None = None
    ai_summary: str | None = None
    display_parent_id: str | None = None
    hidden: bool = False
    cover: str | None = None
    bindings: list[Binding] = Field(default_factory=list)


class Relation(AtlasModel):
    """An edge between two product IDs, directed except for companion links."""

    source_id: NonemptyText
    target_id: NonemptyText
    type: RelationType
    checked_version: NonemptyText | None = None
    source_kind: Literal["user", "ai_confirmed"] | None = None
    note: str | None = None

    @model_validator(mode="after")
    def dependency_only(self):
        if self.checked_version is not None and self.type != RelationType.USES:
            raise ValueError("Only uses relations track a checked version")
        return self


class RelationCandidate(AtlasModel):
    """An unconfirmed suggested relation kept strictly separate from formal facts."""

    id: NonemptyText
    source_id: NonemptyText
    target_id: NonemptyText
    relation_type: CandidateRelationType
    direction: Literal["source_to_target", "bidirectional"] = "source_to_target"
    origin: Literal["ai_discovery", "ai_inference", "user_statement"] = "ai_discovery"
    evidence: list[NonemptyText] = Field(default_factory=list)
    reason: NonemptyText
    uncertainties: list[NonemptyText] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "low"
    evidence_signature: NonemptyText | None = None
    suggested_value: NonemptyText | None = None


class RelationExclusion(AtlasModel):
    """A persisted rejection/correction decision preventing repeat suggestions for the same evidence."""

    source_id: NonemptyText
    target_id: NonemptyText
    relation_type: CandidateRelationType
    reason: str | None = None
    evidence_signature: str | None = None


class SyncConfig(AtlasModel):
    """Settings for building the public bundle and optionally deploying over SSH."""

    host: str | None = None
    user: str | None = None
    port: int = Field(default=22, ge=1, le=65535)
    remote_dir: str | None = None
    ssh_key: Path | None = None
    strict_host_key_checking: Literal["yes", "no", "accept-new"] = "yes"

    @field_validator("strict_host_key_checking", mode="before")
    @classmethod
    def normalize_host_key_checking(cls, value: object) -> object:
        if isinstance(value, bool):
            return "yes" if value else "no"
        return value


class AtlasConfig(AtlasModel):
    """Human-maintained catalog with optional machine-specific root overrides."""

    schema_version: Literal[1, 2] = 1
    clusters: list[Cluster] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    relation_candidates: list[RelationCandidate] = Field(default_factory=list)
    relation_exclusions: list[RelationExclusion] = Field(default_factory=list)
    domain_names: list[NonemptyText] = Field(default_factory=list)
    partner_names: list[NonemptyText] = Field(default_factory=list)
    category_rules: list[CategoryRule] = Field(default_factory=list)
    views: list[View] = Field(default_factory=list)
    layouts: list[Layout] = Field(default_factory=list)
    ignored_paths: list[str] = Field(default_factory=list)
    roots: dict[str, Path] = Field(default_factory=dict)
    sync: SyncConfig | None = None


class DateRecord(AtlasModel):
    """A date or timestamp with the source and optional path it came from."""

    date: datetime | str
    source: str
    path: str | None = None


class RecentFile(AtlasModel):
    """A recently changed file located relative to its directory binding."""

    role: BindingRole
    binding_id: str
    rel_path: str
    mtime: datetime
    size: int = Field(ge=0)


class MemoryDoc(AtlasModel):
    """Extracted progress and context from one document or subsystem."""

    source_path: str
    updated_at: datetime | None = None
    summary: str | None = None
    stage: str | None = None
    blocker: str | None = None
    next: str | None = None
    excerpt: str | None = None
    is_subsystem: bool = False
    scope: str | None = None


class ProductSnapshot(Product):
    """A registered or temporary product enriched with read-only scan results."""

    unassigned: bool = False
    note_revision: str | None = None
    disk_bytes: int | None = None
    binding_disk_bytes: dict[str, int] = Field(default_factory=dict)
    binding_resolved_paths: dict[str, str] = Field(default_factory=dict)
    activity_days: dict[str, int] = Field(default_factory=dict)
    earliest_record: DateRecord | None = None
    latest_activity: DateRecord | None = None
    latest_progress: DateRecord | None = None
    recent_files: list[RecentFile] = Field(default_factory=list)
    memory_docs: list[MemoryDoc] = Field(default_factory=list)
    file_type_pills: list[str] = Field(default_factory=list)
    project_markers: list[str] = Field(default_factory=list)
    thumbs: list[str] = Field(default_factory=list)
    note: str | None = None


class TimelineMonth(AtlasModel):
    """Products with at least one dated record in a calendar month."""

    month: str
    active_product_ids: list[str]
    count: int = Field(ge=0)


class Snapshot(AtlasModel):
    """A serializable catalog snapshot and its source configuration revision."""

    schema_version: Literal[1, 2] = 1
    generated_at: datetime | None = None
    revision: str | None = None
    clusters: list[Cluster] = Field(default_factory=list)
    products: list[ProductSnapshot] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    relation_candidates: list[RelationCandidate] = Field(default_factory=list)
    relation_exclusions: list[RelationExclusion] = Field(default_factory=list)
    scan_policy: str | None = None
    domain_names: list[NonemptyText] = Field(default_factory=list)
    partner_names: list[NonemptyText] = Field(default_factory=list)
    category_rules: list[CategoryRule] = Field(default_factory=list)
    views: list[View] = Field(default_factory=list)
    layouts: list[Layout] = Field(default_factory=list)
    timeline: dict[str, TimelineMonth] = Field(default_factory=dict)


class ProductUpdate(WorkInfo):
    """Editable product fields. Omitted keys leave their current values intact."""

    owner: NonemptyText | None = None
    ai_summary: str | None = None
    name: NonemptyText | None = None
    role: Literal["work", "organizer"] | None = None
    status: ProductStatus | None = None
    display_parent_id: str | None = None
    hidden: bool = False
    cluster_id: str | None = None
    cover: str | None = None


class PatchOp(AtlasModel):
    """One catalog operation in its JSON or Python form.

    Upserts carry ``cluster`` or ``product``. Product edits carry ``product_id``
    with ``changes``, ``binding``, ``binding_id``, ``note``, or ``cover`` as
    required by the action. Relations carry ``relation`` and ignore operations
    carry ``path``. A cluster cover uses ``entity_type="cluster"`` and
    ``cluster_id`` (or ``entity_id``). Temporary products may supply their
    initial binding explicitly via ``temp_binding_path``. Relation endpoints
    can use ``source_temp_binding_path`` and ``target_temp_binding_path``.
    """

    op: PatchAction
    fact: ProjectFact | None = None
    previous_fact: ProjectFact | None = None
    name: NonemptyText | None = None
    new_name: NonemptyText | None = None
    category_kind: CategoryKind | None = None
    product_ids: list[NonemptyText] = Field(default_factory=list)
    view: View | None = None
    view_id: str | None = None
    layout: Layout | None = None
    tags: list[NonemptyText] | None = None
    expected_note_revision: str | None = None
    cluster_id: str | None = None
    container_id: str | None = None
    index: int | None = Field(default=None, ge=0)
    product_id: str | None = None
    cluster: Cluster | None = None
    product: Product | None = None
    changes: dict[str, JsonValue] | None = None
    binding: Binding | None = None
    binding_id: str | None = None
    relation: Relation | None = None
    candidate: RelationCandidate | None = None
    candidate_id: NonemptyText | None = None
    exclusion: RelationExclusion | None = None
    path: str | None = None
    note: str | None = None
    cover: str | None = None
    entity_type: Literal["cluster", "product"] | None = None
    entity_id: str | None = None
    temp_binding_path: str | None = None
    source_temp_binding_path: str | None = None
    target_temp_binding_path: str | None = None
    reason: str | None = None


class PatchDocument(AtlasModel):
    """An ordered batch of operations that is validated and committed together."""

    actor: Literal["human", "ai"] = "human"
    ops: list[PatchOp]
    description: str | None = None

    def require_note_versions(self) -> None:
        """An omitted client token can create a note but never replace one."""
        for op in self.ops:
            if op.op == "set_note" and op.expected_note_revision is None:
                op.expected_note_revision = "missing"


class ApplyResult(AtlasModel):
    """A patch or undo outcome with a summary and current or proposed revision."""

    revision: str
    note_revisions: dict[str, str] = Field(default_factory=dict)
    diff_summary: list[str] = Field(default_factory=list)
    undo_id: str | None = None
    dry_run: bool = False


class UndoChange(AtlasModel):
    """Before and after values of a field or member of a keyed collection."""

    path: tuple[str, ...]
    before: JsonValue = None
    after: JsonValue = None
    before_exists: bool
    after_exists: bool
    index: int | None = None


class UndoEntry(AtlasModel):
    """Durable inverse operations for one successful write batch."""

    undo_id: str
    timestamp: datetime
    description: str
    cover_files: dict[str, tuple[str | None, str]] = Field(default_factory=dict)
    inverse_ops: list[UndoChange]
    undone_at: datetime | None = None


class ValidationReport(AtlasModel):
    """A collection of configuration errors suitable for CLI or API display."""

    valid: bool = True
    errors: list[str] = Field(default_factory=list)

    def raise_for_errors(self) -> None:
        """Raise one ValueError containing all reported issues."""
        if self.errors:
            raise ValueError("Invalid Atlas configuration:\n- " + "\n- ".join(self.errors))


type TaskKind = Literal["scan", "sync"]


class TaskState(AtlasModel):
    """Persisted progress for a scan or sync task shared by local clients."""

    task_id: str | None = None
    kind: TaskKind | None = None
    status: Literal["idle", "queued", "running", "succeeded", "failed"] = "idle"
    pid: int | None = None
    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    progress: float | None = Field(default=None, ge=0, le=1)
    message: str | None = None
    result: JsonValue = None
    error: str | None = None

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, value: object) -> object:
        return "succeeded" if value == "completed" else value
