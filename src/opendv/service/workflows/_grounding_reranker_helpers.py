"""Extracted identifier, attribute, FK, triage, and assignment-matching helpers for reranking."""

from __future__ import annotations

import re
from collections.abc import Sequence
from collections.abc import Set as AbstractSet

from opendv.grounding.kernel.pii_core import RE_PII_COLUMN, strip_pii_spans
from opendv.grounding.structured.steward_context import FOREIGN_ROLE_PREFIXES
from opendv.models.diagnostics import ClarificationQuestion, KeyTierEnum
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import ColumnGroundingResult, SemanticContext, TableGroundingResult
from opendv.models.grounding_spi import RerankColumnPacket, TableRerankAssignment
from opendv.models.ontology import ConceptAttribute
from opendv.models.sources import ColumnProfile
from opendv.models.vault_ir import map_sql_to_portable_type
from opendv.service._guided_errors import FORBIDDEN_GUIDED_JARGON
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE

_PII_EX = re.compile(r"(?i)(?:national_?id|bank_?account|cc_?pan)")
_ANCHOR_ARCHETYPES = frozenset({"entity", "agreement", "event_occurrence", "party_role"})
_T1 = ("LEI", "ISIN", "FIGI", "BIC", "MIC", "IBAN")
_T2 = ("CUSIP", "CIK", "SEDOL", "ABA")
_ENUM_SUF = ("_code", "_cd", "_status", "_type", "_tier", "_grade")

_ColPair = tuple[ColumnGroundingResult, ColumnProfile | None]
_ColMap = dict[str, list[_ColPair]]
_StrMap = dict[str, list[str]]


def _aef(msg: str) -> OpenDVError:
    return OpenDVError(msg, error_code=ErrorCode.AGENT_EXECUTION_FAILED)


def slugify_identifier(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.strip().lower()).strip("_") or "item"


def pascal_identifier(s: str) -> str:
    return "".join(w.capitalize() for w in re.split(r"[^A-Za-z0-9]+", s) if w) or "Concept"


def scrub_jargon_and_pii(s: str, cn: str | None = None) -> str:
    return FORBIDDEN_GUIDED_JARGON.sub(
        "business field", strip_pii_spans(s, col_name=cn, strip_placeholders=True)
    ).strip()


def is_pii_column_result(c: ColumnGroundingResult, cp: ColumnProfile | None) -> bool:
    t = c.choices[0] if c.choices else None
    hint_is_pii = bool(
        t
        and t.semantic_context.pii_category_hint
        and t.semantic_context.archetype not in _ANCHOR_ARCHETYPES
    )
    return bool(
        c.inferred_value_profile.pii_tags
        or (cp and cp.pii_tags)
        or hint_is_pii
        or RE_PII_COLUMN.search(c.column_name)
        or _PII_EX.search(c.column_name)
    )


def is_foreign_fk_column(
    cn: str,
    cp: ColumnProfile | None,
    ent: str | None = None,
    curi: str | None = None,
    *,
    containment_fk_cols: AbstractSet[str] = frozenset(),
    allow_role_prefix: bool = True,
) -> bool:
    """Detect FK columns using precedence: fk_ref > containment > hierarchy > role prefix."""
    if cp and cp.fk_ref:
        return True
    lo = cn.strip().lower()
    if lo in {c.strip().lower() for c in containment_fk_cols}:
        return True
    if lo.startswith(("parent_", "ultimate_", "manager_")):
        return True
    if not allow_role_prefix:
        return False
    return (
        not (cp and cp.is_pk)
        and lo.startswith(FOREIGN_ROLE_PREFIXES)
        and not (ent and curi and ent == curi)
    )


def looks_like_enum_column(
    c: ColumnGroundingResult,
    cp: ColumnProfile | None,
    *,
    allow_pk: bool = False,
) -> bool:
    t = c.choices[0] if c.choices else None
    if t and (t.entry_kind == "enumeration" or t.semantic_context.archetype == "code_classifier"):
        return True
    if (
        c.column_name.strip().lower().endswith(_ENUM_SUF)
        and cp
        and cp.distinct_count_est <= 25
        and (allow_pk or not cp.is_pk)
    ):
        return True
    vals = c.inferred_value_profile.shape.observed_enum_values
    return bool(vals and len(vals) <= 25 and (allow_pk or not (cp and cp.is_pk)))


def resolve_key_authority(
    cn: str,
    sem: SemanticContext | None,
) -> tuple[KeyTierEnum, str | None, str]:
    au, parts = ((sem.standard_authority or "").upper() if sem else ""), cn.upper().split("_")
    for k in _T1:
        if k in au or k in parts:
            return ("TIER_1_GLOBAL_STANDARD", "GLOBAL", au or k)
    for k in _T2:
        if k in au or k in parts:
            return ("TIER_2_ENTERPRISE_SOR", au or k, au or k)
    if sem and sem.identifier_scope == "global_standard":
        return ("TIER_1_GLOBAL_STANDARD", "GLOBAL", au or "GLOBAL")
    if sem and sem.identifier_scope == "enterprise_sor":
        return ("TIER_2_ENTERPRISE_SOR", au or "SOR", au or "SOR")
    return ("TIER_3_LOCAL_SCOPED", None, au or "LOCAL")


def build_projected_attribute(
    c: ColumnGroundingResult,
    cp: ColumnProfile | None,
    *,
    is_bk: bool,
    is_pii: bool,
    enum_uri: str | None = None,
    std_prop_uri: str | None = None,
) -> ConceptAttribute:
    st, t = (cp.sql_type if cp else "VARCHAR"), (c.choices[0] if c.choices else None)
    tags = c.inferred_value_profile.pii_tags or (cp.pii_tags if cp else ())
    hint = (
        t.semantic_context.pii_category_hint
        if t and t.semantic_context.archetype not in _ANCHOR_ARCHETYPES
        else None
    )
    pc = (hint or (tags[0] if tags else None)) if is_pii else None
    return ConceptAttribute(
        name=c.column_name,
        logical_type=map_sql_to_portable_type(st),
        sql_type_hint=st,
        nullable=(False if is_bk else (cp.nullable if cp else True)),
        is_business_key=is_bk,
        is_pii=is_pii,
        pii_category=pc,
        enum_uri=enum_uri,
        standard_property_uri=std_prop_uri,
    )


def triage_phase_a_tables(
    tables: Sequence[tuple[str, TableGroundingResult, list[_ColPair]]],
    *,
    answered_question_ids: AbstractSet[str] = frozenset(),
) -> tuple[
    dict[str, set[str]],
    _ColMap,
    _ColMap,
    _StrMap,
    _StrMap,
    list[ClarificationQuestion],
    list[str],
    list[str],
]:
    """Bucket Row 10/8/9/Phase-B columns without emitting deltas."""
    r8m: dict[str, set[str]] = {}
    r9m: _ColMap = {}
    pbm: _ColMap = {}
    r10s: _StrMap = {}
    r10m: _StrMap = {}
    qs: list[ClarificationQuestion] = []
    sur: list[str] = []
    met: list[str] = []
    scrub, slug = scrub_jargon_and_pii, slugify_identifier
    for tid, tbl, ccps in tables:
        r8, r9, pb = r8m.setdefault(tid, set()), r9m.setdefault(tid, []), pbm.setdefault(tid, [])
        tn, stid = tbl.table_name, slug(tid)
        for c, cp in ccps:
            cn, cat = c.column_name, c.no_match_category
            ch = c.choices[0] if c.choices else None
            p = ch.suggested_predicate if (c.status == "MATCHED" and ch) else None
            if c.status == "NO_MATCH" and cat in ("technical_surrogate", "system_audit_metadata"):
                is_sur = cat == "technical_surrogate"
                (sur if is_sur else met).append(f"{tid}:{cn}")
                (r10s if is_sur else r10m).setdefault(tid, []).append(cn)
            elif c.status == "AMBIGUOUS" or (
                c.status == "NO_MATCH" and cat in ("insufficient_evidence", "below_threshold")
            ):
                q_id = f"q-{stid}-{slug(cn)}"
                if q_id in answered_question_ids:
                    r9.append((c, cp))
                    continue
                r8.add(cn)
                opts = ", ".join(
                    f"{scrub(x.label)} ({x.confidence.lower:.0%}-{x.confidence.upper:.0%})"
                    for x in c.choices[:3]
                )
                msg = f"Confirm '{cn}' in '{tn}'. " + (
                    f"Options: {opts}." if opts else c.steward_summary
                )
                qs.append(
                    ClarificationQuestion(
                        question_id=q_id,
                        concept_name=pascal_identifier(SOURCE_PREFIX_RE.sub("", tn)),
                        title=scrub(f"Confirm field '{cn}'", cn),
                        prompt=scrub(msg, cn),
                        sample_rows=[],
                        impact_if_locked="Confirms how this field is modeled and governed.",
                        recommended_answer=ch.label if ch else None,
                    )
                )
            elif (
                (c.status == "NO_MATCH" and cat == "out_of_vocabulary_domain")
                or p == "skos:relatedMatch"
            ):
                r9.append((c, cp))
            elif p in ("skos:exactMatch", "skos:closeMatch"):
                pb.append((c, cp))
    return r8m, r9m, pbm, r10s, r10m, qs, sur, met


def build_packet_lookup_indexes(
    packets: Sequence[RerankColumnPacket],
) -> tuple[
    dict[tuple[str, str], int],
    dict[tuple[str, str], int],
    dict[tuple[str, str], list[int]],
    dict[str, list[int]],
]:
    """Build (signature_id|table_id|table_name|column_name) indexes for multi-table validation."""
    by_sig_col: dict[tuple[str, str], int] = {}
    by_tid_col: dict[tuple[str, str], int] = {}
    by_tname_col: dict[tuple[str, str], list[int]] = {}
    by_col: dict[str, list[int]] = {}
    for idx, pkt in enumerate(packets):
        if pkt.signature_id:
            by_sig_col[(pkt.signature_id, pkt.column_name)] = idx
        if pkt.table_id:
            by_tid_col[(pkt.table_id, pkt.column_name)] = idx
        if pkt.table_name:
            by_tname_col.setdefault((pkt.table_name, pkt.column_name), []).append(idx)
        by_col.setdefault(pkt.column_name, []).append(idx)
    return by_sig_col, by_tid_col, by_tname_col, by_col


def resolve_assignment_packet_index(
    assignment: TableRerankAssignment,
    *,
    by_sig_col: dict[tuple[str, str], int],
    by_tid_col: dict[tuple[str, str], int],
    by_tname_col: dict[tuple[str, str], list[int]],
    by_col: dict[str, list[int]],
) -> int:
    """Resolve TableRerankAssignment uniquely to a RerankColumnPacket index, failing closed."""
    cn = assignment.column_name
    if assignment.signature_id is not None:
        idx = by_sig_col.get((assignment.signature_id, cn))
        if idx is None:
            raise _aef(
                f"Rerank assignment unknown (signature_id={assignment.signature_id}, column={cn})."
            )
        return idx
    if assignment.table_id is not None:
        idx = by_tid_col.get((assignment.table_id, cn))
        if idx is None:
            raise _aef(f"Rerank assignment unknown (table_id={assignment.table_id}, column={cn}).")
        return idx
    if assignment.table_name is not None:
        matches = by_tname_col.get((assignment.table_name, cn), [])
        if not matches:
            raise _aef(
                f"Rerank assignment unknown (table_name={assignment.table_name}, column={cn})."
            )
        if len(matches) > 1:
            raise _aef(
                f"Ambiguous rerank assignment (table_name={assignment.table_name}, column={cn}); "
                "specify signature_id or table_id."
            )
        return matches[0]
    matches = by_col.get(cn, [])
    if not matches:
        raise _aef(f"Rerank assignment unknown column '{cn}'.")
    if len(matches) > 1:
        raise _aef(
            f"Ambiguous rerank assignment '{cn}' across multiple tables; "
            "specify signature_id or table_id."
        )
    return matches[0]


__all__ = [
    "build_packet_lookup_indexes",
    "build_projected_attribute",
    "is_foreign_fk_column",
    "is_pii_column_result",
    "looks_like_enum_column",
    "pascal_identifier",
    "resolve_assignment_packet_index",
    "resolve_key_authority",
    "scrub_jargon_and_pii",
    "slugify_identifier",
    "triage_phase_a_tables",
]
