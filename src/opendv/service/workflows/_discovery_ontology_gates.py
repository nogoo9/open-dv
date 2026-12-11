"""Active glossary/FIBO matcher resolution and Step 5 ontology commit gates."""

from __future__ import annotations

from collections.abc import Sequence

from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import ColumnExclusionSpec, GraphAOntology
from opendv.models.sources import TableProfile
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    get_latest_pinned_glossary,
    get_staged_glossary_draft,
    get_staged_glossary_patch,
)
from opendv.service._mcp_grounding_helpers import load_active_concept_memories
from opendv.service.workflows._ontology_rescore import ConceptMatcher
from opendv.service.workflows._run_adapters import list_project_runs
from opendv.verifier._ontology_accountability import (
    ColumnAccountabilityResult,
    detect_suggested_system_exclusions,
    evaluate_column_accountability,
    evaluate_unbound_concept_attribute_diagnostics,
)


def resolve_active_glossary_matcher(
    project_service: ProjectService,
    base_matcher: FiboPackQueryAdapter,
    project_id: str,
    base_ontology: GraphAOntology,
) -> ConceptMatcher:
    """Return pinned-glossary overlay matcher if pinned, else default FIBO matcher."""
    pin = get_latest_pinned_glossary(project_service, project_id)
    if pin is None:
        return base_matcher
    g_src = GlossaryKnowledgeSource(
        glossary_text=pin.yaml_text,
        source_id="glossary",
        version=pin.rev_key,
        approval_state=(
            "draft_glossary" if pin.provenance == "imported_unverified" else "approved"
        ),
    )
    view = project_service.get_project_view(project_id)
    mem_specs = load_active_concept_memories(project_service, project_id)
    return OverlayKnowledgeSource(
        g_src,
        ontology=base_ontology,
        concept_memory=mem_specs,
        discovery_mode=view.settings_snapshot.discovery_mode,
    )


def check_base_revision_match(
    active_rev: str | None,
    requested_rev: str | None,
    *,
    allow_none: bool = False,
) -> None:
    """Validate base_revision_id against active_rev, accepting 'genesis' when unset."""
    if requested_rev is None and allow_none:
        return
    if active_rev is None and requested_rev == "genesis":
        return
    if requested_rev != active_rev:
        expected = active_rev if active_rev is not None else "genesis"
        raise OpenDVError(
            f"Base revision mismatch: expected '{expected}', got '{requested_rev}'.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )


def merge_confirmed_exclusions(
    candidate: GraphAOntology,
    confirmed_exclusions: Sequence[ColumnExclusionSpec],
) -> GraphAOntology:
    """Merge and deduplicate confirmed column exclusions by (table_id, col_name)."""
    if not confirmed_exclusions and not candidate.column_exclusions:
        return candidate
    by_col: dict[tuple[str, str], ColumnExclusionSpec] = {}
    for exc in candidate.column_exclusions:
        by_col[(exc.table_id, exc.col_name)] = exc
    for exc in confirmed_exclusions:
        by_col[(exc.table_id, exc.col_name)] = exc
    return candidate.model_copy(update={"column_exclusions": list(by_col.values())})


def build_accountability_diagnostics(
    acc: ColumnAccountabilityResult,
) -> list[VerifierDiagnostic]:
    """Build per-column ONT-ACCOUNTABILITY ERROR diagnostics from an accountability verdict."""
    diags: list[VerifierDiagnostic] = []
    for entry in acc.entries:
        col_ref = f"{entry.table_id}.{entry.col_name}"
        if entry.state == "UNMAPPED":
            diags.append(
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-ACCOUNTABILITY",
                    severity="ERROR",
                    entity_name=col_ref,
                    message=f"Source column '{col_ref}' is unmapped and not excluded.",
                )
            )
        elif entry.state == "SUGGESTED_EXCLUSION":
            cat = entry.suggested_category or "system"
            diags.append(
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-ACCOUNTABILITY",
                    severity="ERROR",
                    entity_name=col_ref,
                    message=(
                        f"Suggested {cat} exclusion '{col_ref}' requires human confirmation."
                    ),
                )
            )
    if not diags and not acc.commit_allowed:
        for col_ref in acc.unmapped_columns:
            diags.append(
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-ACCOUNTABILITY",
                    severity="ERROR",
                    entity_name=col_ref,
                    message=f"Source column '{col_ref}' is unmapped and not excluded.",
                )
            )
        for col_ref in acc.unconfirmed_suggested_columns:
            diags.append(
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-ACCOUNTABILITY",
                    severity="ERROR",
                    entity_name=col_ref,
                    message=f"Suggested exclusion '{col_ref}' requires human confirmation.",
                )
            )
    return diags


def evaluate_accountability_diagnostics(
    candidate: GraphAOntology,
    table_profiles: Sequence[TableProfile],
) -> list[VerifierDiagnostic]:
    """Run column accountability evaluation and return accountability + unbound-attr diagnostics."""
    suggested = detect_suggested_system_exclusions(table_profiles, candidate)
    acc = evaluate_column_accountability(candidate, table_profiles, suggested)
    diags = [] if acc.commit_allowed else build_accountability_diagnostics(acc)
    diags.extend(evaluate_unbound_concept_attribute_diagnostics(candidate, table_profiles))
    return diags


def enforce_ontology_commit_gates(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore | None,
    project_id: str,
    candidate: GraphAOntology,
    *,
    table_profiles: Sequence[TableProfile] = (),
) -> None:
    """Fail-closed Step 5 commit gates for holds, glossary state, and column accountability."""
    if runtime_store is not None:
        for run in list_project_runs(
            runtime_store, project_id, step="step4", project_service=project_service
        ):
            if run.status in ("HOLD_CHECKPOINTED", "HOLD_REQUESTED"):
                raise OpenDVError(
                    f"Cannot commit while Step-4 run '{run.run_id}' is in '{run.status}'.",
                    error_code=ErrorCode.HOLD_CHECKPOINTED,
                )
    pin = get_latest_pinned_glossary(project_service, project_id)
    if pin is not None and pin.provenance == "imported_unverified":
        raise OpenDVError(
            "Imported glossary revision must be confirmed via glossary --action confirm.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    draft_bundle = get_staged_glossary_draft(project_service, project_id)
    if draft_bundle is not None and draft_bundle.approval_status == "PENDING_STEWARD_APPROVAL":
        raise OpenDVError(
            "Cannot commit while a staged glossary draft/patch awaits approval.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    patch_prop = get_staged_glossary_patch(project_service, project_id)
    if patch_prop is not None and patch_prop.approval_status == "PENDING_STEWARD_APPROVAL":
        raise OpenDVError(
            "Cannot commit while a staged glossary draft/patch awaits approval.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    for concept in candidate.concepts:
        if any(m.reference_pack_id == "draft_glossary" for m in concept.external_mappings):
            raise OpenDVError(
                f"Draft glossary mapping on '{concept.concept_uri}' cannot be committed.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
    suggested = detect_suggested_system_exclusions(table_profiles, candidate)
    acc = evaluate_column_accountability(candidate, table_profiles, suggested)
    if not acc.commit_allowed:
        raise OpenDVError(
            (
                "Ontology commit blocked by column accountability gate: "
                f"{acc.unmapped_count} unmapped column(s) and "
                f"{acc.suggested_exclusion_count} unconfirmed suggested exclusion(s)."
            ),
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            diagnostics=build_accountability_diagnostics(acc),
            context={
                "gate": "column_accountability",
                "unmapped_count": acc.unmapped_count,
                "unconfirmed_suggested_count": acc.suggested_exclusion_count,
                "unmapped_columns_csv": ", ".join(acc.unmapped_columns[:50]),
                "unconfirmed_suggested_columns_csv": ", ".join(
                    acc.unconfirmed_suggested_columns[:50]
                ),
            },
        )


__all__ = [
    "build_accountability_diagnostics",
    "check_base_revision_match",
    "enforce_ontology_commit_gates",
    "evaluate_accountability_diagnostics",
    "merge_confirmed_exclusions",
    "resolve_active_glossary_matcher",
]
