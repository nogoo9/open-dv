"""L1 deterministic IR codemod orchestrator (S6-03, Alg A.1-A.4, A.9a, Bucket A, Z0-Z4).

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from opendv.models.business_vault import DraftMartViewSpec
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import GraphAOntology
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR, PredicateNode
from opendv.models.vault_ir_certified import CertifiedVaultIR, RefTableSpec
from opendv.models.wire_dtos_vault import BucketAOperatorCall
from opendv.verifier._l1_alg_a1 import (
    L1CodemodOptions,
    apply_alg_a1_satellite_split,
    widen_unlocked_narrow_numerics,
)
from opendv.verifier._l1_bucket_a import apply_bucket_a_operators
from opendv.verifier._l1_delta_overlay import (
    collect_mounted_and_ports,
    merge_mounted_contracts,
    merge_staging_specs,
    overlay_delta_onto_prior_ir,
)
from opendv.verifier._l1_drift_and_bucket_a import apply_alg_a9a_schema_drift
from opendv.verifier._l1_promote import promote_draft_to_certified
from opendv.verifier._l1_rules_alg import (
    apply_alg_a2_ref_demotion,
    apply_alg_a3_esat_and_mas,
    apply_alg_a4_bkcc_and_sparse_fks,
)
from opendv.verifier._l1_shard_triage import (
    build_entity_shard_provenance_map,
    inject_unresolved_triage,
    merge_draft_shards,
    validate_frozen_shared_hub_keys,
)
from opendv.verifier.ports import BucketAExecutionResult


def _draft_digest(draft: DraftVaultIR) -> str:
    return sha256_jcs(draft.model_dump(mode="json"))


def compile_l1_options_from_preferences(
    preferences: ModelingPreferences,
    justifications: Sequence[AntiPatternJustification] = (),
    *,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    base_options: L1CodemodOptions | None = None,
) -> L1CodemodOptions:
    """Compile deterministic L1CodemodOptions from flat Tier-1 ModelingPreferences."""
    _ = fk_turnover_by_table
    base = base_options or L1CodemodOptions()
    max_enum = 20 if preferences.low_cardinality_strategy == "auto_ref_table" else 0
    allow_t_lnk = preferences.link_cardinality_strategy == "allow_transactional_links"
    waived_ap007 = frozenset(
        j.entity_name for j in justifications if j.rule_id == "DV-AP-007"
    )
    waived_ap008 = frozenset(
        j.entity_name for j in justifications if j.rule_id == "DV-AP-008"
    )
    return replace(
        base,
        max_enum_cardinality=max_enum,
        allow_transactional_links=allow_t_lnk,
        esat_mode=preferences.esat_on_mutable_links,
        esat_turnover_threshold=0.05,
        multi_source_hub_strategy=preferences.multi_source_hub_strategy,
        waived_ap007_entities=waived_ap007,
        waived_ap008_entities=waived_ap008,
    )


def _slice_profiles_for_delta(
    profiles: Sequence[SourceProfile],
    draft: DraftVaultIR,
    dirty_table_ids: Sequence[str],
) -> list[SourceProfile]:
    """Restrict SourceProfiles to dirty tables and tables referenced by draft."""
    allowed = set(dirty_table_ids)
    for sp in draft.staging_specs:
        allowed.add(sp.table_id)
    for h in draft.hubs:
        allowed.update(sb.table_id for sb in h.source_bindings)
        allowed.update(bk.table_id for bk in h.business_keys)
    for lnk in draft.links:
        allowed.update(sb.table_id for sb in lnk.source_bindings)
    for s in draft.satellites:
        allowed.update(sb.table_id for sb in s.source_bindings)
    sliced: list[SourceProfile] = []
    for prof in profiles:
        tables = [t for t in prof.tables if t.table_id in allowed]
        if tables:
            sliced.append(prof.model_copy(update={"tables": tables}))
    return sliced


def run_l1_codemods(
    draft: DraftVaultIR,
    *,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    bucket_a_ops: Sequence[BucketAOperatorCall] = (),
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    entity_count_overrides: Mapping[str, int] | None = None,
    options: L1CodemodOptions | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    max_passes: int = 3,
    dirty_table_ids: Sequence[str] | None = None,
    draft_marts: Sequence[DraftMartViewSpec] = (),
) -> tuple[DraftVaultIR, CertifiedVaultIR, BucketAExecutionResult | None]:
    """Run S6-03 triage, optional Bucket A ops, 3-pass L1 fixpoint, and Z0-Z4 promotion.

    Pass order inside each bounded iteration (max_passes=3):
        A.9a -> A.4 -> A.2 -> A.3 -> A.1
    """
    eff_profiles: Sequence[SourceProfile] = (
        _slice_profiles_for_delta(profiles, draft, dirty_table_ids)
        if dirty_table_ids
        else profiles
    )
    eff_ontology = ontology
    if dirty_table_ids and ontology is not None and ontology.column_exclusions:
        allowed_tids = {t.table_id for p in eff_profiles for t in p.tables}
        eff_ontology = ontology.model_copy(
            update={
                "column_exclusions": [
                    ex for ex in ontology.column_exclusions if ex.table_id in allowed_tids
                ]
            }
        )
    if modeling_preferences is not None:
        opts = compile_l1_options_from_preferences(
            modeling_preferences,
            draft.justifications,
            fk_turnover_by_table=fk_turnover_by_table,
            base_options=options,
        )
    else:
        opts = options or L1CodemodOptions()
    working = inject_unresolved_triage(draft, eff_profiles, ontology=eff_ontology)

    bucket_res: BucketAExecutionResult | None = None
    protected_split_sats: set[str] = set()
    if bucket_a_ops:
        bucket_res = apply_bucket_a_operators(working, bucket_a_ops, locks)
        working = bucket_res.draft_ir
        for call in bucket_a_ops:
            if call.operator == "SPLIT_HIGH_FREQ_OR_PII_SAT":
                if call.sat_name:
                    protected_split_sats.add(call.sat_name)
                new_sn = call.params.get("new_sat_name", "").strip()
                if new_sn:
                    protected_split_sats.add(new_sn)

    all_refs: dict[str, RefTableSpec] = {}
    link_filters: dict[str, PredicateNode] = {}
    z1_overrides: dict[str, dict[str, str]] = {}

    passes = max(1, min(max_passes, 3))
    for _ in range(passes):
        before_sha = _draft_digest(working)

        working, pass_z1 = apply_alg_a9a_schema_drift(
            working, locks, prior_ir=prior_ir, profiles=eff_profiles
        )
        for tbl_id, mapping in pass_z1.items():
            z1_overrides.setdefault(tbl_id, {}).update(mapping)

        working, pass_filters = apply_alg_a4_bkcc_and_sparse_fks(
            working, eff_profiles, locks, options=opts
        )
        link_filters.update(pass_filters)

        working, pass_refs = apply_alg_a2_ref_demotion(
            working,
            eff_profiles,
            eff_ontology,
            locks,
            max_enum_cardinality=opts.max_enum_cardinality,
        )
        for ref in pass_refs:
            all_refs[ref.ref_name] = ref

        working = apply_alg_a3_esat_and_mas(
            working,
            fk_turnover_by_table,
            profiles=eff_profiles,
            options=opts,
        )

        working = apply_alg_a1_satellite_split(
            working,
            eff_profiles,
            locks,
            options=opts,
            cdc_volatility_by_table=cdc_volatility_by_table,
            entity_count_overrides=entity_count_overrides,
            protected_sat_names=protected_split_sats,
        )
        working = widen_unlocked_narrow_numerics(
            working,
            locks,
            prior_ir=prior_ir,
            options=opts,
        )

        if _draft_digest(working) == before_sha:
            break

    certified = promote_draft_to_certified(
        working,
        profiles=eff_profiles,
        locks=locks,
        prior_ir=prior_ir,
        ref_tables=[all_refs[k] for k in sorted(all_refs.keys())],
        link_filters=link_filters,
        z1_lineage_overrides=z1_overrides,
        dedup_order_cols_by_sat=bucket_res.dedup_order_cols_by_sat if bucket_res else None,
        draft_marts=draft_marts,
    )
    return working, certified, bucket_res


__all__ = [
    "L1CodemodOptions",
    "apply_bucket_a_operators",
    "build_entity_shard_provenance_map",
    "collect_mounted_and_ports",
    "compile_l1_options_from_preferences",
    "inject_unresolved_triage",
    "merge_draft_shards",
    "merge_mounted_contracts",
    "merge_staging_specs",
    "overlay_delta_onto_prior_ir",
    "promote_draft_to_certified",
    "run_l1_codemods",
    "validate_frozen_shared_hub_keys",
]
