"""Stage-2 CompetencyQuestionSpec, CQ2SQL plan/proof, and MetamorphicSuite DTOs (Layer 1).

Strictly Layer 1: imports only stdlib, pydantic, opendv.models.diagnostics, and _predicate_eval.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import Field, model_validator

from opendv.models._predicate_eval import PredicateNode
from opendv.models.diagnostics import CqProofStatus, StrictModel

if TYPE_CHECKING:
    from opendv.models.ontology import GraphAOntology

CqTemporalMode = Literal["CURRENT", "AS_OF_PIT", "BITEMPORAL_AS_AT", "INTERVAL_HISTORY"]
CqAggFn = Literal["NONE", "COUNT", "COUNT_DISTINCT", "SUM", "AVG", "MIN", "MAX"]


class CqRequiredAttributeRef(StrictModel):
    """Attribute reference required to project or aggregate a CompetencyQuestionSpec."""

    concept_uri: str = Field(
        min_length=1,
        description="Owning concept URI (or OntologyRelationship URI for link_attributes).",
    )
    attribute_name: str = Field(
        min_length=1,
        description="Required canonical attribute name on the concept or relationship.",
    )
    agg_fn: CqAggFn = Field(
        default="NONE",
        description="Optional SQL aggregation function applied in CQ2SQL.",
    )


class CompetencyQuestionSpec(StrictModel):
    """Formal business competency question governing CQ2Onto coverage and CQ2SQL proving."""

    cq_id: str = Field(
        min_length=1,
        pattern=r"^CQ-[A-Za-z0-9_-]{1,60}$",
        description="Unique competency question identifier (CQ-*).",
    )
    question_text: str = Field(
        min_length=10,
        max_length=512,
        description="Natural-language business competency question.",
    )
    anchor_concept_uri: str = Field(
        min_length=1,
        description="Primary anchor CanonicalBusinessConcept URI.",
    )
    required_concept_uris: list[str] = Field(
        default_factory=list,
        description="Required CanonicalBusinessConcept URIs (anchor auto-included).",
    )
    required_relationship_uris: list[str] = Field(
        default_factory=list,
        description="Explicit OntologyRelationship URIs traversed for path disambiguation.",
    )
    required_attributes: list[CqRequiredAttributeRef] = Field(
        default_factory=list,
        description="Concept or relationship attributes projected or aggregated by this question.",
    )
    filter_predicates: PredicateNode | None = Field(
        default=None,
        description="Optional typed PredicateNode filter AST over concept attributes.",
    )
    aggregation_grain_uris: list[str] = Field(
        default_factory=list,
        description="Concept URIs defining GROUP BY grain when agg_fn != 'NONE'.",
    )
    temporal_mode: CqTemporalMode = Field(
        default="CURRENT",
        description="Temporal semantics required to answer this question.",
    )
    as_of_timestamp: str | None = Field(
        default=None,
        description="Optional ISO-8601 UTC snapshot timestamp for AS_OF_PIT/BITEMPORAL_AS_AT.",
    )
    rationale: str = Field(
        default="",
        max_length=512,
        description="Business or regulatory rationale for answering this competency question.",
    )

    @model_validator(mode="after")
    def _normalize_and_validate(self) -> CompetencyQuestionSpec:
        """Normalize anchor into required_concept_uris and validate as_of_timestamp."""
        self.anchor_concept_uri = _strip_non_blank(
            self.anchor_concept_uri, "anchor_concept_uri"
        )
        req_concepts = [
            _strip_non_blank(u, "required_concept_uris") for u in self.required_concept_uris
        ]
        self.required_relationship_uris = [
            _strip_non_blank(u, "required_relationship_uris")
            for u in self.required_relationship_uris
        ]
        self.aggregation_grain_uris = [
            _strip_non_blank(u, "aggregation_grain_uris") for u in self.aggregation_grain_uris
        ]
        self.required_concept_uris = list(dict.fromkeys([self.anchor_concept_uri, *req_concepts]))
        if self.as_of_timestamp is not None:
            ts = _strip_non_blank(self.as_of_timestamp, "as_of_timestamp")
            datetime.fromisoformat(ts.replace("Z", "+00:00"))
            self.as_of_timestamp = ts
        return self


def _strip_non_blank(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank")
    return cleaned


class CqSqlQueryPlan(StrictModel):
    """Compiled read-only DuckDB SQL query plan for a CompetencyQuestionSpec."""

    cq_id: str
    temporal_mode: CqTemporalMode
    sql: str
    target_objects: list[str] = Field(default_factory=list)
    anchor_grain_cols: list[str] = Field(default_factory=list)


class CqExecutionProofResult(StrictModel):
    """Execution proof outcome (non-erroring, zero-sentinel, zero-fanout) for one CQ."""

    cq_id: str
    passed: bool
    sql: str
    row_count: int = 0
    anchor_distinct_count: int = 0
    fanout_detected: bool = False
    zero_or_ghost_leaked: bool = False
    error_message: str | None = None


class MetamorphicRelationResult(StrictModel):
    """Result of one DuckDB metamorphic relation probe (MR-1, MR-2, or MR-3)."""

    mr_id: Literal["MR-1", "MR-2", "MR-3"]
    passed: bool
    detail: str
    mismatched_entities: list[str] = Field(default_factory=list)


class MetamorphicSuiteReport(StrictModel):
    """Aggregated report across MR-1, MR-2, and MR-3 metamorphic probes."""

    all_passed: bool
    results: dict[str, MetamorphicRelationResult] = Field(default_factory=dict)


def upsert_competency_question(
    ontology: GraphAOntology,
    cq: CompetencyQuestionSpec,
) -> GraphAOntology:
    """Return a copy of GraphAOntology with cq inserted or replaced by cq_id."""
    updated: list[CompetencyQuestionSpec] = []
    replaced = False
    for existing in ontology.competency_questions:
        if existing.cq_id == cq.cq_id:
            updated.append(cq)
            replaced = True
        else:
            updated.append(existing)
    if not replaced:
        updated.append(cq)
    return ontology.model_copy(update={"competency_questions": updated})


def remove_competency_question(
    ontology: GraphAOntology,
    cq_id: str,
) -> GraphAOntology:
    """Return a copy of GraphAOntology with cq_id removed."""
    filtered = [cq for cq in ontology.competency_questions if cq.cq_id != cq_id]
    return ontology.model_copy(update={"competency_questions": filtered})


__all__ = [
    "CompetencyQuestionSpec",
    "CqAggFn",
    "CqExecutionProofResult",
    "CqProofStatus",
    "CqRequiredAttributeRef",
    "CqSqlQueryPlan",
    "CqTemporalMode",
    "MetamorphicRelationResult",
    "MetamorphicSuiteReport",
    "remove_competency_question",
    "upsert_competency_question",
]
