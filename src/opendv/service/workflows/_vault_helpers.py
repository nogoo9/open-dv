"""Step 6 CEGAR input hydration and re-exported Vault workflow helpers."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.modeling_preferences import ProvingRowStorePort
from opendv.models.ontology import GraphAOntology
from opendv.models.project import (
    EvolutionLockSpec,
    HorizonAssumptionSpec,
    OntologyWaiverSpec,
)
from opendv.models.project_spi import ArtifactKind, ProjectView, WaveRecord
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service._wave_doc_resolve import (
    resolve_sealed_wave_pin,
    resolve_sealed_wave_source_ids,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._source_doc_pages import load_doc_pages_and_ocr_receipts
from opendv.service.workflows._vault_conformance import (
    load_conformance_and_mounts,
    resolve_registry_hub_table_ids,
)
from opendv.service.workflows._vault_proving import (
    create_runtime_proving_row_store,
    load_cached_proving_samples_with_digests,
    proving_samples_dir,
)
from opendv.service.workflows._vault_requests import (
    build_initial_modeling_request,
    prepare_resume_cegar_request,
    resolve_step6_v7_tier,
    resolve_target_and_prior_wave,
)
from opendv.service.workflows._vault_revisions import (
    load_cegar_result,
    map_cegar_status_to_run_status,
    persist_cegar_result,
    resolve_evolution_lock_for_wave,
    resolve_pre_steer_fallback,
    save_cegar_result,
    save_horizon_assumption_revision,
)
from opendv.service.workflows._vault_views import build_vault_guided_view, build_vault_status
from opendv.sources import cluster_tables
from opendv.verifier import VerifierContext


def load_wave_waivers_and_assumptions(
    project_service: ProjectService,
    project_id: str,
    target_wave: WaveRecord | None,
) -> tuple[list[HorizonAssumptionSpec], list[OntologyWaiverSpec], list[AntiPatternJustification]]:
    """Load wave-scoped HorizonAssumptionSpec, OntologyWaiverSpec, and VAULT_WAIVER artifacts."""
    assumptions: list[HorizonAssumptionSpec] = []
    ont_waivers: list[OntologyWaiverSpec] = []
    vault_waivers: list[AntiPatternJustification] = []

    if target_wave is not None and target_wave.status == "SEALED":
        pins = project_service.list_wave_pins(project_id, target_wave.wave_id)
        for pin in pins:
            if pin.role not in ("horizon_assumption", "ontology_waiver", "vault_waiver"):
                continue
            env = project_service.get_artifact(
                project_id, revision_id=pin.revision_id, include_payload=True
            )
            if env.payload is None:
                continue
            if pin.role == "horizon_assumption":
                ha = HorizonAssumptionSpec.model_validate(env.payload)
                if ha.assumption_id != "ha-hq-v8-low-score":
                    assumptions.append(ha)
            elif pin.role == "ontology_waiver":
                ont_waivers.append(OntologyWaiverSpec.model_validate(env.payload))
            else:
                vault_waivers.append(AntiPatternJustification.model_validate(env.payload))
        return assumptions, ont_waivers, vault_waivers

    eff_wave_id = target_wave.wave_id if target_wave is not None else None
    for art in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.HORIZON_ASSUMPTION,
        is_active_only=True,
        include_payload=True,
    ):
        if art.payload is None:
            continue
        if eff_wave_id is not None and art.wave_id not in (eff_wave_id, None):
            continue
        ha = HorizonAssumptionSpec.model_validate(art.payload)
        if ha.assumption_id != "ha-hq-v8-low-score":
            assumptions.append(ha)
    for art in list_all_project_artifacts(
        project_service, project_id, kind=ArtifactKind.ONTOLOGY_WAIVER, include_payload=True
    ):
        if art.payload is not None and (eff_wave_id is None or art.wave_id in (eff_wave_id, None)):
            ont_waivers.append(OntologyWaiverSpec.model_validate(art.payload))
    for art in list_all_project_artifacts(
        project_service, project_id, kind=ArtifactKind.VAULT_WAIVER, include_payload=True
    ):
        if art.payload is not None and (eff_wave_id is None or art.wave_id in (eff_wave_id, None)):
            vault_waivers.append(AntiPatternJustification.model_validate(art.payload))
    return assumptions, ont_waivers, vault_waivers


_load_wave_waivers_and_assumptions = load_wave_waivers_and_assumptions


def resolve_wave_ontology_rev_id(
    project_service: ProjectService,
    project_id: str,
    view: ProjectView,
    target_wave: WaveRecord | None,
) -> str | None:
    """Resolve ontology revision ID for target_wave (using sealed pin when SEALED)."""
    if target_wave is not None and target_wave.status == "SEALED":
        ont_pin = resolve_sealed_wave_pin(
            project_service, project_id, target_wave.wave_id, role="ontology"
        )
        return (
            ont_pin.revision_id
            if ont_pin is not None
            else (target_wave.ontology_rev_id or view.active_ontology_rev_id)
        )
    return (
        target_wave.ontology_rev_id
        if target_wave is not None and target_wave.ontology_rev_id is not None
        else view.active_ontology_rev_id
    )


@dataclass(frozen=True)
class VerifierInputsBundle:
    """Bundled wave-scoped verifier inputs, anchor clusters, and optional proving store."""

    ontology: GraphAOntology
    profiles: list[SourceProfile]
    clusters: list[tuple[str, Sequence[str]]]
    locks: EvolutionLockSpec | None
    prior_ir: CertifiedVaultIR | None
    assumptions: list[HorizonAssumptionSpec]
    ctx: VerifierContext
    anchor_hub_clusters: frozenset[str]
    proving_row_store: ProvingRowStorePort | None


def _hydrate_verifier_inputs(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    real_row_proving_override: bool | None = None,
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    parsing_service: ParsingService | None = None,
    lazy_proving_store: bool = False,
) -> VerifierInputsBundle:
    """Hydrate wave-scoped verifier inputs with optional lazy ProvingRowStorePort."""
    view = project_service.get_project_view(project_id)
    target_wave, prior_wave = resolve_target_and_prior_wave(view, wave_id)
    eff_wave_id = target_wave.wave_id if target_wave is not None else None

    ont_rev_id = resolve_wave_ontology_rev_id(project_service, project_id, view, target_wave)
    if ont_rev_id is None:
        raise OpenDVError(
            f"Project '{project_id}' requires committed Graph A before Vault synthesis.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    ont_env = project_service.get_artifact(project_id, revision_id=ont_rev_id, include_payload=True)
    ontology = GraphAOntology.model_validate(ont_env.payload)

    _, loaded_profiles = load_source_profiles_for_wave(
        project_service, project_id, wave_id=eff_wave_id
    )
    profiles = [p for p in loaded_profiles if p.tables]
    all_tables = [tbl for p in profiles for tbl in p.tables]

    doc_maps: list[DocumentMap] = []
    parsed_doc_pages: dict[str, dict[int, str]] = {}
    ocr_by_id: dict[str, OcrPageReceipt] = {}
    meta_absent = False
    pinned_source_ids = resolve_sealed_wave_source_ids(
        project_service,
        project_id,
        target_wave,
        roles=("source_profile", "document_map", "source_attachment", "ocr_receipt"),
    )
    for src in view.sources:
        if pinned_source_ids is not None and src.source_id not in pinned_source_ids:
            continue
        if src.status == "METADATA_ONLY_BINARY_ABSENT":
            meta_absent = True
        try:
            dmap, dmap_rev_id = load_doc_map_for_source(
                project_service, view, src, wave_id=eff_wave_id
            )
        except OpenDVError as exc:
            if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                continue
            raise
        doc_maps.append(dmap)
        pages, matched_ocr, src_meta_only = load_doc_pages_and_ocr_receipts(
            project_service,
            workspace_root,
            view,
            src,
            dmap,
            dmap_rev_id,
            parsing_service=parsing_service,
            wave_id=eff_wave_id,
        )
        if src_meta_only or pages is None:
            meta_absent = True
        if pages is not None:
            parsed_doc_pages[src.source_id] = pages
            parsed_doc_pages[dmap.doc_id] = pages
        for rcpt in matched_ocr:
            ocr_by_id.setdefault(rcpt.receipt_id, rcpt)

    conformance_pack, mounted_contracts, logical_ports = load_conformance_and_mounts(
        project_service, project_id, target_wave
    )
    registry_hub_table_ids = resolve_registry_hub_table_ids(
        conformance_pack, mounted_contracts, ontology, all_tables
    )
    clusters: list[tuple[str, Sequence[str]]] = []
    anchor_hub_clusters: frozenset[str] = frozenset()
    if all_tables:
        all_ovs = [o for p in profiles for o in p.pk_containment_overlaps]
        clustered = cluster_tables(
            all_tables,
            containment_overlaps=all_ovs,
            registry_hub_table_ids=registry_hub_table_ids,
        )
        by_cluster: dict[str, list[str]] = {}
        for tid, cid in clustered.table_to_cluster.items():
            by_cluster.setdefault(cid, []).append(tid)
        clusters = sorted(by_cluster.items())
        anchor_hub_clusters = clustered.anchor_hub_clusters

    prior_ir: CertifiedVaultIR | None = None
    locks: EvolutionLockSpec | None = None
    if prior_wave is not None:
        prior_ir_rev_id = prior_wave.active_vault_ir_rev_id
        if prior_ir_rev_id is None:
            ir_pin = resolve_sealed_wave_pin(
                project_service, project_id, prior_wave.wave_id, role="vault_ir"
            )
            prior_ir_rev_id = ir_pin.revision_id if ir_pin is not None else None
        if prior_ir_rev_id is not None:
            prior_env = project_service.get_artifact(
                project_id, revision_id=prior_ir_rev_id, include_payload=True
            )
            if prior_env.payload is not None:
                prior_ir = CertifiedVaultIR.model_validate(prior_env.payload)
        locks = resolve_evolution_lock_for_wave(
            project_service, project_id, prior_wave.wave_id, prior_ir
        )

    assumptions, ont_waivers, vault_waivers = load_wave_waivers_and_assumptions(
        project_service, project_id, target_wave
    )
    eff_real_row = (
        view.settings_snapshot.real_row_proving
        if real_row_proving_override is None
        else real_row_proving_override
    )
    capped_keys: dict[str, list[str]] = {}
    source_rows: dict[str, list[dict[str, Any]]] = {}
    sample_flags: dict[str, bool] = {}
    target_digests: dict[str, dict[str, list[int]]] = {}
    proving_row_store: ProvingRowStorePort | None = None
    if lazy_proving_store:
        if eff_real_row and profiles and secret_store is not None:
            pdir_real = os.path.realpath(os.fspath(proving_samples_dir(runtime_store, project_id)))
            if os.path.isdir(pdir_real):
                proving_row_store = create_runtime_proving_row_store(
                    runtime_store,
                    secret_store,
                    project_id,
                    expected_limit=view.settings_snapshot.proving_sample_rows,
                    profiles=profiles,
                    create_salt_if_missing=False,
                )
    else:
        source_rows, sample_flags, target_digests = load_cached_proving_samples_with_digests(
            runtime_store,
            secret_store,
            project_id,
            profiles,
            proving_sample_rows=view.settings_snapshot.proving_sample_rows,
            real_row_proving=eff_real_row,
            capped_keys_out=capped_keys,
        )
    proving_salt = (
        secret_store.get_secret(f"PROVING_SALT_{project_id}")
        if (secret_store is not None and eff_real_row)
        else None
    )
    ctx = VerifierContext(
        profiles=profiles,
        ontology=ontology,
        evolution_locks=locks,
        prior_certified_ir=prior_ir,
        document_maps=doc_maps,
        parsed_doc_pages=parsed_doc_pages,
        ocr_receipts=list(ocr_by_id.values()),
        ontology_waivers=ont_waivers,
        metadata_only_binary_absent=meta_absent,
        source_rows_by_table=source_rows or None,
        table_sample_flags=sample_flags or None,
        real_row_proving=eff_real_row,
        target_key_digests_by_table=target_digests or None,
        capped_digest_keys_by_table=capped_keys or None,
        proving_salt=proving_salt,
        modeling_preferences=view.settings_snapshot.modeling_preferences,
        persisted_waivers=vault_waivers,
        cdc_volatility_by_table={
            k: dict(v) for k, v in (cdc_volatility_by_table or {}).items()
        },
        fk_turnover_by_table={k: dict(v) for k, v in (fk_turnover_by_table or {}).items()},
        conformance_pack=conformance_pack,
        mounted_contracts=mounted_contracts,
        logical_ports=logical_ports,
    )
    return VerifierInputsBundle(
        ontology=ontology,
        profiles=profiles,
        clusters=clusters,
        locks=locks,
        prior_ir=prior_ir,
        assumptions=assumptions,
        ctx=ctx,
        anchor_hub_clusters=anchor_hub_clusters,
        proving_row_store=proving_row_store,
    )


def load_verifier_inputs_for_scaling(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    real_row_proving_override: bool | None = None,
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    parsing_service: ParsingService | None = None,
    lazy_proving_store: bool = True,
) -> VerifierInputsBundle:
    """Hydrate verifier inputs with anchor hubs and lazy ProvingRowStorePort by default."""
    return _hydrate_verifier_inputs(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=wave_id,
        secret_store=secret_store,
        real_row_proving_override=real_row_proving_override,
        cdc_volatility_by_table=cdc_volatility_by_table,
        fk_turnover_by_table=fk_turnover_by_table,
        parsing_service=parsing_service,
        lazy_proving_store=lazy_proving_store,
    )


def load_verifier_inputs_with_anchors(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    real_row_proving_override: bool | None = None,
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    parsing_service: ParsingService | None = None,
) -> tuple[
    GraphAOntology,
    list[SourceProfile],
    list[tuple[str, Sequence[str]]],
    EvolutionLockSpec | None,
    CertifiedVaultIR | None,
    list[HorizonAssumptionSpec],
    VerifierContext,
    frozenset[str],
]:
    """Hydrate wave-scoped verifier inputs plus anchor_hub_clusters without double clustering."""
    b = _hydrate_verifier_inputs(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=wave_id,
        secret_store=secret_store,
        real_row_proving_override=real_row_proving_override,
        cdc_volatility_by_table=cdc_volatility_by_table,
        fk_turnover_by_table=fk_turnover_by_table,
        parsing_service=parsing_service,
        lazy_proving_store=False,
    )
    return (
        b.ontology,
        b.profiles,
        b.clusters,
        b.locks,
        b.prior_ir,
        b.assumptions,
        b.ctx,
        b.anchor_hub_clusters,
    )


def load_verifier_inputs(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    real_row_proving_override: bool | None = None,
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    parsing_service: ParsingService | None = None,
) -> tuple[
    GraphAOntology,
    list[SourceProfile],
    list[tuple[str, Sequence[str]]],
    EvolutionLockSpec | None,
    CertifiedVaultIR | None,
    list[HorizonAssumptionSpec],
    VerifierContext,
]:
    """Hydrate wave-scoped ontology, profiles, doc maps, OCR receipts, and VerifierContext."""
    ontology, profiles, clusters, locks, prior_ir, assumptions, ctx, _anchors = (
        load_verifier_inputs_with_anchors(
            project_service,
            runtime_store,
            workspace_root,
            project_id,
            wave_id=wave_id,
            secret_store=secret_store,
            real_row_proving_override=real_row_proving_override,
            cdc_volatility_by_table=cdc_volatility_by_table,
            fk_turnover_by_table=fk_turnover_by_table,
            parsing_service=parsing_service,
        )
    )
    return ontology, profiles, clusters, locks, prior_ir, assumptions, ctx


__all__ = [
    "VerifierInputsBundle",
    "build_initial_modeling_request",
    "build_vault_guided_view",
    "build_vault_status",
    "load_cegar_result",
    "load_conformance_and_mounts",
    "load_verifier_inputs",
    "load_verifier_inputs_for_scaling",
    "load_verifier_inputs_with_anchors",
    "load_wave_waivers_and_assumptions",
    "map_cegar_status_to_run_status",
    "persist_cegar_result",
    "prepare_resume_cegar_request",
    "resolve_evolution_lock_for_wave",
    "resolve_pre_steer_fallback",
    "resolve_registry_hub_table_ids",
    "resolve_step6_v7_tier",
    "resolve_wave_ontology_rev_id",
    "save_cegar_result",
    "save_horizon_assumption_revision",
]
