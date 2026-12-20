"""Layer-1 pure serializable SPI contracts and closed artifact policies for `opendv.project`.

Intentionally excluded from `opendv.models.__init__` to respect the D16 token budget.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal

from pydantic import Field, model_validator

from opendv.models.diagnostics import StrictModel
from opendv.models.project import ActorKind, ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.sources import SourceSummary

ArtifactScope = Literal["project", "wave", "source", "run"]
ArtifactMutability = Literal["immutable", "mutable", "append_only"]
ExportPolicy = Literal["core_project_state", "full_demo", "never"]
SealedWavePolicy = Literal["freeze", "append_only"]
RunRecordKind = Literal[
    "run_state",
    "run_checkpoint",
    "attempt_snapshot",
    "cegar_result",
    "document_scan_pool",
]
LeaseKind = Literal["active_job_lease", "duckdb_write", "duckdb_export_read"]
WavePinRole = Literal[
    "ontology",
    "vault_ir",
    "evolution_lock",
    "horizon_assumption",
    "concept_memory",
    "project_glossary",
    "staged_candidate",
    "ontology_proposal",
    "vault_waiver",
    "ontology_waiver",
    "source_profile",
    "document_map",
    "source_attachment",
    "ocr_receipt",
    "modeling_decision",
    "conformance_snapshot",
    "mounted_contract",
]


class ArtifactKind(StrEnum):
    """Closed 25-member canonical durable `core.*` artifact kind enumeration."""

    ONTOLOGY = "core.ontology"
    VAULT_IR = "core.vault_ir"
    EVOLUTION_LOCK = "core.evolution_lock"
    HORIZON_ASSUMPTION = "core.horizon_assumption"
    CONCEPT_MEMORY = "core.concept_memory"
    STAGED_CANDIDATE = "core.staged_candidate"
    ONTOLOGY_PROPOSAL = "core.ontology_proposal"
    VAULT_WAIVER = "core.vault_waiver"
    ONTOLOGY_WAIVER = "core.ontology_waiver"
    SOURCE_PROFILE = "core.source_profile"
    DOCUMENT_MAP = "core.document_map"
    SOURCE_ATTACHMENT = "core.source_attachment"
    TARGET_MANIFEST = "core.target_manifest"
    TARGET_CONFIG = "core.target_config"
    AUDIT_LOG = "core.audit_log"
    GROUNDING_RECEIPT = "core.grounding_receipt"
    OCR_RECEIPT = "core.ocr_receipt"
    MCP_RECEIPT = "core.mcp_receipt"
    PROJECT_GLOSSARY = "core.project_glossary"
    CATALOG_DESCRIPTIONS = "core.catalog_descriptions"
    GLOSSARY_DRAFT = "core.glossary_draft"
    GLOSSARY_PATCH = "core.glossary_patch"
    MODELING_DECISION = "core.modeling_decision"
    CONFORMANCE_SNAPSHOT = "core.conformance_snapshot"
    MOUNTED_CONTRACT = "core.mounted_contract"

class ArtifactKindPolicy(StrictModel):
    """Static governance policy governing a single canonical ArtifactKind."""

    kind: ArtifactKind
    scope: ArtifactScope
    mutability: ArtifactMutability
    is_binary: bool = False
    export_policy: ExportPolicy = "core_project_state"
    sealed_wave_policy: SealedWavePolicy


ARTIFACT_KIND_POLICIES: Mapping[ArtifactKind, ArtifactKindPolicy] = MappingProxyType(
    {
        ArtifactKind.ONTOLOGY: ArtifactKindPolicy(
            kind=ArtifactKind.ONTOLOGY,
            scope="wave",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.VAULT_IR: ArtifactKindPolicy(
            kind=ArtifactKind.VAULT_IR,
            scope="wave",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.EVOLUTION_LOCK: ArtifactKindPolicy(
            kind=ArtifactKind.EVOLUTION_LOCK,
            scope="wave",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.HORIZON_ASSUMPTION: ArtifactKindPolicy(
            kind=ArtifactKind.HORIZON_ASSUMPTION,
            scope="wave",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.CONCEPT_MEMORY: ArtifactKindPolicy(
            kind=ArtifactKind.CONCEPT_MEMORY,
            scope="project",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.STAGED_CANDIDATE: ArtifactKindPolicy(
            kind=ArtifactKind.STAGED_CANDIDATE,
            scope="wave",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.ONTOLOGY_PROPOSAL: ArtifactKindPolicy(
            kind=ArtifactKind.ONTOLOGY_PROPOSAL,
            scope="wave",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.VAULT_WAIVER: ArtifactKindPolicy(
            kind=ArtifactKind.VAULT_WAIVER,
            scope="wave",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.ONTOLOGY_WAIVER: ArtifactKindPolicy(
            kind=ArtifactKind.ONTOLOGY_WAIVER,
            scope="wave",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.SOURCE_PROFILE: ArtifactKindPolicy(
            kind=ArtifactKind.SOURCE_PROFILE,
            scope="source",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.DOCUMENT_MAP: ArtifactKindPolicy(
            kind=ArtifactKind.DOCUMENT_MAP,
            scope="source",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.SOURCE_ATTACHMENT: ArtifactKindPolicy(
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            scope="source",
            mutability="immutable",
            is_binary=True,
            export_policy="full_demo",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.TARGET_MANIFEST: ArtifactKindPolicy(
            kind=ArtifactKind.TARGET_MANIFEST,
            scope="wave",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.TARGET_CONFIG: ArtifactKindPolicy(
            kind=ArtifactKind.TARGET_CONFIG,
            scope="project",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.AUDIT_LOG: ArtifactKindPolicy(
            kind=ArtifactKind.AUDIT_LOG,
            scope="project",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.GROUNDING_RECEIPT: ArtifactKindPolicy(
            kind=ArtifactKind.GROUNDING_RECEIPT,
            scope="wave",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.OCR_RECEIPT: ArtifactKindPolicy(
            kind=ArtifactKind.OCR_RECEIPT,
            scope="source",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.MCP_RECEIPT: ArtifactKindPolicy(
            kind=ArtifactKind.MCP_RECEIPT,
            scope="run",
            mutability="append_only",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.PROJECT_GLOSSARY: ArtifactKindPolicy(
            kind=ArtifactKind.PROJECT_GLOSSARY,
            scope="project",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.CATALOG_DESCRIPTIONS: ArtifactKindPolicy(
            kind=ArtifactKind.CATALOG_DESCRIPTIONS,
            scope="source",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.GLOSSARY_DRAFT: ArtifactKindPolicy(
            kind=ArtifactKind.GLOSSARY_DRAFT,
            scope="project",
            mutability="mutable",
            is_binary=False,
            export_policy="never",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.GLOSSARY_PATCH: ArtifactKindPolicy(
            kind=ArtifactKind.GLOSSARY_PATCH,
            scope="project",
            mutability="mutable",
            is_binary=False,
            export_policy="never",
            sealed_wave_policy="append_only",
        ),
        ArtifactKind.MODELING_DECISION: ArtifactKindPolicy(
            kind=ArtifactKind.MODELING_DECISION,
            scope="project",
            mutability="mutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.CONFORMANCE_SNAPSHOT: ArtifactKindPolicy(
            kind=ArtifactKind.CONFORMANCE_SNAPSHOT,
            scope="wave",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
        ArtifactKind.MOUNTED_CONTRACT: ArtifactKindPolicy(
            kind=ArtifactKind.MOUNTED_CONTRACT,
            scope="wave",
            mutability="immutable",
            is_binary=False,
            export_policy="core_project_state",
            sealed_wave_policy="freeze",
        ),
    }
)


class InputProvenance(StrictModel):
    """Exact input revision and settings provenance captured on `core.vault_ir` writes."""

    ontology_rev_id: str | None = None
    source_profile_rev_ids: dict[str, str] = Field(default_factory=dict)
    document_map_rev_ids: dict[str, str] = Field(default_factory=dict)
    approved_scan_pages_hashes: dict[str, str] = Field(default_factory=dict)
    ocr_receipt_rev_ids: list[str] = Field(default_factory=list)
    waiver_rev_ids: list[str] = Field(default_factory=list)
    horizon_assumption_rev_ids: list[str] = Field(default_factory=list)
    modeling_decision_rev_ids: list[str] = Field(default_factory=list)
    concept_memory_rev_id: str | None = None
    glossary_rev_id: str | None = None
    preferences_sha256: str
    settings_modeling_sha256: str
    conformance_registry_sha256: str | None = None
    mounted_contract_digests: dict[str, str] = Field(default_factory=dict)


class ArtifactEnvelope(StrictModel):
    """Persisted typed revision envelope in `artifacts`."""

    revision_id: str
    kind: ArtifactKind
    key: str
    wave_id: str | None = None
    run_id: str | None = None
    parent_rev_id: str | None = None
    content_sha256: str
    payload: dict[str, Any] | None = None
    input_provenance: InputProvenance | None = None
    attachment_ref: str | None = None
    metadata: RevisionMetadata
    is_active: bool = True
    created_at: str


class WaveRecord(StrictModel):
    """Explicit modeling wave row persisted in `waves`."""

    wave_id: str
    wave_number: int = Field(ge=1)
    status: Literal["OPEN", "SEALED"]
    certification_status: Literal["CERTIFIED_FAST", "CERTIFIED"] | None = None
    ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    evolution_lock_rev_id: str | None = None
    frozen_source_consent: dict[str, list[int]] | None = None
    sealed_at: str | None = None
    created_at: str
    updated_at: str


class ProjectView(StrictModel):
    """Zero-handle, immutable Layer-1 snapshot of project metadata, waves, and sources."""

    project_id: str
    domain_namespace: str
    settings_snapshot: ProjectSettingsSnapshot
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    lease_fence_epoch: int = Field(ge=0)
    waves: list[WaveRecord]
    sources: list[SourceSummary]
    created_at: str
    updated_at: str


class ProjectHeadUpdate(StrictModel):
    """Caller-editable project fields plus typed derived head pointers."""

    domain_namespace: str | None = None
    settings_snapshot: ProjectSettingsSnapshot | None = None
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    source_head_updates: dict[str, tuple[str | None, str | None]] = Field(default_factory=dict)


class WaveMutation(StrictModel):
    """Atomic wave insert or update mutation (using `model_fields_set` for nullables)."""

    action: Literal["insert", "update"]
    wave_id: str
    wave_number: int | None = None
    status: Literal["OPEN", "SEALED"] | None = None
    certification_status: Literal["CERTIFIED_FAST", "CERTIFIED"] | None = None
    ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    evolution_lock_rev_id: str | None = None
    frozen_source_consent: dict[str, list[int]] | None = None
    sealed_at: str | None = None


class SourceMutation(StrictModel):
    """Authoritative source registry and scan-consent mutation."""

    action: Literal["upsert", "update_consent", "delete"]
    source_id: str
    kind: str | None = None
    uri_or_filename: str | None = None
    binary_sha256: str | None = None
    connector_config: dict[str, Any] | None = None
    status: str | None = None
    table_count: int | None = Field(default=None, ge=0)
    page_count: int | None = Field(default=None, ge=0)
    tables_index: list[dict[str, Any]] | None = None
    approved_scan_pages: list[int] | None = None
    attached_at: str | None = None


class ArtifactWriteOp(StrictModel):
    """Single artifact write operation validated against `ARTIFACT_KIND_POLICIES`."""

    revision_id: str
    kind: ArtifactKind
    key: str
    wave_id: str | None = None
    run_id: str | None = None
    parent_rev_id: str | None = None
    content_sha256: str
    payload: dict[str, Any] | None = None
    input_provenance: InputProvenance | None = None
    attachment_bytes: bytes | None = None
    staged_attachment_path: str | None = None
    attachment_filename: str | None = None
    metadata: RevisionMetadata
    deactivate_prior_active: bool = True

    @model_validator(mode="after")
    def _validate_payload_vs_attachment(self) -> ArtifactWriteOp:
        policy = ARTIFACT_KIND_POLICIES[self.kind]
        if policy.is_binary:
            if self.payload is not None:
                raise ValueError(
                    f"Binary artifact kind '{self.kind}' must have payload=None."
                )
            if not self.attachment_filename or not self.attachment_filename.strip():
                raise ValueError(
                    f"Binary artifact kind '{self.kind}' requires a non-empty attachment_filename."
                )
            has_bytes = self.attachment_bytes is not None
            has_staged = self.staged_attachment_path is not None
            if has_bytes == has_staged:
                raise ValueError(
                    f"Binary artifact kind '{self.kind}' requires exactly one of "
                    "attachment_bytes or staged_attachment_path."
                )
            if self.staged_attachment_path is not None and not self.staged_attachment_path.strip():
                raise ValueError("staged_attachment_path must not be blank.")
        else:
            if self.payload is None:
                raise ValueError(
                    f"JSON artifact kind '{self.kind}' requires a non-None payload dict."
                )
            if (
                self.attachment_bytes is not None
                or self.staged_attachment_path is not None
                or self.attachment_filename is not None
            ):
                raise ValueError(
                    f"JSON artifact kind '{self.kind}' must not set attachment fields."
                )
        return self


class ArtifactDeleteOp(StrictModel):
    """Delete operation targeting a single unpinned artifact revision."""

    revision_id: str


class WavePinOp(StrictModel):
    """Wave pin operation binding a revision (and optional source_id) to a wave."""

    wave_id: str
    revision_id: str
    role: WavePinRole
    source_id: str | None = None


class ProjectChangeSet(StrictModel):
    """Atomic multi-record mutation batch with mandatory lease epoch fencing."""

    project_id: str
    required_lease_epoch: int = Field(ge=0)
    bump_lease_epoch: bool = False
    expected_revisions: dict[str, str | None] = Field(default_factory=dict)
    project_updates: ProjectHeadUpdate | None = None
    wave_mutations: list[WaveMutation] = Field(default_factory=list)
    source_mutations: list[SourceMutation] = Field(default_factory=list)
    artifact_writes: list[ArtifactWriteOp] = Field(default_factory=list)
    artifact_deletes: list[ArtifactDeleteOp] = Field(default_factory=list)
    pin_revisions: list[WavePinOp] = Field(default_factory=list)


class CommitResult(StrictModel):
    """Result returned by an atomic `commit_changeset` transaction."""

    project_id: str
    committed_revisions: list[str]
    auto_opened_wave_id: str | None = None
    sealed_wave_id: str | None = None
    lease_fence_epoch: int
    committed_at: str


class LeaseRecord(StrictModel):
    """Persisted volatile runtime lease row in `.runtime/runtime.sqlite`."""

    lease_key: str
    project_id: str
    lease_kind: LeaseKind
    target_id: str | None = None
    holder_run_id: str
    holder_pid: int
    process_start_ts: int
    host_id: str
    lease_epoch: int = Field(ge=0)
    harness_provider: str | None = None
    step: str | None = None
    heartbeat_at: str
    expires_at: str


class RunStateRecord(StrictModel):
    """Volatile run state/checkpoint/snapshot/CEGAR record in `runtime.sqlite`."""

    project_id: str
    run_id: str
    record_kind: RunRecordKind
    seq: int = Field(default=0, ge=0)
    attempt_id: str | None = None
    payload_json: str
    updated_at: str


class ArtifactPage(StrictModel):
    """Cursor-paginated page of ArtifactEnvelope rows."""

    items: list[ArtifactEnvelope]
    next_cursor: str | None = None
    total_count: int | None = None


class WaveDetailResp(StrictModel):
    """Wave metadata and its pinned revisions."""

    wave: WaveRecord
    pinned_revisions: list[WavePinOp] = Field(default_factory=list)


class WaveSealResp(StrictModel):
    """Response returned when an OPEN wave transitions to SEALED."""

    project_id: str
    wave_id: str
    sealed_at: str
    pinned_count: int = Field(ge=0)
    lease_fence_epoch: int = Field(ge=0)


class LeaseReleaseResp(StrictModel):
    """Response returned when a lease is force-released."""

    project_id: str
    lease_key: str
    released: bool
    audit_revision_id: str | None = None
    lease_fence_epoch: int = Field(ge=0)


class DegradedProjectEntry(StrictModel):
    """Diagnostic record for a corrupt or unreadable project directory."""

    project_id: str
    path: str
    reason: str
    detail: str


class StoreDiagnostics(StrictModel):
    """Project and runtime store health summary surfaced in `DoctorResponse`."""

    backend: str
    root_path: str
    total_projects: int = Field(ge=0)
    degraded_projects: list[DegradedProjectEntry] = Field(default_factory=list)
    active_leases: list[LeaseRecord] = Field(default_factory=list)
    leftover_trash_dirs: list[str] = Field(default_factory=list)
    leftover_staging_dirs: list[str] = Field(default_factory=list)
    leftover_backup_dirs: list[str] = Field(default_factory=list)
    obsolete_root_sqlite: bool = False


class ProjectVerifyReport(StrictModel):
    """Integrity, JCS digest, attachment, and wave-pin verification report."""

    project_id: str
    ok: bool
    integrity_ok: bool
    checked_revisions: int = Field(ge=0)
    checked_attachments: int = Field(ge=0)
    checked_pins: int = Field(ge=0)
    errors: list[str] = Field(default_factory=list)


__all__ = [
    "ARTIFACT_KIND_POLICIES",
    "ActorKind",
    "ArtifactDeleteOp",
    "ArtifactEnvelope",
    "ArtifactKind",
    "ArtifactKindPolicy",
    "ArtifactMutability",
    "ArtifactPage",
    "ArtifactScope",
    "ArtifactWriteOp",
    "CommitResult",
    "DegradedProjectEntry",
    "ExportPolicy",
    "InputProvenance",
    "LeaseKind",
    "LeaseRecord",
    "LeaseReleaseResp",
    "ProjectChangeSet",
    "ProjectHeadUpdate",
    "ProjectVerifyReport",
    "ProjectView",
    "RunRecordKind",
    "RunStateRecord",
    "SealedWavePolicy",
    "SourceMutation",
    "StoreDiagnostics",
    "WaveDetailResp",
    "WaveMutation",
    "WavePinOp",
    "WavePinRole",
    "WaveRecord",
    "WaveSealResp",
]
