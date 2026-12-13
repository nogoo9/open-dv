"""Active learning acquisition ranking, sibling deduplication, and online domain calibration."""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Final, Literal

from opendv.grounding.kernel._calibration_helpers import normalize_column_tokens
from opendv.grounding.kernel._conformal import compute_split_conformal_quantile
from opendv.models.diagnostics import ClarificationQuestion, HorizonOptionSpec
from opendv.models.enrichment import StewardControlLevel
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ColumnEvidence,
    ColumnGroundingResult,
    GroundingRequest,
    GroundingResponse,
)
from opendv.models.grounding_spi import CalibrationParams
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.pii_tokenizer import (
    detect_pii_in_column_name,
    find_pii_spans,
    has_redacted_placeholder,
    strip_pii_spans,
)
from opendv.models.project import ConceptMemorySpec, RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.wire_dtos_vault import GuidedDecisionCard
from opendv.project.core.service import ProjectService
from opendv.service._guided_cards import build_clarification_card
from opendv.service._guided_errors import contains_forbidden_jargon, sanitize_with_inline_glosses

StructuralRoleKind = Literal["pk_or_determinant", "fk_or_aind", "descriptive"]

STRUCTURAL_ROLE_WEIGHTS: Final[dict[StructuralRoleKind, float]] = {
    "pk_or_determinant": 3.0, "fk_or_aind": 2.0, "descriptive": 1.0,
}
MIN_ONLINE_CALIBRATION_LABELS: Final[int] = 10
_PRESCREEN_CATS: Final[frozenset[str]] = frozenset({"system_audit_metadata", "technical_surrogate"})
_Occ = tuple[
    float, float, str, str, ColumnGroundingResult, tuple[str, ...], bool, StructuralRoleKind, float
]


@dataclass(frozen=True, slots=True)
class ActiveLearningCandidate:
    """Ranked, deduplicated active-learning hold item paired with jargon-free UI cards."""

    question_id: str
    representative_table_id: str
    representative_column_name: str
    normalized_stem: tuple[str, ...]
    conformal_set_ids: tuple[str, ...]
    null_in_conformal_set: bool
    structural_role: StructuralRoleKind
    structural_weight: float
    entropy_bits: float
    utility: float
    grouped_columns: tuple[tuple[str, str], ...]
    option_uri_by_id: dict[str, str | None]
    question: ClarificationQuestion
    decision_card: GuidedDecisionCard


def _fnonneg(v: float, dflt: float = 0.0) -> float:
    return max(0.0, float(v)) if (not isinstance(v, bool) and math.isfinite(v)) else dflt


def compute_predictive_entropy_bits(
    probabilities: Sequence[float], no_match_probability: float,
) -> float:
    """Compute Shannon entropy H(p_hat) in bits over normalized simplex probabilities."""
    cp = [_fnonneg(p) for p in probabilities]
    pn = _fnonneg(no_match_probability)
    pr = max(0.0, 1.0 - pn - sum(cp))
    mass = [*cp, pn, *([pr] if pr > 1e-12 else ())]
    if (tot := sum(mass)) <= 0.0:
        return 0.0
    h = 0.0
    for m in mass:
        if m > 0.0:
            q = m / tot
            h -= q * math.log2(q)
    return max(0.0, h)


def _match_spec(specs: AbstractSet[tuple[str, str] | str], tkeys: set[str], clow: str) -> bool:
    for item in specs:
        if isinstance(item, tuple) and len(item) == 2:
            if item[0].strip().lower() in tkeys and item[1].strip().lower() == clow:
                return True
        elif isinstance(item, str) and item.strip().lower() == clow:
            return True
    return False


def resolve_structural_role(
    table_id: str,
    column_name: str,
    *,
    col_evidence: ColumnEvidence | None = None,
    col_profile: ColumnProfile | None = None,
    table_profile: TableProfile | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    rfd_determinant_columns: AbstractSet[tuple[str, str] | str] = frozenset(),
    aind_dependent_columns: AbstractSet[tuple[str, str] | str] = frozenset(),
) -> tuple[StructuralRoleKind, float]:
    """Classify column structural role and return (role_kind, structural_weight)."""
    clow = column_name.strip().lower()
    tkeys = {table_id.strip().lower()}
    if table_profile is not None:
        tkeys.update(
            {table_profile.table_id.strip().lower(), table_profile.table_name.strip().lower()}
        )
    tkeys.discard("")

    is_pk = (col_evidence is not None and col_evidence.is_pk) or (
        col_profile is not None and col_profile.is_pk
    )
    in_rfd = any(
        str(d).strip().lower() == clow
        for cl in (getattr(table_profile, "approx_fd_clusters", ()) or ())
        for d in (getattr(cl, "determinant_cols", ()) or ())
    )
    if is_pk or in_rfd or _match_spec(rfd_determinant_columns, tkeys, clow):
        return ("pk_or_determinant", STRUCTURAL_ROLE_WEIGHTS["pk_or_determinant"])

    has_fk = (col_evidence is not None and bool((col_evidence.fk_ref or "").strip())) or (
        col_profile is not None and bool((col_profile.fk_ref or "").strip())
    )
    in_ov = any(
        ov.confidence_tier != "LOW_SUPPRESSED"
        and ov.left_table_id.strip().lower() in tkeys
        and any(
            str(lc).strip().lower() == clow
            for lc in (ov.left_cols or ([ov.left_col] if ov.left_col else [])) if lc
        )
        for ov in containment_overlaps
    )
    if has_fk or in_ov or _match_spec(aind_dependent_columns, tkeys, clow):
        return ("fk_or_aind", STRUCTURAL_ROLE_WEIGHTS["fk_or_aind"])
    return ("descriptive", STRUCTURAL_ROLE_WEIGHTS["descriptive"])


def compute_acquisition_utility(
    conformal_set_size: int, entropy_bits: float, structural_weight: float,
) -> float:
    """Compute U(x) = w_struct(x) * (log2(max(1, |C_{1-alpha}(x)|)) + max(0.0, H(p_hat)))."""
    return _fnonneg(structural_weight, 1.0) * (
        math.log2(max(1, int(conformal_set_size))) + _fnonneg(entropy_bits)
    )


def _clean_text(text: str, *, col_name: str, fallback: str) -> str:
    return sanitize_with_inline_glosses(
        strip_pii_spans(text, col_name=col_name, strip_placeholders=True), fallback=fallback
    )


def _safe_samples(res: ColumnGroundingResult) -> list[str]:
    p = res.inferred_value_profile
    if p.pii_tags or p.shape.pii_suppressed or detect_pii_in_column_name(res.column_name):
        return []
    out: list[str] = []
    for raw in p.shape.observed_enum_values:
        val = str(raw).strip()
        if (
            val and not has_redacted_placeholder(val) and not contains_forbidden_jargon(val)
            and not find_pii_spans(val, col_name=res.column_name, include_redacted_leaks=True)
        ):
            out.append(val)
            if len(out) >= 5:
                break
    return out


def _build_hold_card(
    res: ColumnGroundingResult, set_ids: tuple[str, ...], role: StructuralRoleKind,
    weight: float, util: float, qid: str, grouped: tuple[tuple[str, str], ...],
    scope_tables: list[str],
) -> tuple[dict[str, str | None], ClarificationQuestion, GuidedDecisionCard]:
    cn = res.column_name
    ccol = _clean_text(cn.replace("_", " "), col_name=cn, fallback="this column")
    by_id = {ch.entry_id: ch for ch in res.choices}
    if (rej := res.best_rejected_candidate) is not None:
        by_id.setdefault(rej.entry_id, rej)
    cands = list(set_ids) if set_ids else [ch.entry_id for ch in res.choices]
    opts: list[HorizonOptionSpec] = []
    umap: dict[str, str | None] = {}
    for idx, eid in enumerate(cands, 1):
        cm = by_id.get(eid)
        lbl = _clean_text(
            cm.label if cm is not None else eid.rsplit("/", 1)[-1].rsplit(":", 1)[-1],
            col_name=cn, fallback=f"Term {idx}",
        )
        prob = f" ({cm.confidence.point:.0%} match)" if cm is not None else ""
        oid = f"opt_{idx}"
        umap[oid] = eid
        opts.append(HorizonOptionSpec(
            option_id=oid, label=lbl, description=f"Map '{ccol}' to '{lbl}'{prob}.",
            implications=f"Standardizes '{ccol}' under '{lbl}'.",
        ))
    if not opts:
        umap["define_custom"] = None
        opts.append(HorizonOptionSpec(
            option_id="define_custom", label="Keep as custom field",
            description=f"Retain '{ccol}' as a domain-specific term.",
            implications=f"Tracks '{ccol}' without a prebuilt match.",
        ))
    umap["none_of_these"] = None
    opts.append(HorizonOptionSpec(
        option_id="none_of_these", label="None of these",
        description=f"Exclude suggested terms for '{ccol}'.",
        implications="Marks this field unmapped to the proposed concepts.",
    ))
    q = ClarificationQuestion(
        question_id=qid, concept_name=ccol, title=f"Confirm meaning of '{ccol}'",
        prompt=f"Confirm which term describes '{ccol}' across {len(scope_tables)} table(s).",
        sample_rows=_safe_samples(res),
        impact_if_locked="Defines how this field is grouped across future loads.",
        recommended_answer=opts[0].option_id, options=opts, source_agent="survey",
        risk_category=role, reversibility="HIGH_LOCK_IN" if weight >= 2.0 else "REVERSIBLE",
        rationale=f"Priority {util:.2f} across {len(grouped)} field(s).",
        scope_tables=scope_tables, scope_concepts=list(set_ids),
    )
    return umap, q, build_clarification_card(q, source_step="step4")


def rank_active_learning_holds(
    response: GroundingResponse, *, table_profiles: Sequence[TableProfile] = (),
    request: GroundingRequest | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    rfd_determinant_columns: AbstractSet[tuple[str, str] | str] = frozenset(),
    aind_dependent_columns: AbstractSet[tuple[str, str] | str] = frozenset(),
    budget_b: int = 5, steward_control: StewardControlLevel = "all",
    answered_question_ids: AbstractSet[str] = frozenset(),
) -> list[ActiveLearningCandidate]:
    """Rank, deduplicate across sibling columns, and emit top-B jargon-free hold cards."""
    if steward_control == "off" or budget_b <= 0:
        return []
    tp_map: dict[str, TableProfile] = {}
    cp_map: dict[tuple[str, str], ColumnProfile] = {}
    for tp in table_profiles:
        for tk in (tp.table_id, tp.table_name):
            if tk:
                tp_map[tk] = tp_map[tl := tk.strip().lower()] = tp
                for cp in tp.columns:
                    cp_map[(tl, cp.col_name.strip().lower())] = cp
    ev_map: dict[tuple[str, str], ColumnEvidence] = {}
    overlaps = list(containment_overlaps)
    if request is not None:
        for tbl in request.tables:
            overlaps.extend(tbl.containment_hints)
            for tk in (tbl.table_id or "", tbl.table_name):
                if tk:
                    tl = tk.strip().lower()
                    for col in tbl.columns:
                        ev_map[(tl, col.column_name.strip().lower())] = col

    groups: dict[tuple[tuple[str, ...], frozenset[str], bool], list[_Occ]] = {}
    for tbl_res in response.tables:
        tid = tbl_res.table_id or tbl_res.table_name
        t_low, tn_low = tid.strip().lower(), tbl_res.table_name.strip().lower()
        t_prof = tp_map.get(tid) or tp_map.get(t_low) or tp_map.get(tn_low)
        for cr in tbl_res.columns:
            if cr.status == "NO_MATCH" and cr.no_match_category in _PRESCREEN_CATS:
                continue
            hc = (
                cr.conformal_quantile_used is not None
                or bool(cr.conformal_set_ids) or cr.null_in_conformal_set
            )
            s_ids = tuple(cr.conformal_set_ids) if hc else tuple(c.entry_id for c in cr.choices)
            null_in = (
                bool(cr.null_in_conformal_set) if hc
                else (cr.status == "NO_MATCH" or cr.no_match_probability >= 0.25)
            )
            ssz = len(s_ids) + (1 if null_in else 0)
            if cr.status == "MATCHED" and cr.review_reason is None and ssz <= 1:
                continue
            clow = cr.column_name.strip().lower()
            role, w = resolve_structural_role(
                tid, cr.column_name,
                col_evidence=ev_map.get((t_low, clow)) or ev_map.get((tn_low, clow)),
                col_profile=cp_map.get((t_low, clow)) or cp_map.get((tn_low, clow)),
                table_profile=t_prof, containment_overlaps=overlaps,
                rfd_determinant_columns=rfd_determinant_columns,
                aind_dependent_columns=aind_dependent_columns,
            )
            if steward_control == "structural" and w < 2.0:
                continue
            ent = compute_predictive_entropy_bits(
                [c.confidence.point for c in cr.choices], cr.no_match_probability
            )
            util = compute_acquisition_utility(ssz, ent, w)
            stem = tuple(normalize_column_tokens(cr.column_name, archetype=None)) or (clow,)
            groups.setdefault((stem, frozenset(s_ids), null_in), []).append(
                (util, w, tid, cr.column_name, cr, s_ids, null_in, role, ent)
            )

    out: list[ActiveLearningCandidate] = []
    for (stem, set_fset, null_in), occs in groups.items():
        occs.sort(key=lambda o: (-o[0], -o[1], o[2], o[3]))
        util, w, tid, cname, cr, s_ids, _, role, ent = occs[0]
        digest = sha256_jcs({"stem": list(stem), "cset": sorted(set_fset), "null": null_in})
        qid = f"hold-al-{digest[:12]}"
        if qid in answered_question_ids:
            continue
        grouped = tuple(sorted({(o[2], o[3]) for o in occs}))
        umap, q, card = _build_hold_card(
            cr, s_ids, role, w, util, qid, grouped, sorted({o[2] for o in occs})
        )
        out.append(ActiveLearningCandidate(
            qid, tid, cname, stem, s_ids, null_in, role, w, ent, util, grouped, umap, q, card,
        ))
    out.sort(key=lambda x: (
        -x.utility, -x.structural_weight, -len(x.grouped_columns),
        x.representative_table_id, x.representative_column_name,
    ))
    return out[: max(0, budget_b)]


def _resolve_steward_prob(
    uri: str | None, res: ColumnGroundingResult | None,
    probs: Mapping[str, float] | None, nm_prob: float,
) -> float:
    if uri is None:
        raw = res.no_match_probability if res is not None else nm_prob
    else:
        found = (
            next((c.confidence.point for c in res.choices if c.entry_id == uri), None)
            if res else None
        )
        rej = res.best_rejected_candidate if res else None
        if found is None and rej and rej.entry_id == uri:
            found = rej.confidence.point
        raw = found if found is not None else (probs.get(uri, 0.0) if probs is not None else 0.0)
    return min(1.0, _fnonneg(raw))


def _persist_observation(ps: ProjectService, pid: str, spec: ConceptMemorySpec) -> None:
    thash = sha256_jcs({"term": spec.term.lower()})[:8]
    rkey, rid = f"MEM-{thash}", f"rev-mem-{thash}-{uuid.uuid4().hex[:8]}"
    payload = spec.model_dump(mode="json")
    with ps.project_lock(pid):
        epoch = ps.get_project_view(pid).lease_fence_epoch
        prior_id: str | None = None
        try:
            prior_id = ps.get_artifact(
                pid, kind=ArtifactKind.CONCEPT_MEMORY, key=rkey, include_payload=False
            ).revision_id
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
        op = ArtifactWriteOp(
            revision_id=rid, kind=ArtifactKind.CONCEPT_MEMORY, key=rkey, parent_rev_id=prior_id,
            content_sha256=sha256_jcs(payload), payload=payload,
            metadata=RevisionMetadata(actor="human", reason=f"active_learning:{spec.state}"),
        )
        ps.commit_changeset(ProjectChangeSet(
            project_id=pid, required_lease_epoch=epoch, artifact_writes=[op],
            expected_revisions={f"{ArtifactKind.CONCEPT_MEMORY}:{rkey}": prior_id},
        ))


def record_steward_calibration_observation(
    term: str,
    chosen_concept_uri: str | None,
    *,
    col_result: ColumnGroundingResult | None = None,
    candidate_probabilities: Mapping[str, float] | None = None,
    no_match_probability: float = 0.0,
    domain_key: str | None = None,
    project_service: ProjectService | None = None,
    project_id: str | None = None,
) -> ConceptMemorySpec:
    """Record steward nonconformity score s_obs = 1 - p_hat and persist ConceptMemorySpec."""
    p_hat = _resolve_steward_prob(
        chosen_concept_uri, col_result, candidate_probabilities, no_match_probability
    )
    spec = ConceptMemorySpec(
        term=term.strip(),
        state="PINNED" if chosen_concept_uri else "MUTED",
        concept_uri=chosen_concept_uri,
        observed_nonconformity_score=round(min(1.0, max(0.0, 1.0 - p_hat)), 6),
        predicted_probability_at_label=round(p_hat, 6),
        calibration_domain_key=domain_key,
    )
    if project_service is not None and project_id is not None and project_id.strip():
        _persist_observation(project_service, project_id.strip(), spec)
    return spec


def extract_domain_calibration_scores(
    memories: Sequence[ConceptMemorySpec], *, domain_key: str | None = None,
) -> tuple[float, ...]:
    """Collect finite nonconformity scores in [0.0, 1.0] for domain_key from ConceptMemorySpecs."""
    out: list[float] = []
    for m in memories:
        if domain_key is not None and m.calibration_domain_key != domain_key:
            continue
        if (
            (s := m.observed_nonconformity_score) is not None
            and math.isfinite(s)
            and 0.0 <= s <= 1.0
        ):
            out.append(float(s))
        out.extend(
            float(v) for v in m.calibration_buffer_scores if math.isfinite(v) and 0.0 <= v <= 1.0
        )
    return tuple(out)


def derive_domain_calibration_params(
    base_params: CalibrationParams,
    memories: Sequence[ConceptMemorySpec],
    *,
    domain_key: str | None = None,
    alpha: float | None = None,
    min_labels: int = MIN_ONLINE_CALIBRATION_LABELS,
) -> CalibrationParams:
    """Recompute domain-local q_hat once >= min_labels steward observations accumulate."""
    scores = extract_domain_calibration_scores(memories, domain_key=domain_key)
    if len(scores) < min_labels:
        return base_params
    eff_alpha = float(alpha) if alpha is not None else float(base_params.conformal_alpha)
    return base_params.model_copy(update={
        "conformal_alpha": eff_alpha,
        "conformal_quantile": compute_split_conformal_quantile(scores, eff_alpha),
        "conformal_calibration_scores": scores,
    })


__all__ = [
    "MIN_ONLINE_CALIBRATION_LABELS",
    "STRUCTURAL_ROLE_WEIGHTS",
    "ActiveLearningCandidate",
    "StructuralRoleKind",
    "compute_acquisition_utility",
    "compute_predictive_entropy_bits",
    "derive_domain_calibration_params",
    "extract_domain_calibration_scores",
    "rank_active_learning_holds",
    "record_steward_calibration_observation",
    "resolve_structural_role",
]
