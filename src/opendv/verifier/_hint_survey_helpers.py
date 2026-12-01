"""Internal context, overlap deduplication, and FK graph helpers for `hint_survey.py`."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import networkx as nx  # type: ignore[import-untyped]

from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.modeling_preferences import SURROGATE_BK_RE, PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import (
    MASKED_PII_TOKEN,
    PII_TOKEN_RE,
    detect_pii_in_value,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import DraftVaultIR

_AUDIT_RE = re.compile(
    r"(?i)^(?:id|pk|seq_id|row_id|uuid|surrogate_id|auto_id|load_dts|etl_snapshot_ts|"
    r"ingested_at|rec_src|batch_id|is_deleted|"
    r"(?:created|updated|modified|deleted)_(?:at|dts|date|by|ts))$"
)
_ACTOR_RE = re.compile(r"(?i)^(?:created|updated|modified|deleted)_by(?:_id|_user|_key)?$")
_MUT_RE = re.compile(
    r"(?i)^(?:(?:updated|modified)_(?:at|dts)|changed_at|"
    r"(?:re)?assigned_(?:at|dts|date)|"
    r"(?:effective|valid|eff)_(?:from|to)|applied_dts|as_of_(?:date|dts)|"
    r"status|state|is_active|active_flag)$"
)
_ESFX = ("_code", "_status", "_type", "_tier", "_grade", "_category")
_PREF_RE = re.compile(r"(?i)^(?:erp|crm|src|raw|stg|ods)_")
_SFX = ("_id", "_key", "_code")


@dataclass(frozen=True)
class _Ctx:
    t: dict[str, TableProfile]
    s: dict[str, str]
    c: dict[str, dict[str, ColumnProfile]]
    st: dict[str, str]
    n: dict[str, str | None]
    ov: list[PkContainmentOverlap]
    r: Mapping[str, Sequence[Mapping[str, Any]]]
    tr: Mapping[str, Mapping[str, float]]
    o: GraphAOntology | None
    d: DraftVaultIR | None


def _stem(name: str, sid: str = "") -> str:
    raw = name.split(".")[-1].strip().lower()
    if sid:
        raw = raw.removeprefix(f"{sid.strip().lower()}_")
    s = _PREF_RE.sub("", raw)
    if len(s) > 4 and s.endswith("ies"):
        return s[:-3] + "y"
    if len(s) > 3 and s.endswith("s") and not s.endswith(("ss", "us", "is", "as")):
        return s[:-1]
    return s


def _hid(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _surr(col: ColumnProfile | None, name: str) -> bool:
    return bool(SURROGATE_BK_RE.match(name)) or (col is not None and col.surrogate_score >= 0.75)


def _safe(val: Any, pii: bool, name: str) -> str:
    if val is None:
        return "<NULL>"
    t = str(val)
    if pii or t == MASKED_PII_TOKEN or PII_TOKEN_RE.fullmatch(t):
        return "<NON_NULL>"
    return "<NON_NULL>" if detect_pii_in_value(t, col_name=name) else t[:64]


def _q(
    qid: str, concept: str, title: str, prompt: str, samples: list[str], impact: str, rec: str
) -> ClarificationQuestion:
    return ClarificationQuestion(
        question_id=qid,
        concept_name=concept,
        title=title,
        prompt=prompt,
        sample_rows=samples,
        impact_if_locked=impact,
        recommended_answer=rec,
    )


def _ov_cols(cols: Sequence[str], fallback_col: str) -> list[str]:
    return list(cols) if cols else [fallback_col]


def _dedup_overlaps(
    profiles: Sequence[SourceProfile],
    tbls: Mapping[str, TableProfile],
) -> list[PkContainmentOverlap]:
    best: dict[tuple[str, tuple[str, ...], str, tuple[str, ...]], PkContainmentOverlap] = {}
    for prof in profiles:
        for ov in prof.pk_containment_overlaps:
            if (
                ov.overlap_ratio < 0.50
                or ov.left_table_id == ov.right_table_id
                or ov.edge_kind == "self_table_hierarchy"
                or ov.confidence_tier == "LOW_SUPPRESSED"
                or ov.left_table_id not in tbls
                or ov.right_table_id not in tbls
            ):
                continue
            l_cols = tuple(_ov_cols(ov.left_cols, ov.left_col))
            r_cols = tuple(_ov_cols(ov.right_cols, ov.right_col))
            key = (ov.left_table_id, l_cols, ov.right_table_id, r_cols)
            prev = best.get(key)
            if prev is None or ov.overlap_ratio > prev.overlap_ratio:
                best[key] = ov
    return [best[k] for k in sorted(best)]


def _add_fk_edge(g: nx.DiGraph, ch: str, pa: str, fk_cols: Sequence[str]) -> None:
    if not fk_cols:
        return
    existing = g.get_edge_data(ch, pa)
    if existing is not None:
        merged = list(dict.fromkeys([*existing.get("fk_cols", ()), *fk_cols]))
        existing["fk_cols"] = tuple(merged)
        existing["fk_col"] = merged[-1]
    else:
        g.add_edge(ch, pa, fk_col=fk_cols[-1], fk_cols=tuple(fk_cols))


def _fk_graph(ctx: _Ctx) -> nx.DiGraph:
    g: nx.DiGraph = nx.DiGraph()
    g.add_nodes_from(sorted(ctx.t))
    multi: set[str] = set()
    if ctx.o is not None:
        rels = ctx.o.relationships
        cnts = Counter((r.source_concept_uri, r.target_concept_uri) for r in rels)
        multi = {
            r.relationship_name.lower()
            for r in rels
            if cnts[(r.source_concept_uri, r.target_concept_uri)] > 1
        }
    tidx = {t.table_name.lower(): tid for tid, t in ctx.t.items()}

    def _ok(n: str) -> bool:
        return not (_ACTOR_RE.match(n.lower()) and n.lower() not in multi)

    pk_map: dict[str, set[str]] = defaultdict(set)
    for tid, tbl in sorted(ctx.t.items()):
        for c in tbl.columns:
            if c.fk_ref and _ok(c.col_name):
                ref = c.fk_ref.rsplit(".", 1)[0].strip()
                tgt = ref if ref in ctx.t else tidx.get(ref.lower())
                if tgt and tgt != tid:
                    _add_fk_edge(g, tid, tgt, [c.col_name])
            if c.is_pk:
                pk_map[c.col_name.lower()].add(tid)
        pk_map[f"{ctx.st[tid]}_id"].add(tid)
    for ov in ctx.ov:
        l_id, r_id = ov.left_table_id, ov.right_table_id
        ls, rs = ctx.st[l_id], ctx.st[r_id]
        if ls == rs:
            continue
        l_cols = _ov_cols(ov.left_cols, ov.left_col)
        r_cols = _ov_cols(ov.right_cols, ov.right_col)
        lp = all((cl := ctx.c[l_id].get(cn)) is not None and cl.is_pk for cn in l_cols)
        rp = all((cr := ctx.c[r_id].get(cn)) is not None and cr.is_pk for cn in r_cols)
        ln, rn = l_cols == [ctx.n[l_id]], r_cols == [ctx.n[r_id]]
        if lp or rp or ln or rn:
            rev = (
                (lp and not rp)
                or (ln and not rn)
                or (ls in ",".join(r_cols).lower() and rs not in ",".join(l_cols).lower())
            )
            ch, pa, fk_cols = (
                (r_id, l_id, r_cols) if (rev and not (rp and not lp)) else (l_id, r_id, l_cols)
            )
            if all(_ok(fk_c) for fk_c in fk_cols):
                _add_fk_edge(g, ch, pa, fk_cols)
    for tid, tbl in sorted(ctx.t.items()):
        for c in tbl.columns:
            low = c.col_name.lower()
            if not c.is_pk and not _AUDIT_RE.match(low) and _ok(c.col_name):
                for ptid in pk_map.get(low, ()):
                    if ptid != tid and ctx.st[ptid] != ctx.st[tid]:
                        _add_fk_edge(g, tid, ptid, [c.col_name])
    return g


__all__ = [
    "_ACTOR_RE",
    "_AUDIT_RE",
    "_ESFX",
    "_MUT_RE",
    "_PREF_RE",
    "_SFX",
    "_Ctx",
    "_dedup_overlaps",
    "_fk_graph",
    "_hid",
    "_ov_cols",
    "_q",
    "_safe",
    "_stem",
    "_surr",
]
