"""Wire DTOs for System, Secrets, Agents, Seeds, Sources, and Steps 4-5 Discovery."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from opendv.models._wire_dtos_discovery_req import (
    AgentPackDetail as AgentPackDetail,
)
from opendv.models._wire_dtos_discovery_req import (
    AgentPackSummary as AgentPackSummary,
)
from opendv.models._wire_dtos_discovery_req import (
    ConceptMemoryUpdate as ConceptMemoryUpdate,
)
from opendv.models._wire_dtos_discovery_req import (
    HealthResp as HealthResp,
)
from opendv.models._wire_dtos_discovery_req import (
    HoldAck as HoldAck,
)
from opendv.models._wire_dtos_discovery_req import (
    HoldAnswersReq as HoldAnswersReq,
)
from opendv.models._wire_dtos_discovery_req import (
    OntologyConstructReq as OntologyConstructReq,
)
from opendv.models._wire_dtos_discovery_req import (
    ProjectImportPathReq as ProjectImportPathReq,
)
from opendv.models._wire_dtos_discovery_req import (
    ProjectInitReq as ProjectInitReq,
)
from opendv.models._wire_dtos_discovery_req import (
    RunControlReq as RunControlReq,
)
from opendv.models._wire_dtos_discovery_req import (
    RunStateResp as RunStateResp,
)
from opendv.models._wire_dtos_discovery_req import (
    RunStatus as RunStatus,
)
from opendv.models._wire_dtos_discovery_req import (
    ScanApprovalReq as ScanApprovalReq,
)
from opendv.models._wire_dtos_discovery_req import (
    SecretSummary as SecretSummary,
)
from opendv.models._wire_dtos_discovery_req import (
    SecretWriteReq as SecretWriteReq,
)
from opendv.models._wire_dtos_discovery_req import (
    SourceAttachReq as SourceAttachReq,
)
from opendv.models._wire_dtos_discovery_req import (
    SourceInspectReq as SourceInspectReq,
)
from opendv.models._wire_dtos_discovery_req import (
    SourceReattachReq as SourceReattachReq,
)
from opendv.models._wire_dtos_discovery_req import (
    StarterPackPreview as StarterPackPreview,
)
from opendv.models._wire_dtos_discovery_req import (
    StarterPackSummary as StarterPackSummary,
)
from opendv.models._wire_dtos_discovery_req import (
    WorkspaceSeedSummary as WorkspaceSeedSummary,
)
from opendv.models.diagnostics import (
    ClarificationQuestion,
    DocumentCitationRef,
    StrictModel,
    VerifierDiagnostic,
)
from opendv.models.grounding import GroundingPolicy, GroundingRequest
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.ontology import ColumnExclusionSpec, GraphAOntology
from opendv.models.ontology_deltas import GroundingWaiverMixin, OntologyDelta
from opendv.models.project import (
    EvolutionLockSpec,
    OntologyProposalSpec,
    OntologyWaiverSpec,
    StagedCandidateSpec,
)


class ScoutDigest(StrictModel):
    """Structured digest returned by isolated Step 4 scouts."""

    scout_kind: Literal["table_cluster", "page_range"]
    target_id: str
    candidate_concepts: list[str] = Field(default_factory=list)
    key_columns: list[str] = Field(default_factory=list)
    citations: list[DocumentCitationRef] = Field(default_factory=list)
    mcp_receipt_ids: list[str] = Field(default_factory=list)
    pii_columns: list[str] = Field(default_factory=list)


class ImageOcrResult(StrictModel):
    """Result returned by scout view_page_image tool."""

    redacted_png_b64: str | None = None
    ocr_text: str
    ocr_box_count: int = Field(ge=0)
    receipt_id: str | None = None
    redaction_applied: bool


class ExternalMcpToolResult(StrictModel):
    """Masked result returned by ExternalMcpGateway."""

    receipt_id: str
    content_sha256: str
    masked_excerpt: str


class ConceptSummary(StrictModel):
    """Compact concept search result across committed, staged, memory, and seed layers."""

    concept_uri: str
    concept_name: str
    source_layer: Literal["committed_graph_a", "in_run", "concept_memory", "workspace_seed"]
    locked_in_vault: bool


class FiboQueryReq(StrictModel):
    """Query payload for Ask FIBO BM25 search."""

    query: str = Field(min_length=1)
    domain_namespace: str | None = None
    top_k: int = Field(default=10, ge=1, le=50)


class FiboMatchSpec(StrictModel):
    """Single BM25 FIBO match with quantized Decimal string scores."""

    concept_uri: str
    label: str
    parent_uri: str | None = None
    normalized_score: str
    raw_bm25: str
    suggested_path: Literal["PATH_A1", "PATH_A2"]
    definition: str


class FiboQueryResp(StrictModel):
    """Response payload for Ask FIBO BM25 search."""

    matches: list[FiboMatchSpec]


class CitationResolveReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/ontology/citations/resolve."""

    doc_id: str
    page_number: int = Field(ge=1)
    verbatim_quote: str = Field(min_length=1)
    occurrence: int = Field(default=1, ge=1)
    content_sha256: str | None = None
    block_id: str | None = None
    allow_newline_snap: bool = False


class CitationSpanResp(StrictModel):
    """Resolved span offsets inside normalized page text or OCR receipt."""

    char_start: int | None = None
    char_end: int | None = None
    matched: bool
    resolved_sha256: str | None = None
    source_kind: Literal["canonical_text", "ocr_receipt", "absent"]


class ClientAdditiveOp(StrictModel):
    """Wrapper for a single OntologyDelta proposed via Coordinator MCP."""

    op: OntologyDelta


class DeltaStageResp(StrictModel):
    """Response for Coordinator propose_ontology_delta tool."""

    staged_count: int = Field(ge=0)
    candidate_ids: list[str]
    diagnostics: list[VerifierDiagnostic]


class OntologyValidateReq(StrictModel):
    """Validation payload for Step 5 Mode 3/4 (XOR yaml_text vs operations)."""

    yaml_text: str | None = None
    operations: list[OntologyDelta] | None = None
    base_revision_id: str | None = None
    confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_xor(self) -> OntologyValidateReq:
        if (self.yaml_text is None) == (self.operations is None):
            raise ValueError("Exactly one of yaml_text or operations must be provided")
        return self


class ValidationBumpSpec(StrictModel):
    """Proposed SemVer bump computed during ontology validation."""

    current_version: str
    next_version: str
    bump_kind: Literal["NONE", "PATCH", "MINOR", "MAJOR"]
    breaking_reasons: list[str] = Field(default_factory=list)


class OntologyValidationResp(StrictModel):
    """Server validation result for Graph A YAML or delta operations."""

    valid: bool
    diagnostics: list[VerifierDiagnostic]
    proposed_bump: ValidationBumpSpec


class OntologyCommitReq(GroundingWaiverMixin):
    """OCC-protected ontology commit request."""

    yaml_text: str | None = None
    operations: list[OntologyDelta] | None = None
    base_revision_id: str
    rationale: str
    waive_quarantine: bool = False
    ont_ap_waivers: list[OntologyWaiverSpec] = Field(default_factory=list)
    grounding_waiver: GroundingWaiverMixin | None = None
    committed_proposal_ids: list[str] = Field(default_factory=list)
    dismissed_proposal_ids: list[str] = Field(default_factory=list)
    wave_id: str | None = None
    confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_commit_req(self) -> OntologyCommitReq:
        if (self.yaml_text is None) == (self.operations is None):
            raise ValueError("Exactly one of yaml_text or operations must be provided")
        if self.waive_quarantine and len(self.rationale.strip()) < 20:
            raise ValueError(
                "waive_quarantine=True requires rationale of at least 20 non-whitespace chars"
            )
        return self


class OntologyRevisionResp(StrictModel):
    """Committed Graph A revision receipt."""

    revision_id: str
    ontology_version: str
    content_sha256: str
    updated_at: str


class OntologyBundleResp(StrictModel):
    """Complete Step 5 ontology hydration bundle."""

    ontology: GraphAOntology
    staged_candidates: list[StagedCandidateSpec] = Field(default_factory=list)
    ontology_proposals: list[OntologyProposalSpec] = Field(default_factory=list)
    evolution_locks: EvolutionLockSpec | None = None


class HttpOntologyGroundReq(StrictModel):
    """HTTP-edge grounding request enforcing <= 50 tables and <= 500 columns."""

    request: GroundingRequest | None = None
    doc_paths: list[str] = Field(default_factory=list, max_length=20)
    project_id: str | None = None
    knowledge_source: Literal["fibo", "glossary", "auto"] = "auto"
    fibo_pack: str | None = None
    reference_pack: str | None = None
    glossary_path: str | None = None
    policy: GroundingPolicy | None = None
    approved_scan_pages: dict[str, list[int]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_http_ground_req(self) -> HttpOntologyGroundReq:
        for idx, doc_path in enumerate(self.doc_paths):
            if not doc_path.strip():
                raise ValueError(f"doc_paths[{idx}] must be non-blank")
        if self.project_id is not None:
            if not self.project_id.strip():
                raise ValueError("project_id must be non-blank when provided")
            if self.request is not None or self.doc_paths:
                raise ValueError("project_id cannot be combined with request or doc_paths")
        elif self.request is None and not self.doc_paths:
            raise ValueError("Must specify project_id, request, or doc_paths")
        has_glossary = self.glossary_path is not None
        non_blank_glossary = has_glossary and bool((self.glossary_path or "").strip())
        if has_glossary and not non_blank_glossary:
            raise ValueError("glossary_path must be non-blank when provided")
        if non_blank_glossary and "knowledge_source" not in self.model_fields_set:
            self.knowledge_source = "glossary"
        if (
            self.knowledge_source == "glossary"
            and self.project_id is None
            and not non_blank_glossary
        ):
            raise ValueError("glossary_path must be non-blank when knowledge_source == 'glossary'")
        if self.knowledge_source == "fibo" and has_glossary:
            raise ValueError("glossary_path must be None when knowledge_source == 'fibo'")
        if (
            self.knowledge_source == "glossary"
            and self.request is not None
            and self.glossary_path is None
        ):
            raise ValueError(
                "glossary_path must be non-blank when knowledge_source == 'glossary' "
                "and request is provided"
            )
        if self.reference_pack is not None and not self.reference_pack.strip():
            raise ValueError("reference_pack must be non-blank when provided")
        if self.knowledge_source == "glossary" and self.reference_pack is not None:
            raise ValueError("reference_pack must be None when knowledge_source == 'glossary'")
        if sum(
            x is not None for x in (self.fibo_pack, self.reference_pack, self.glossary_path)
        ) > 1:
            raise ValueError("Specify at most one of fibo_pack, reference_pack, or glossary_path")
        if self.request is not None:
            if len(self.request.tables) > 50:
                raise ValueError(
                    f"HTTP grounding request tables ({len(self.request.tables)}) exceeds limit 50"
                )
            total_cols = sum(len(t.columns) for t in self.request.tables)
            if total_cols > 500:
                raise ValueError(
                    f"HTTP grounding request total columns ({total_cols}) exceeds limit 500"
                )
            if self.policy is not None:
                if "policy" in self.request.model_fields_set and self.policy != self.request.policy:
                    raise ValueError(
                        "Conflicting policy specified on HttpOntologyGroundReq and request.policy"
                    )
                self.request = self.request.model_copy(update={"policy": self.policy})
        return self


class GlossaryBootstrapReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/ontology/glossary/bootstrap."""

    mode: Literal["cold_start", "additive_patch"] = "cold_start"


class GlossaryApproveReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/ontology/glossary/approve."""

    draft_yaml: str | None = None
    approve_patch: bool = False
    expected_draft_sha256: str = Field(min_length=64, max_length=64)
    approved_by: str = Field(min_length=1)

    @field_validator("approved_by")
    @classmethod
    def _validate_approved_by(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("approved_by must be non-blank")
        return value


class GlossaryApproveResp(StrictModel):
    """Response payload for glossary approval, optionally carrying async resumed run_id."""

    pinned_revision: PinnedGlossaryRevision
    resumed_run_id: str | None = None


class GlossaryRejectReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/ontology/glossary/reject."""

    expected_draft_sha256: str = Field(min_length=64, max_length=64)
    feedback: str = Field(min_length=5, max_length=2000)

    @field_validator("feedback")
    @classmethod
    def _validate_feedback(cls, value: str) -> str:
        if len(value.strip()) < 5:
            raise ValueError("feedback must contain at least 5 non-whitespace characters")
        return value


class GlossaryConfirmReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/ontology/glossary/confirm."""

    expected_glossary_sha256: str = Field(min_length=64, max_length=64)
    confirmed_by: str = Field(min_length=1)

    @field_validator("confirmed_by")
    @classmethod
    def _validate_confirmed_by(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("confirmed_by must be non-blank")
        return value


__all__ = [
    "AgentPackDetail",
    "AgentPackSummary",
    "CitationResolveReq",
    "CitationSpanResp",
    "ClarificationQuestion",
    "ClientAdditiveOp",
    "ConceptMemoryUpdate",
    "ConceptSummary",
    "DeltaStageResp",
    "ExternalMcpToolResult",
    "FiboMatchSpec",
    "FiboQueryReq",
    "FiboQueryResp",
    "GlossaryApproveReq",
    "GlossaryApproveResp",
    "GlossaryBootstrapReq",
    "GlossaryConfirmReq",
    "GlossaryRejectReq",
    "HealthResp",
    "HoldAck",
    "HoldAnswersReq",
    "HttpOntologyGroundReq",
    "ImageOcrResult",
    "OntologyBundleResp",
    "OntologyCommitReq",
    "OntologyConstructReq",
    "OntologyRevisionResp",
    "OntologyValidateReq",
    "OntologyValidationResp",
    "ProjectImportPathReq",
    "ProjectInitReq",
    "RunControlReq",
    "RunStateResp",
    "RunStatus",
    "ScanApprovalReq",
    "ScoutDigest",
    "SecretSummary",
    "SecretWriteReq",
    "SourceAttachReq",
    "SourceInspectReq",
    "SourceReattachReq",
    "StarterPackPreview",
    "StarterPackSummary",
    "ValidationBumpSpec",
    "WorkspaceSeedSummary",
]
