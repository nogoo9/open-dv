"""Step 4-5 Graph A hydration, SemVer bump, BM25/citation grounding, and OCC commit."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import yaml

from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter, FiboReferenceOntologyLoader
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.document_ir import ParsedDocumentIR
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord, GroundingReceipt, OcrPageReceipt
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.project import (
    EvolutionLockSpec,
    OntologyProposalSpec,
    StagedCandidateSpec,
)
from opendv.models.project_spi import ArtifactKind, ProjectChangeSet, ProjectView
from opendv.models.sources import DocumentMap, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import (
    CitationResolveReq,
    OntologyBundleResp,
    OntologyCommitReq,
    OntologyRevisionResp,
    OntologyValidateReq,
    OntologyValidationResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service.citations import ensure_no_redacted_placeholder
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_ontology_gates import (
    check_base_revision_match,
    enforce_ontology_commit_gates,
    evaluate_accountability_diagnostics,
    merge_confirmed_exclusions,
)
from opendv.service.workflows._discovery_ontology_telemetry import (
    compute_commit_steward_telemetry,
)
from opendv.service.workflows._discovery_wave_ops import (
    active_evolution_locks_for_project,
    build_ontology_commit_writes,
    filter_superseded_pins,
    load_active_ontology_from_service,
    load_doc_map_for_source,
    resolve_governed_write_wave,
)
from opendv.service.workflows._ontology_deltas import (
    check_evolution_locks_diff,
    compile_and_apply_deltas,
)
from opendv.service.workflows._ontology_grounding import (
    collect_explicit_grounding_uris,
    collect_ungrounded_changed_concepts,
    compute_bump_spec,
)
from opendv.service.workflows._ontology_human_ops import reconcile_yaml_ontology
from opendv.service.workflows._ontology_knowledge_ctx import build_reference_knowledge_source
from opendv.service.workflows._receipt_verification import (
    build_doc_maps_by_id,
    collect_active_glossary_digests,
)
from opendv.service.workflows._source_doc_pages import load_doc_ir_and_ocr_receipts
from opendv.verifier import lint_ontology_antipatterns
from opendv.verifier._citation_verify import (
    iter_ontology_citations,
    verify_and_resolve_citation,
)


def parse_yaml_ontology(yaml_text: str) -> GraphAOntology:
    """Parse raw YAML string into a validated GraphAOntology."""
    try:
        loaded = yaml.safe_load(yaml_text)
        if not isinstance(loaded, dict):
            raise OpenDVError(
                "Ontology YAML payload must decode to a mapping object.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        ont = GraphAOntology.model_validate(loaded)
    except OpenDVError:
        raise
    except (yaml.YAMLError, ValueError, TypeError) as exc:
        raise OpenDVError(
            f"Invalid Graph A ontology YAML: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc
    return ont


def compile_ontology_candidate(
    project_service: ProjectService,
    *,
    project_id: str,
    base: GraphAOntology,
    operations: list[OntologyDelta] | None,
    yaml_text: str | None,
    locks: list[EvolutionLockSpec],
    receipts_by_id: dict[str, GroundingReceipt],
    profiles: list[SourceProfile],
    fibo_loader: FiboReferenceOntologyLoader | None,
) -> GraphAOntology:
    """Compile candidate GraphAOntology from delta operations or raw YAML text."""
    active_source = build_reference_knowledge_source(
        project_service, project_id, fibo_loader=fibo_loader
    )
    doc_maps_by_id, _ = build_doc_maps_by_id(project_service, project_id)
    active_glossary_digests = collect_active_glossary_digests(
        project_service, project_id, include_historical=False
    )
    if operations is not None:
        return compile_and_apply_deltas(
            base,
            operations,
            actor="human",
            locks=locks,
            matcher=active_source,
            receipts_by_id=receipts_by_id,
            profiles=profiles,
            doc_maps_by_id=doc_maps_by_id,
            active_glossary_digests=active_glossary_digests,
        )
    parsed = parse_yaml_ontology(yaml_text or "")
    candidate = reconcile_yaml_ontology(
        base,
        parsed,
        active_source,
        receipts_by_id=receipts_by_id,
        profiles=profiles,
        doc_maps_by_id=doc_maps_by_id,
        active_glossary_digests=active_glossary_digests,
    )
    check_evolution_locks_diff(base, candidate, locks)
    return candidate


class DiscoveryOntologyHelper:
    """Server-side Step 4-5 Graph A hydration, validation, quarantine, and OCC commit."""

    def __init__(
        self,
        project_service: ProjectService,
        matcher: FiboPackQueryAdapter,
        workspace_root: Path,
        *,
        runtime_store: RuntimeCoordinationStore | None = None,
        parsing_service: ParsingService | None = None,
    ) -> None:
        self._project = project_service
        self._matcher = matcher
        self._workspace_root = workspace_root
        self._runtime = runtime_store
        self._parsing = parsing_service

    def _load_active_ontology(
        self, project_id: str
    ) -> tuple[ProjectView, str | None, GraphAOntology]:
        return load_active_ontology_from_service(self._project, project_id)

    def _load_locks(self, project_id: str) -> list[EvolutionLockSpec]:
        return active_evolution_locks_for_project(self._project, project_id)

    def _load_source_profiles(
        self, project_id: str, *, wave_id: str | None = None
    ) -> list[SourceProfile]:
        _, profiles = load_source_profiles_for_wave(self._project, project_id, wave_id=wave_id)
        return profiles

    def _load_grounding_receipts(self, project_id: str) -> dict[str, GroundingReceipt]:
        out: dict[str, GroundingReceipt] = {}
        for art in list_all_project_artifacts(
            self._project,
            project_id,
            kind=ArtifactKind.GROUNDING_RECEIPT,
            include_payload=True,
        ):
            if art.payload is not None:
                rcpt = GroundingReceipt.model_validate(art.payload)
                out[rcpt.receipt_id] = rcpt
        return out

    def _verify_citations(
        self,
        project_id: str,
        ontology: GraphAOntology,
        *,
        strict_raise: bool = False,
        wave_id: str | None = None,
    ) -> list[VerifierDiagnostic]:
        diags: list[VerifierDiagnostic] = []
        view = self._project.get_project_view(project_id)
        docs_by_id: dict[
            str,
            tuple[
                DocumentMap,
                dict[int, str] | None,
                ParsedDocumentIR | None,
                bool,
                list[OcrPageReceipt],
            ],
        ] = {}
        for src in view.sources:
            try:
                dmap, dmap_rev_id = load_doc_map_for_source(
                    self._project, view, src, wave_id=wave_id
                )
            except OpenDVError as exc:
                if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                    continue
                raise
            pages, parsed_ir, matched_ocr, meta_only = load_doc_ir_and_ocr_receipts(
                self._project,
                self._workspace_root,
                view,
                src,
                dmap,
                dmap_rev_id,
                parsing_service=self._parsing,
                wave_id=wave_id,
            )
            entry = (dmap, pages, parsed_ir, meta_only, matched_ocr)
            docs_by_id[src.source_id] = entry
            docs_by_id[dmap.doc_id] = entry

        for concept in ontology.concepts:
            for ev in concept.mcp_evidence:
                try:
                    ensure_no_redacted_placeholder(ev.masked_excerpt)
                except OpenDVError as exc:
                    if strict_raise:
                        raise
                    diags.append(
                        VerifierDiagnostic(
                            gate="ONT",
                            rule_id="ONT-CITATION",
                            severity="ERROR",
                            entity_name=concept.concept_uri,
                            concept_uri=concept.concept_uri,
                            message=str(exc),
                        )
                    )
        for target in iter_ontology_citations(ontology):
            cit = target.citation
            ptr = target.target_pointer
            c_uri = ptr.split("#", 1)[0]
            try:
                ensure_no_redacted_placeholder(cit.verbatim_quote)
                doc_entry = docs_by_id.get(cit.doc_id)
                if doc_entry is None:
                    raise OpenDVError(
                        f"Citation on '{ptr}' references unknown document '{cit.doc_id}'.",
                        error_code=ErrorCode.CITATION_SPAN_UNRESOLVED,
                    )
                dmap, page_map, parsed_ir, meta_only, matched_ocr = doc_entry
                resp = verify_and_resolve_citation(
                    CitationResolveReq(
                        doc_id=cit.doc_id,
                        page_number=cit.page_number,
                        verbatim_quote=cit.verbatim_quote,
                        occurrence=cit.occurrence,
                        content_sha256=cit.content_sha256,
                    ),
                    parsed_pages=page_map,
                    parsed_ir=parsed_ir,
                    ocr_receipts=matched_ocr,
                    document_map=dmap,
                    approved_scan_pages=dmap.approved_scan_pages,
                    allow_absent_binary=meta_only,
                )
                if not resp.matched:
                    raise OpenDVError(
                        f"Unverified citation span on '{ptr}' "
                        f"(doc={cit.doc_id}, page={cit.page_number}).",
                        error_code=ErrorCode.CITATION_SPAN_UNRESOLVED,
                    )
            except OpenDVError as exc:
                if strict_raise:
                    raise
                diags.append(
                    VerifierDiagnostic(
                        gate="ONT",
                        rule_id="ONT-CITATION",
                        severity="ERROR",
                        entity_name=ptr,
                        concept_uri=c_uri,
                        message=str(exc),
                    )
                )
        return diags

    def get_ontology_bundle(self, project_id: str) -> OntologyBundleResp:
        """Return active Graph A ontology, staged candidates, proposals, and locks."""
        _view, _rev_id, ont = self._load_active_ontology(project_id)
        staged = [
            StagedCandidateSpec.model_validate(a.payload)
            for a in list_all_project_artifacts(
                self._project,
                project_id,
                kind=ArtifactKind.STAGED_CANDIDATE,
                is_active_only=True,
                include_payload=True,
            )
            if a.payload is not None
        ]
        proposals = [
            OntologyProposalSpec.model_validate(a.payload)
            for a in list_all_project_artifacts(
                self._project,
                project_id,
                kind=ArtifactKind.ONTOLOGY_PROPOSAL,
                is_active_only=True,
                include_payload=True,
            )
            if a.payload is not None
        ]
        locks = self._load_locks(project_id)
        latest_lock = max(locks, key=lambda lk: lk.wave_number, default=None)
        return OntologyBundleResp(
            ontology=ont,
            staged_candidates=staged,
            ontology_proposals=proposals,
            evolution_locks=latest_lock,
        )

    def _parse_yaml_ontology(self, yaml_text: str) -> GraphAOntology:
        return parse_yaml_ontology(yaml_text)

    def _enforce_commit_gates(
        self,
        project_id: str,
        candidate: GraphAOntology,
        *,
        table_profiles: Sequence[TableProfile] = (),
    ) -> None:
        enforce_ontology_commit_gates(
            self._project,
            self._runtime,
            project_id,
            candidate,
            table_profiles=table_profiles,
        )

    def _compile_candidate(
        self,
        *,
        project_id: str,
        base: GraphAOntology,
        operations: list[OntologyDelta] | None,
        yaml_text: str | None,
        locks: list[EvolutionLockSpec],
        receipts_by_id: dict[str, GroundingReceipt],
        profiles: list[SourceProfile],
    ) -> GraphAOntology:
        return compile_ontology_candidate(
            self._project,
            project_id=project_id,
            base=base,
            operations=operations,
            yaml_text=yaml_text,
            locks=locks,
            receipts_by_id=receipts_by_id,
            profiles=profiles,
            fibo_loader=self._matcher.loader,
        )

    def validate_ontology(
        self,
        project_id: str,
        req: OntologyValidateReq,
        *,
        wave_id: str | None = None,
    ) -> OntologyValidationResp:
        """Validate Graph A YAML or delta ops against locks, antipatterns, and citations."""
        _view, active_rev, base = self._load_active_ontology(project_id)
        check_base_revision_match(active_rev, req.base_revision_id, allow_none=True)
        locks = self._load_locks(project_id)
        profiles = self._load_source_profiles(project_id, wave_id=wave_id)
        table_profiles = [tbl for prof in profiles for tbl in prof.tables]
        receipts_by_id = self._load_grounding_receipts(project_id)
        candidate = self._compile_candidate(
            project_id=project_id,
            base=base,
            operations=req.operations,
            yaml_text=req.yaml_text,
            locks=locks,
            receipts_by_id=receipts_by_id,
            profiles=profiles,
        )
        candidate = merge_confirmed_exclusions(candidate, req.confirmed_exclusions)

        diags = lint_ontology_antipatterns(candidate, profiles)
        diags.extend(self._verify_citations(project_id, candidate, wave_id=wave_id))
        diags.extend(evaluate_accountability_diagnostics(candidate, table_profiles))
        for ungrounded in collect_ungrounded_changed_concepts(base, candidate, set()):
            diags.append(
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-GROUNDING",
                    severity="WARN",
                    entity_name=ungrounded.concept_uri,
                    concept_uri=ungrounded.concept_uri,
                    waivable=True,
                    message=(
                        f"Concept '{ungrounded.concept_uri}' lacks Path A (>=0.6500) or Path B "
                        "grounding and will be quarantined unless grounded or waived."
                    ),
                )
            )
        bump = compute_bump_spec(base, candidate)
        has_errors = any(d.severity in ("BLOCKER", "ERROR") for d in diags)
        return OntologyValidationResp(valid=not has_errors, diagnostics=diags, proposed_bump=bump)

    def commit_ontology(
        self,
        project_id: str,
        req: OntologyCommitReq,
        *,
        wave_id: str | None = None,
    ) -> OntologyRevisionResp:
        """OCC-protected Graph A commit with server delta compilation, quarantine, and proposals."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        with self._project.project_lock(project_id):
            view, active_rev, base = self._load_active_ontology(project_id)
            target_wave_id, wave_muts, pins = resolve_governed_write_wave(
                self._project,
                view,
                requested_wave_id=req_wave_id,
                allow_auto_open=True,
            )
            check_base_revision_match(active_rev, req.base_revision_id, allow_none=False)
            locks = self._load_locks(project_id)
            existing_wave_ids = {w.wave_id for w in view.waves}
            profile_wave_id = target_wave_id if target_wave_id in existing_wave_ids else None
            profiles = self._load_source_profiles(project_id, wave_id=profile_wave_id)
            table_profiles = [tbl for prof in profiles for tbl in prof.tables]
            receipts_by_id = self._load_grounding_receipts(project_id)
            candidate = self._compile_candidate(
                project_id=project_id,
                base=base,
                operations=req.operations,
                yaml_text=req.yaml_text,
                locks=locks,
                receipts_by_id=receipts_by_id,
                profiles=profiles,
            )
            candidate = merge_confirmed_exclusions(candidate, req.confirmed_exclusions)
            self._enforce_commit_gates(
                project_id, candidate, table_profiles=table_profiles
            )

            explicit_uris = collect_explicit_grounding_uris(req)
            ungrounded = collect_ungrounded_changed_concepts(base, candidate, explicit_uris)
            waiver_signed = False
            waiver_rationale: str | None = None
            if ungrounded:
                gw = req.grounding_waiver
                use_low_conf = req.low_confidence_grounding_waiver or (
                    gw is not None and gw.low_confidence_grounding_waiver
                )
                allowed_concepts = (
                    set(req.low_confidence_waiver_concepts)
                    if req.low_confidence_waiver_concepts is not None
                    else (
                        set(gw.low_confidence_waiver_concepts)
                        if gw is not None and gw.low_confidence_waiver_concepts is not None
                        else None
                    )
                )
                eff_rationale = (
                    req.grounding_rationale
                    or (gw.grounding_rationale if gw is not None else None)
                    or req.rationale
                )
                waive_all = req.waive_quarantine and len(req.rationale.strip()) >= 20
                waive_low = (
                    use_low_conf
                    and len(eff_rationale.strip()) >= 20
                    and (
                        allowed_concepts is None
                        or all(c.concept_uri in allowed_concepts for c in ungrounded)
                    )
                )
                if not (waive_all or waive_low):
                    uris = [c.concept_uri for c in ungrounded]
                    raise OpenDVError(
                        f"Ungrounded concept(s) quarantined (Path B2): {uris}",
                        error_code=ErrorCode.UNGROUNDED_CANDIDATE_QUARANTINED,
                    )
                waiver_signed = True
                waiver_rationale = (
                    eff_rationale if waive_low and not waive_all else req.rationale
                )

            for waiver_spec in req.ont_ap_waivers:
                if len(waiver_spec.rationale.strip()) < 20:
                    raise OpenDVError(
                        f"Ontology waiver rationale for '{waiver_spec.rule_id}' must be at least "
                        "20 non-whitespace characters.",
                        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    )

            self._verify_citations(project_id, candidate, strict_raise=True)

            bump = compute_bump_spec(base, candidate)
            final_version = (
                bump.next_version if bump.bump_kind != "NONE" else base.ontology_version
            )
            committed_ont = candidate.model_copy(update={"ontology_version": final_version})
            content_sha = sha256_jcs(committed_ont)
            rev_id = f"ont-{final_version}-{uuid.uuid4().hex[:8]}"
            ont_key = "default"
            if active_rev is not None:
                active_env = self._project.get_artifact(
                    project_id, revision_id=active_rev, include_payload=False
                )
                ont_key = active_env.key

            writes = build_ontology_commit_writes(
                self._project,
                project_id=project_id,
                req=req,
                committed_ont=committed_ont,
                rev_id=rev_id,
                ont_key=ont_key,
                active_rev=active_rev,
                target_wave_id=target_wave_id,
                now_iso=datetime.now(tz=UTC).isoformat(),
                waiver_signed=waiver_signed,
                waiver_rationale=waiver_rationale,
                ungrounded_uris=[c.concept_uri for c in ungrounded],
            )
            steward_telemetry = compute_commit_steward_telemetry(
                self._project, project_id, req, base
            )
            commit_res = self._project.commit_changeset(
                ProjectChangeSet(
                    project_id=project_id,
                    required_lease_epoch=view.lease_fence_epoch,
                    expected_revisions={f"{ArtifactKind.ONTOLOGY}:{ont_key}": active_rev},
                    wave_mutations=wave_muts,
                    pin_revisions=filter_superseded_pins(pins, writes),
                    artifact_writes=writes,
                ),
                audit_records=[
                    AuditLogRecord(
                        event_type="ONTOLOGY_COMMITTED",
                        actor="human",
                        step="step5",
                        summary=f"Committed Graph A '{rev_id}' ({final_version}).",
                        details={
                            "revision_id": rev_id,
                            "ontology_version": final_version,
                            **steward_telemetry,
                        },
                    )
                ],
            )
            return OntologyRevisionResp(
                revision_id=rev_id,
                ontology_version=final_version,
                content_sha256=content_sha,
                updated_at=commit_res.committed_at,
            )
