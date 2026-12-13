"""Local Gate-1 role classifier, Gate-3 synchronous ONT-AP linter, and shared rule helpers.

Zero duckdb, sqlglot, opendv.sources, opendv.grounding, or opendv.service imports.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence

from opendv.models.diagnostics import AntiPatternJustification, VerifierDiagnostic
from opendv.models.domain_packs import is_standard_domain_entity_id
from opendv.models.enrichment import TableRoleHint, TableRoleKind
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import CanonicalBusinessConcept
from opendv.models.pii_tokenizer import (
    RE_PII_COLUMN,
    split_identifier_tokens,
)
from opendv.models.project import OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile

SOURCE_PREFIX_RE = re.compile(r"(?i)^(?:hub_)?(?:sfdc|sap|erp|crm|csv|parquet|tbl)_")
SEQ_COL_RE = re.compile(r"(?i)(?:^line_no$|^seq_no$|^item_idx$|_seq$|_line_no$)")
METRIC_COL_RE = re.compile(r"(?i)(?:_amt$|_amount$|_pct$|_qty$|_rate$)")
FLOAT_SQL_RE = re.compile(r"(?i)^(?:DOUBLE|FLOAT|REAL|FLOAT4|FLOAT8)$")
ID_GROUP_RE = re.compile(
    r"(?i)(?:_id$|_uid$|_key$|_code$|_cd$|_num$|_nbr$|_no$|_ref$|_cik$|_ticker$|_cusip$|"
    r"_lei$|_isin$|_figi$|_sedol$|_iban$|_bic$|_mrn$|_npi$|_loinc$|_ndc$|_sku$|_gtin$|"
    r"_gln$|_sscc$|_vin$|_duns$|_mpn$|_imei$|_iccid$|_imsi$|_msisdn$|_matnr$|_kunnr$|"
    r"_lifnr$|_vbeln$|_ebeln$|_belnr$|_pernr$|_aufnr$)"
)
CODE_COL_RE = re.compile(
    r"(?i)(?:_code|_cd|_status|_sts|_type|_typ|_tier|_grade|_category|_cat|_lvl|_level|_flg|_flag|_ind)$"
)
_CODE_TOK_SET = frozenset(
    {"code", "cd", "status", "sts", "tier", "grade", "category", "cat", "lvl", "flg", "flag", "ind"}
)
_LBL_TOK_SET = frozenset({"name", "label", "desc", "description", "title", "text"})
_JUNCTION_ATTR_TOKS = frozenset(
    {
        "dt", "date", "ts", "timestamp", "created", "updated", "seq", "ord",
        "idx", "pct", "weight", "share", "role", "type", "status", "cd", "code", "flg", "flag",
    }
)
_INT_SQL_TYPES = frozenset({"INT", "INTEGER", "SMALLINT", "TINYINT", "BIGINT"})


def waiver_id(prefix: str, rule_id: str, entity_name: str) -> str:
    """Compute a deterministic 8-hex suggested waiver identifier."""
    digest = hashlib.sha256(f"{rule_id}:{entity_name}".encode()).hexdigest()[:8]
    return f"{prefix}-{digest}"


def ont_diag(
    rule_id: str,
    entity_name: str,
    concept_uri: str | None,
    message: str,
) -> VerifierDiagnostic:
    """Build a standard Gate V6b ontology VerifierDiagnostic."""
    return VerifierDiagnostic(
        gate="V6b",
        rule_id=rule_id,
        severity="WARN",
        entity_name=entity_name,
        concept_uri=concept_uri,
        waivable=True,
        suggested_waiver_id=waiver_id("ONTW", rule_id, concept_uri or entity_name),
        message=message,
    )


def index_profiles(
    profiles: Sequence[SourceProfile],
) -> tuple[dict[tuple[str, str], ColumnProfile], dict[str, TableProfile]]:
    """Index SourceProfiles into (col_by_table_col, table_by_id) lookup dicts."""
    col_idx: dict[tuple[str, str], ColumnProfile] = {}
    tbl_idx: dict[str, TableProfile] = {}
    for prof in profiles:
        for tbl in prof.tables:
            tbl_idx[tbl.table_id] = tbl
            for col in tbl.columns:
                col_idx[(tbl.table_id, col.col_name)] = col
    return col_idx, tbl_idx


def is_sensitive_col(
    col_name: str,
    col: ColumnProfile | None,
    explicit_pii: bool = False,
) -> bool:
    """Return True if column name, profile PII tags, or explicit flag indicate PII."""
    return explicit_pii or bool(col and col.pii_tags) or bool(RE_PII_COLUMN.search(col_name))


def is_diagnostic_waived(
    diag: VerifierDiagnostic,
    *,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> bool:
    """Return True if a V6b diagnostic is waived by justifications or OntologyWaiverSpecs."""
    if not diag.waivable:
        return False
    for just in justifications:
        if (just.actor == "human" or just.reviewed_by_v7) and (
            (just.rule_id == diag.rule_id and just.entity_name == diag.entity_name)
            or (diag.suggested_waiver_id is not None and just.waiver_id == diag.suggested_waiver_id)
        ):
            return True
    if diag.rule_id.startswith("ONT-AP-"):
        for ow in ontology_waivers:
            if ow.rule_id == diag.rule_id and (
                (diag.concept_uri is not None and ow.concept_uri == diag.concept_uri)
                or (
                    diag.suggested_waiver_id is not None
                    and ow.waiver_id == diag.suggested_waiver_id
                )
            ):
                return True
    return False


def is_code_like_column(col_name: str, cp: ColumnProfile | None = None) -> bool:
    """Return True if column name or Tier-1 shape stats indicate an enum/code attribute."""
    if CODE_COL_RE.search(col_name):
        return True
    if cp is not None and cp.shape_stats is not None and cp.shape_stats.looks_like_enum:
        return True
    toks = split_identifier_tokens(col_name, drop_stopwords=False)
    return bool(toks and toks[-1] in _CODE_TOK_SET)


def _is_small_unique_entity(
    c: CanonicalBusinessConcept,
    tp: TableProfile | None,
    cp: ColumnProfile | None,
    *,
    is_code_col: bool,
) -> bool:
    return bool(c.external_mappings) or (
        not is_code_col
        and tp is not None
        and tp.row_count_est <= 25
        and cp is not None
        and (
            cp.shape_stats.distinct_ratio >= 0.99
            if cp.shape_stats is not None
            else cp.distinct_count_est >= tp.row_count_est
        )
    )


def _table_id_groups(cols: Sequence[ColumnProfile]) -> tuple[set[str], set[str]]:
    id_cols: set[str] = set()
    prefixes: set[str] = set()
    for col in cols:
        if col.is_pk or col.fk_ref or ID_GROUP_RE.search(col.col_name):
            id_cols.add(col.col_name)
            toks = split_identifier_tokens(col.col_name, drop_stopwords=True)
            prefixes.add(toks[0] if toks else col.col_name.lower())
    return id_cols, prefixes


def classify_table_role_hint(
    table_profile: TableProfile,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
) -> TableRoleHint:
    """Gate-1 pure Layer-2 classifier for entity vs wide vs lookup vs junction tables."""
    tid = table_profile.table_id
    cols = table_profile.columns
    pk_cols = [c for c in cols if c.is_pk]
    active_ovs = [ov for ov in containment_overlaps if ov.confidence_tier != "LOW_SUPPRESSED"]
    outgoing_fk_cols: set[str] = {c.col_name for c in cols if c.fk_ref}
    incoming_cnt = 0
    for ov in active_ovs:
        if ov.left_table_id == tid:
            outgoing_fk_cols.update(ov.left_cols or ([ov.left_col] if ov.left_col else []))
        if ov.right_table_id == tid:
            incoming_cnt += 1
    non_fk_pks = [c for c in pk_cols if c.col_name not in outgoing_fk_cols]

    reasons: list[str] = []
    role: TableRoleKind = "entity_table"

    if len(cols) >= 2 and len(outgoing_fk_cols) >= 2:
        all_key_or_meta = all(
            c.col_name in outgoing_fk_cols
            or c.is_pk
            or bool(
                set(split_identifier_tokens(c.col_name, drop_stopwords=False))
                & _JUNCTION_ATTR_TOKS
            )
            for c in cols
        )
        if (len(pk_cols) >= 2 and not non_fk_pks) or (len(cols) <= 6 and all_key_or_meta):
            reasons.append("multiple_foreign_keys_without_own_entity_key")
            return TableRoleHint(table_id=tid, role="junction_link_table", reasons=reasons)

    if len(cols) <= 5 and not outgoing_fk_cols and len(pk_cols) <= 1:
        key_cols = pk_cols or cols
        has_enum_shape = any(
            c.shape_stats is not None and c.shape_stats.looks_like_enum for c in key_cols
        )
        has_label_col = any(
            not c.is_pk
            and bool(set(split_identifier_tokens(c.col_name, drop_stopwords=False)) & _LBL_TOK_SET)
            for c in cols
        )
        pk_c = pk_cols[0] if pk_cols else None
        is_int_lookup = bool(
            pk_c is not None
            and incoming_cnt >= 1
            and 1 <= pk_c.distinct_count_est <= 10
            and pk_c.sql_type.upper().split("(", 1)[0] in _INT_SQL_TYPES
        )
        code_cols = [c for c in key_cols if is_code_like_column(c.col_name, c)]
        clean_name = SOURCE_PREFIX_RE.sub("", table_profile.table_name).strip().lower()
        name_lookup = clean_name.startswith(("ref_", "lookup_", "lkp_", "enum_")) or any(
            t in {"lookup", "enum", "codes", "reference"}
            for t in split_identifier_tokens(clean_name, drop_stopwords=False)
        )
        if (
            has_enum_shape
            or is_int_lookup
            or (code_cols and (has_label_col or incoming_cnt >= 1 or name_lookup))
        ):
            reasons.append("low_cardinality_lookup_or_enum_shape")
            return TableRoleHint(table_id=tid, role="lookup_enum_table", reasons=reasons)

    id_cols, prefixes = _table_id_groups(cols)
    fd_cnt = len(table_profile.approx_fd_clusters)
    if (
        (len(cols) >= 15 and len(id_cols) >= 2)
        or (len(cols) >= 12 and len(prefixes) >= 3)
        or (len(cols) >= 10 and fd_cnt >= 2)
    ):
        reasons.append(
            f"wide_table_cols={len(cols)}_key_groups={len(prefixes)}_approx_fd_clusters={fd_cnt}"
        )
        role = "wide_multi_entity_candidate"
    else:
        reasons.append("default_entity_table")

    return TableRoleHint(table_id=tid, role=role, reasons=reasons)


def check_concept_local_antipatterns(
    c: CanonicalBusinessConcept,
    *,
    col_idx: Mapping[tuple[str, str], ColumnProfile],
    tbl_idx: Mapping[str, TableProfile],
    enum_names: set[str],
    cdc: Mapping[str, Mapping[str, float]],
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    include_small_wrapper_check: bool = True,
) -> list[VerifierDiagnostic]:
    """Run local ONT-AP-001/002/003/005 checks on one concept (omitting ONT-AP-004 graph degree)."""
    raw: list[VerifierDiagnostic] = []
    if SOURCE_PREFIX_RE.search(c.concept_name):
        raw.append(
            ont_diag(
                "ONT-AP-001",
                c.concept_name,
                c.concept_uri,
                f"Concept '{c.concept_name}' carries a source/format prefix token.",
            )
        )
    bound_tables = {tb.table_id for tb in c.table_bindings}
    if len(bound_tables) == 1:
        t_id = next(iter(bound_tables))
        tbl = tbl_idx.get(t_id)
        fds = tbl.approx_fd_clusters if tbl else ()
        id_cols, prefixes = _table_id_groups(tbl.columns if tbl else ())
        bound_cols = {
            tb.col_name for tb in c.table_bindings if tb.table_id == t_id
        } | {a.name for a in c.attributes}
        spanned_fds = sum(
            1
            for fd in fds
            if (set(fd.determinant_cols) & bound_cols)
            and len(set(fd.dependent_cols) & bound_cols) >= 2
        )
        if (
            len(c.attributes) >= 15
            and (len(id_cols) >= 2 or len(prefixes) >= 3 or len(fds) >= 2)
        ) or (len(c.attributes) >= 10 and spanned_fds >= 2):
            raw.append(
                ont_diag(
                    "ONT-AP-001",
                    c.concept_name,
                    c.concept_uri,
                    f"'{c.concept_name}' clones {len(c.attributes)} attrs from '{t_id}'.",
                )
            )

    bk_attrs = [a for a in c.attributes if a.is_business_key]
    if c.table_bindings and not bk_attrs and not c.key_authority_patterns:
        raw.append(
            ont_diag(
                "ONT-AP-003",
                c.concept_name,
                c.concept_uri,
                f"Keyless bound concept '{c.concept_name}' has 0 business keys / key patterns.",
            )
        )
    if len(bk_attrs) >= 4:
        raw.append(
            ont_diag(
                "ONT-AP-003",
                c.concept_name,
                c.concept_uri,
                f"Kitchen-sink business key ({len(bk_attrs)} BKs) on '{c.concept_name}'.",
            )
        )
    for kp in c.key_authority_patterns:
        if kp.authority_name.upper() in ("MONOTONIC_INT", "RANDOM_UUID_V4"):
            raw.append(
                ont_diag(
                    "ONT-AP-003",
                    c.concept_name,
                    c.concept_uri,
                    f"Fragile key pattern '{kp.authority_name}' on '{c.concept_name}'.",
                )
            )

    if c.concept_name.lower() not in enum_names and c.table_bindings:
        bk_names = {a.name for a in bk_attrs}
        for tb in c.table_bindings:
            if tb.attribute_name is not None and tb.attribute_name not in bk_names:
                continue
            cp = col_idx.get((tb.table_id, tb.col_name))
            tp = tbl_idx.get(tb.table_id)
            is_seq_metric = bool(
                SEQ_COL_RE.search(tb.col_name) or METRIC_COL_RE.search(tb.col_name)
            )
            is_code_col = is_code_like_column(tb.col_name, cp)
            is_explicit_id = bool(ID_GROUP_RE.search(tb.col_name)) and not bool(
                CODE_COL_RE.search(tb.col_name)
            )
            is_std_id = is_standard_domain_entity_id(
                tb.col_name,
                cp.shape_stats.structural_patterns if (cp and cp.shape_stats) else None,
            )
            is_tier1_entity = is_std_id or (
                c.key_authority_tier == "TIER_1_GLOBAL_STANDARD" and not is_code_col
            )
            small_entity = _is_small_unique_entity(c, tp, cp, is_code_col=is_code_col)
            unlinked_text_wrapper = bool(
                not is_tier1_entity
                and len(c.attributes) <= 2
                and not c.external_mappings
                and cp is not None
                and not cp.is_pk
                and not bk_attrs
                and cp.sql_type.upper().split("(", 1)[0] in ("VARCHAR", "TEXT", "CHAR", "STRING")
            )
            is_small_lookup = (
                not is_tier1_entity
                and not small_entity
                and cp is not None
                and cp.distinct_count_est <= 50
                and not cp.is_pk
                and len(c.attributes) <= 2
                and (
                    is_code_col
                    or (tp is not None and tp.row_count_est > cp.distinct_count_est)
                )
            )
            local_enum_wrap = bool(
                not is_tier1_entity
                and not small_entity
                and not is_explicit_id
                and is_code_col
                and cp is not None
                and cp.shape_stats is not None
                and cp.shape_stats.looks_like_enum
                and not cp.is_pk
            )
            if is_seq_metric or (
                include_small_wrapper_check
                and (is_small_lookup or unlinked_text_wrapper)
            ) or (not include_small_wrapper_check and local_enum_wrap):
                raw.append(
                    ont_diag(
                        "ONT-AP-002",
                        c.concept_name,
                        c.concept_uri,
                        f"Concept '{c.concept_name}' wraps lookup/seq/metric '{tb.col_name}'.",
                    )
                )
                break

    for tb in c.table_bindings:
        cp = col_idx.get((tb.table_id, tb.col_name))
        is_bk_col = any(a.name == tb.col_name and a.is_business_key for a in c.attributes) or (
            cp is not None and cp.is_pk
        )
        if not is_bk_col or cp is None:
            continue
        avg_len = (
            sum(len(s) for s in cp.sample_values if s is not None)
            / max(1, sum(1 for s in cp.sample_values if s is not None))
            if cp.sample_values
            else 0.0
        )
        lam = cdc.get(tb.table_id, {}).get(tb.col_name, 0.0)
        if (
            FLOAT_SQL_RE.match(cp.sql_type.strip())
            or cp.null_ratio > 0.01
            or avg_len > 64.0
            or lam > 0.0
        ):
            raw.append(
                ont_diag(
                    "ONT-AP-003",
                    c.concept_name,
                    c.concept_uri,
                    f"Fragile BK '{tb.table_id}.{tb.col_name}' on '{c.concept_name}'.",
                )
            )

    has_pii_gov = "PII_ISOLATION" in {g.upper() for g in c.governance_tags} or any(
        "PII_ISOLATION" in str(v).upper() for v in c.governance_constraints.values()
    )
    if not has_pii_gov:
        pii_hits = [a.name for a in c.attributes if is_sensitive_col(a.name, None, a.is_pii)]
        for tb in c.table_bindings:
            cp = col_idx.get((tb.table_id, tb.col_name))
            if is_sensitive_col(tb.col_name, cp):
                pii_hits.append(tb.col_name)
        if pii_hits:
            raw.append(
                ont_diag(
                    "ONT-AP-005",
                    c.concept_name,
                    c.concept_uri,
                    f"Concept '{c.concept_name}' lacks PII_ISOLATION for {sorted(set(pii_hits))}.",
                )
            )

    _ = ontology_waivers
    return raw


__all__ = [
    "CODE_COL_RE",
    "FLOAT_SQL_RE",
    "ID_GROUP_RE",
    "METRIC_COL_RE",
    "SEQ_COL_RE",
    "SOURCE_PREFIX_RE",
    "check_concept_local_antipatterns",
    "classify_table_role_hint",
    "index_profiles",
    "is_code_like_column",
    "is_diagnostic_waived",
    "is_sensitive_col",
    "ont_diag",
    "waiver_id",
]
