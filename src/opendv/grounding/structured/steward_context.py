"""PII-safe steward context, profiling, pairing & candidate assembly (Layer-2a)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from opendv.grounding.kernel.lexical import STOPWORDS
from opendv.grounding.kernel.pii_core import (
    MASKED_PII_TOKEN,
    detect_pii_in_column_name,
    detect_pii_in_value,
    has_redacted_placeholder,
    sanitize_untrusted_text,
)
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured._candidate_inputs import (
    FOREIGN_ROLE_PREFIXES,
    build_candidate_channel_inputs,
)
from opendv.grounding.structured._paired_columns import detect_paired_columns_impl
from opendv.grounding.structured.profiler import compute_column_shape_stats
from opendv.models.domain_packs import (
    AcronymContextGuardSpec,
    get_acronym_context_guards,
    get_non_pii_bk_validator_keys,
)
from opendv.models.grounding import (
    ColumnEvidence,
    ColumnPair,
    GroundingRequest,
    InferredValueProfile,
    TableEvidence,
)
from opendv.models.vault_ir import map_sql_to_portable_type

_KEEP_TEMP = frozenset({
    "created_at", "updated_at", "applied_dts", "effective_from", "effective_to", "as_of_date",
})
_AUDIT_COLS = frozenset({
    "load_end_dts", "end_dts", "is_current", "is_current_flag", "load_dts", "rec_src",
    "record_source", "hash_diff", "row_hash", "etl_load_dts", "etl_run_id", "etl_run_digest",
    "etl_batch_id", "etl_snapshot_ts", "source_row_etag", "ingestion_ts", "ingested_at",
    "loaded_at",
})
NON_PII_BK_PATTERNS: Final[tuple[str, ...]] = get_non_pii_bk_validator_keys()
_RAW_ID_RE = re.compile(r"[A-Za-z0-9_]+")
_IDENT_ALNUM_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SRC_PREF_RE = re.compile(r"(?i)^(?:hub_)?(?:sfdc|sap|erp|crm|csv|parquet|tbl)_")


@dataclass(frozen=True, slots=True)
class StewardTableContext:
    """Sanitized table-, global-, and overlay-level stewardship context."""

    table_key: str
    table_name: str
    cleaned_table_notes: tuple[str, ...]
    cleaned_global_notes: tuple[str, ...]
    cleaned_overlay_notes: tuple[str, ...]
    column_notes: dict[str, str | None]
    raw_context_tokens: frozenset[str]
    sec_expansion_allowed: bool
    context_text: str


@lru_cache(maxsize=8192)
def _split_ident_tokens_cached(text: str) -> tuple[str, ...]:
    s = _CAMEL_2.sub(r"\1 \2", _CAMEL_1.sub(r"\1 \2", text.strip()))
    return tuple(t.lower() for t in _IDENT_ALNUM_RE.findall(s))


def split_ident_tokens(text: str) -> list[str]:
    if not text:
        return []
    return list(_split_ident_tokens_cached(text))


def _singularize(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return f"{tok[:-3]}y"
    if len(tok) > 4 and tok.endswith(("ches", "shes", "xes", "zes", "sses")):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def clean_steward_text(
    text: str | None, *, col_name: str | None = None, max_len: int = 4000
) -> str | None:
    if not text or not text.strip():
        return None
    out = sanitize_untrusted_text(
        text, col_name=col_name, max_len=max_len, strip_uris=False, context="steward"
    )
    return out or None


def strip_uris_and_pii(text: str, *, col_name: str | None = None, max_len: int = 800) -> str:
    if not text or not text.strip():
        return ""
    return sanitize_untrusted_text(
        text, col_name=col_name, max_len=max_len, strip_uris=True, context="rerank"
    )


def _raw_toks(parts: Sequence[str]) -> frozenset[str]:
    return frozenset(t.lower() for p in parts for t in _RAW_ID_RE.findall(p))


def _guard_allows(guard: AcronymContextGuardSpec, toks: frozenset[str]) -> bool:
    trigs = frozenset(t.lower() for t in guard.trigger_tokens)
    excls = frozenset(t.lower() for t in guard.exclusion_tokens)
    return bool(toks & trigs) and not bool(toks & excls)


def extract_steward_table_context(
    table: TableEvidence, request: GroundingRequest, source: KnowledgeSource
) -> StewardTableContext:
    tn = tuple(n for r in table.steward_notes if (n := clean_steward_text(r)))
    gn = tuple(n for r in request.global_steward_notes if (n := clean_steward_text(r)))
    ov = getattr(source, "steward_notes", ())
    on = (
        tuple(n for r in ov if (n := clean_steward_text(r)))
        if isinstance(ov, Sequence) and not isinstance(ov, (str, bytes)) else ()
    )
    cn = {
        c.column_name: clean_steward_text(c.steward_note, col_name=c.column_name)
        for c in table.columns
    }
    cols = [c.column_name for c in table.columns]
    toks = _raw_toks([table.table_name, *cols, *tn, *gn, *on, *(n for n in cn.values() if n)])
    sec_ok = any(
        _guard_allows(g, toks)
        for g in get_acronym_context_guards()
        if g.acronym.lower() == "sec"
    )
    ctx_txt = " ".join(p for p in (table.table_name, *cols, *tn, *on, *gn) if p)[:2000].rstrip()
    return StewardTableContext(
        table.table_id or table.table_name, table.table_name, tn, gn, on, cn, toks, sec_ok, ctx_txt
    )


def build_column_query(
    col: ColumnEvidence, sctx: StewardTableContext, source: KnowledgeSource
) -> tuple[str, list[str], str | None]:
    ct = split_ident_tokens(col.column_name)
    cn, cl = sctx.column_notes.get(col.column_name), col.column_name.strip().lower()
    mt = {t for t in ct if len(t) >= 3 and t not in STOPWORDS}
    snips: list[str] = []
    notes = (*sctx.cleaned_table_notes, *sctx.cleaned_overlay_notes, *sctx.cleaned_global_notes)
    for note in notes:
        for ln in note.splitlines():
            s = ln.strip()
            if s and (cl in s.lower() or (mt & set(split_ident_tokens(s)))):
                if (clip := s[:200].rstrip()) not in snips:
                    snips.append(clip)
                if len(snips) >= 3:
                    break
        if len(snips) >= 3:
            break
    rr = [p for p in (cn, *snips) if p]
    rnote = (
        strip_uris_and_pii(" | ".join(rr), col_name=col.column_name, max_len=600) or None
        if rr else None
    )
    cctx = " ".join(p for p in (sctx.context_text, cn or "", *snips) if p)
    exp = source.expand_query_terms(ct, context_text=cctx)
    rc: frozenset[str] | None = None
    for guard in get_acronym_context_guards():
        acr = guard.acronym.lower()
        if acr not in ct:
            continue
        table_ok = (
            sctx.sec_expansion_allowed
            if acr == "sec"
            else _guard_allows(guard, sctx.raw_context_tokens)
        )
        if table_ok:
            continue
        if rc is None:
            rc = _raw_toks([cctx])
        if not _guard_allows(guard, rc):
            injected = frozenset(t.lower() for t in guard.injected_expansion_tokens)
            exp = [t for t in exp if t.lower() not in injected]
    utoks = list(dict.fromkeys(t.lower() for t in exp if t.strip()))
    return (col.column_name.strip(), utoks, rnote)


def build_table_anchor_query(
    table: TableEvidence, sctx: StewardTableContext, source: KnowledgeSource
) -> tuple[str, str]:
    toks = split_ident_tokens(_SRC_PREF_RE.sub("", table.table_name.strip()))
    sing = [_singularize(t) for t in toks]
    rq = " ".join(toks)
    sq = " ".join(sing) or rq
    exp = source.expand_query_terms(sing, context_text=sctx.context_text)
    return (sq, " ".join(dict.fromkeys([*sing, *(t.lower() for t in exp if t)])) or rq)


def check_etl_prescreen(col: ColumnEvidence, table_name: str) -> tuple[str | None, str | None]:
    cl = col.column_name.strip().lower()
    if cl in _KEEP_TEMP:
        return (None, None)
    if (
        cl in _AUDIT_COLS or cl.startswith(("etl_", "_etl_"))
        or cl.endswith(("_hash_diff", "_hashdiff"))
    ):
        return ("system_audit_metadata", "ETL, CDC, or SCD2 audit metadata column.")
    if (
        cl == "batch_id" and not col.is_pk and not col.fk_ref
        and not any(_singularize(t) == "batch" for t in split_ident_tokens(table_name))
    ):
        return ("system_audit_metadata", "Non-PK/non-FK batch audit identifier column.")
    return (None, None)


def profile_column_evidence(
    col: ColumnEvidence, table: TableEvidence
) -> tuple[InferredValueProfile, list[str]]:
    decl = map_sql_to_portable_type(col.data_type)
    nn = [v for v in col.sample_values if v is not None]
    mk, unm = 0, []
    for v in nn:
        sv = str(v)
        if sv == MASKED_PII_TOKEN or has_redacted_placeholder(sv):
            mk += 1
        else:
            unm.append(sv)
    vt = [tag for v in unm for tag in detect_pii_in_value(v, col_name=col.column_name)]
    pii = sorted(set(col.pii_tags) | set(detect_pii_in_column_name(col.column_name)) | set(vt))
    if col.precomputed_shape is not None:
        sh = col.precomputed_shape
    else:
        samps = [
            None if v is None else (MASKED_PII_TOKEN if has_redacted_placeholder(str(v)) else v)
            for v in col.sample_values
        ]
        sh = compute_column_shape_stats(
            samps, col_name=col.column_name, sql_type=col.data_type, pii_tags=pii,
            row_count_est=table.row_count_est, distinct_count_est=col.distinct_count_est,
            null_ratio=col.null_ratio,
        )
    if pii and (not sh.pii_suppressed or sh.observed_enum_values):
        sh = sh.model_copy(update={
            "pii_suppressed": True, "length_min": None, "length_max": None,
            "numeric_min": None, "numeric_max": None, "observed_enum_values": [],
        })
    inf, tc = (decl, 1.0)
    if decl == "UTF8_STRING":
        if sh.structural_patterns.get("iso_timestamp", 0.0) >= 0.90:
            inf, tc = ("TIMESTAMP_UTC_US", 0.95)
        elif (
            sh.structural_patterns.get("iso_date", 0.0) >= 0.90
            or sh.structural_patterns.get("sap_dats", 0.0) >= 0.90
        ):
            inf, tc = ("DATE32", 0.95)
    return (InferredValueProfile(
        observed_sample_count=len(col.sample_values), non_null_count=len(nn), masked_count=mk,
        declared_logical_type=decl, inferred_logical_type=inf, type_confidence=tc,
        pii_tags=pii, shape=sh,
    ), unm)


def detect_paired_columns(
    table: TableEvidence,
    profs: Mapping[str, InferredValueProfile],
    top_ch: Mapping[str, str | None],
    prescr: Mapping[str, str | None],
    *,
    include_sole_ccy: bool = False,
    include_alt_keys: bool = False,
) -> list[ColumnPair]:
    return detect_paired_columns_impl(
        table,
        profs,
        top_ch,
        prescr,
        include_sole_ccy=include_sole_ccy,
        include_alt_keys=include_alt_keys,
        split_fn=split_ident_tokens,
        sing_fn=_singularize,
    )


__all__ = [
    "FOREIGN_ROLE_PREFIXES", "NON_PII_BK_PATTERNS", "StewardTableContext",
    "build_candidate_channel_inputs", "build_column_query", "build_table_anchor_query",
    "check_etl_prescreen", "clean_steward_text", "detect_paired_columns",
    "extract_steward_table_context", "profile_column_evidence", "split_ident_tokens",
    "strip_uris_and_pii",
]
