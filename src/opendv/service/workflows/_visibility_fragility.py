"""Layer 4 Stage-3 Tier-A Constraint Fragility & Tier-B V8 State Read Model."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from opendv.modeling.prompts import scan_fragility_surface
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_visibility import (
    ConstraintFragilityItem,
    EvoGuaranteeItem,
    EvoRuleId,
    VaultFragilityResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import load_source_profiles_for_wave
from opendv.service.workflows._run_adapters import list_project_runs
from opendv.service.workflows._vault_revisions import (
    load_cegar_result,
    resolve_evolution_lock_for_wave,
)
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    prepare_vault_read_context,
)
from opendv.verifier import build_evolution_lock_from_certified

_EVO_CATALOG: tuple[tuple[EvoRuleId, str, str], ...] = (
    (
        "EVO-01",
        "Add New Source Columns to New Satellite",
        "Routes additive attributes to companion/new Satellite without altering existing Hubs.",
    ),
    (
        "EVO-02",
        "Attach New Source Feeds via Multi-Source Links",
        "Links new source Systems to locked Hubs while keeping prior feeds untouched.",
    ),
    (
        "EVO-03",
        "Version Descriptive History Without Overwrites",
        "Tracks attribute changes via insert-only Satellites and load_dts.",
    ),
    (
        "EVO-04",
        "Add New Business Entities & Relationships",
        "Appends new Hubs and Links alongside locked entities with zero schema break.",
    ),
    (
        "EVO-05",
        "Isolate PII Separately for Erasure & Masking",
        "Segregates regulated columns into sat_*_pii for selective purge or masking.",
    ),
    (
        "EVO-06",
        "Split Widening Satellites Across Companion Epochs",
        "Allocates new sat_ext companion tables while freezing prior hash diffs.",
    ),
    (
        "EVO-07",
        "Rebuild PIT & Bridge Query Accelerator Views",
        "Recomputes Zone Z3 PIT/Bridge indexes from immutable Zone Z2 base tables.",
    ),
    (
        "EVO-08",
        "Refresh Zone Z4 Information Mart Views",
        "Projects updated Current & Bitemporal views without migrating historical tables.",
    ),
)


def _frag_item(
    cat: Any,
    entity: str,
    anchor: str,
    limit_s: str,
    brk: str,
    impact: str,
    fix: str,
) -> ConstraintFragilityItem:
    item_id = hashlib.sha256(f"{cat}:{entity}:{anchor}".encode()).hexdigest()[:12]
    return ConstraintFragilityItem(
        item_id=f"frag-{item_id}",
        category=cat,
        entity_name=entity,
        constraint_anchor=anchor,
        limit_summary=limit_s,
        breaking_business_shape=brk,
        impact=impact,
        recommended_fix=fix,
    )


def get_vault_fragility(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    wave_id: str | None = None,
    category: str | None = None,
    entity: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> VaultFragilityResp:
    """Return deterministic Tier-A constraint fragility, EVO-01..08, and Tier-B V8 state."""
    clean_pid, eff_limit, eff_offset, target_wave, ir_env, freshness = prepare_vault_read_context(
        project_service, project_id, wave_id=wave_id, limit=limit, offset=offset
    )
    ir = CertifiedVaultIR.model_validate(ir_env.payload)
    eff_wave_id = target_wave.wave_id if target_wave else wave_id
    _, loaded_profiles = load_source_profiles_for_wave(
        project_service, clean_pid, wave_id=eff_wave_id
    )
    profiles = [p for p in loaded_profiles if p.tables]
    locks = resolve_evolution_lock_for_wave(project_service, clean_pid, eff_wave_id, None)
    eff_locks = locks or build_evolution_lock_from_certified(ir)
    surf = scan_fragility_surface(ir, profiles, eff_locks)

    items: list[ConstraintFragilityItem] = []
    for raw in surf.hub_bks:
        ename = raw.split("(", 1)[0].removeprefix("LOCKED:")
        if "TIER_1" in raw:
            continue
        items.append(
            _frag_item(
                "HUB_KEY_TIER",
                ename,
                raw,
                "Hub BK tier allows source-scoped/changeable key assumption.",
                "Multi-region or merged source systems assign colliding identifiers.",
                "Requires crosswalk SAL tables instead of unified Hub grain later.",
                "Promote Hub BK to TIER_1_GLOBAL_STANDARD with BKCC scope if global.",
            )
        )
    for raw in surf.single_active_sats:
        ename = raw.split("->", 1)[0]
        items.append(
            _frag_item(
                "SINGLE_ACTIVE_SAT",
                ename,
                raw,
                "Single-row per (parent_hk, load_dts) without child dependent key.",
                "Source begins sending multiple active rows per timestamp (1:N child grain).",
                "Primary key violations on load; requires creating a new MAS table.",
                "Convert or pair with a Multi-Active Satellite (MAS) + CDK if multiplicity grows.",
            )
        )
    for raw in surf.link_arities:
        ename = raw.split("[", 1)[0]
        items.append(
            _frag_item(
                "LINK_ARITY",
                ename,
                raw,
                "Link grain and participant list locked upon release seal.",
                "Business process adds an extra participant Hub to the same event.",
                "Cannot alter locked Link grain in place; requires a new extended Link.",
                "Verify unit-of-work participants before sealing this wave.",
            )
        )
    for raw in surf.narrow_numeric_cols:
        ename, col = ([*raw.split(".", 1), ""])[:2]
        items.append(
            _frag_item(
                "NUMERIC_PRECISION",
                ename,
                col or raw,
                "Narrow INT32 or narrow Decimal precision limit.",
                "Transaction volumes or currency values exceed configured precision bounds.",
                "Numeric overflow during downstream inserts.",
                "Widen numeric attributes to INT64 or DECIMAL(38, 10) before seal.",
            )
        )
    for ename in surf.bitemporal_gaps:
        items.append(
            _frag_item(
                "BITEMPORAL_GAP",
                ename,
                "load_dts",
                "Tracks system ingestion time only (no business effective date).",
                "Late-arriving or backdated corrections must reconstruct as-of business dates.",
                "Cannot distinguish business effective date from arrival timestamp.",
                "Enable bitemporal applied_dts_col or ESAT intervals where backdating occurs.",
            )
        )
    for raw in surf.candidate_alt_bks:
        ename = raw.split(".", 1)[0]
        items.append(
            _frag_item(
                "DEMOTED_NATURAL_KEY",
                ename,
                raw,
                "Strong external identifier (e.g. ISIN/LEI/CIK) left out of Hub BK.",
                (
                    "Downstream feeds join only on the standard external code "
                    "rather than surrogate ID."
                ),
                "Forces costly lookup joins in downstream marts.",
                "Evaluate promoting the natural key or adding a SAME_AS crosswalk Link.",
            )
        )
    for ref in ir.reference_tables:
        if ref.codes:
            items.append(
                _frag_item(
                    "CLOSED_ENUM",
                    ref.ref_name,
                    ref.code_col,
                    f"Reference enum fixed at {len(ref.codes)} known codes.",
                    "Upstream systems introduce unmapped status or category codes.",
                    "Unrecognized codes route to default/unknown buckets unless extended.",
                    "Confirm code list coverage or add additive code handling in next wave.",
                )
            )

    safe_absorptions = [
        EvoGuaranteeItem(
            evo_id=eid,
            title=title,
            mechanism=mech,
            applies_to_entities=(
                [s.sat_name for s in ir.satellites[:5]]
                if eid in ("EVO-01", "EVO-03", "EVO-06")
                else [h.hub_name for h in ir.hubs[:5]]
            ),
        )
        for eid, title, mech in _EVO_CATALOG
    ]

    step6_runs = list_project_runs(
        runtime_store, clean_pid, step="step6", project_service=project_service
    )
    matched_verdict = None
    matched_run_id: str | None = None
    for rs in step6_runs:
        res = load_cegar_result(runtime_store, clean_pid, rs.run_id)
        if res is not None and res.wave_number == ir.wave_number:
            matched_verdict = res.v8_verdict
            matched_run_id = rs.run_id
            break
    if matched_run_id is None and step6_runs:
        matched_run_id = step6_runs[0].run_id

    if target_wave is not None and target_wave.status == "SEALED":
        v8_status: Literal["AVAILABLE", "NOT_RUN", "EXPIRED_RUNTIME", "LOCKED_SEALED"] = (
            "LOCKED_SEALED"
        )
    elif matched_verdict is not None:
        v8_status = "AVAILABLE"
    elif matched_run_id is not None:
        v8_status = "NOT_RUN"
    else:
        v8_status = "EXPIRED_RUNTIME"

    facets: dict[str, dict[str, int]] = {"category": {}, "entity_name": {}}
    q_clean = (q or "").strip().lower()
    filtered: list[ConstraintFragilityItem] = []
    for item in items:
        facets["category"][item.category] = facets["category"].get(item.category, 0) + 1
        facets["entity_name"][item.entity_name] = facets["entity_name"].get(item.entity_name, 0) + 1
        if category and item.category != category.upper():
            continue
        if entity and item.entity_name != entity:
            continue
        if (
            q_clean
            and q_clean not in item.entity_name.lower()
            and q_clean not in item.limit_summary.lower()
            and q_clean not in item.constraint_anchor.lower()
        ):
            continue
        filtered.append(item)

    page_meta, sliced = build_page_meta(filtered, limit=eff_limit, offset=eff_offset, facets=facets)
    return VaultFragilityResp(
        freshness=freshness,
        page=page_meta,
        items=sliced,
        safe_absorptions=safe_absorptions,
        tier_b_v8_status=v8_status,
        v8_run_id=matched_run_id,
        v8_verdict=matched_verdict,
    )
