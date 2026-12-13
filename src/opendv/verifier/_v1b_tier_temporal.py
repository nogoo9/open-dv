"""Gate V1b PII isolation (DV-STR-021), key authority (022), and temporal/exclusion (023).

Zero duckdb, sqlglot, opendv.sources, opendv.modeling, or opendv.service imports.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.ir_kernel import resolve_bkcc
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    SourceBindingSpec,
)
from opendv.verifier._v1b_link_helpers import is_concept_severed_by_exclusions
from opendv.verifier._v1b_ontology_alignment import (
    V1bScope,
    v1b_diag,
    v1b_rel_cands,
)
from opendv.verifier._v6b_ontology_ap_local import is_sensitive_col

if TYPE_CHECKING:
    from opendv.verifier._v1b_ontology_alignment import V1bIndex

_MASKING_EXPR_RE = re.compile(
    r"(?i)(?:\b(?:SHA256|SHA512|MD5|HMAC|MASK|REDACTED)\s*\(|<MASKED_PII>|'\*{3}'|\bNULL\b)"
)


def check_v1b_pii_isolation(idx: V1bIndex) -> list[VerifierDiagnostic]:
    """DV-STR-021: Non-waivable Graph A is_pii=True & inherited PII_ISOLATION enforcement."""
    gp: dict[tuple[str, str], str] = {}
    ge: dict[str, dict[str, str]] = {}
    for c in idx.concepts:
        lin, seen, cu, iso = [c][:0], set[str](), c.concept_uri, False
        while cu and cu not in seen and (cur := idx.by_uri.get(cu)):
            seen.add(cu)
            lin.append(cur)
            iso = (
                iso
                or any(g.strip().upper() == "PII_ISOLATION" for g in cur.governance_tags)
                or "PII_ISOLATION" in str(cur.governance_constraints).upper()
            )
            cu = cur.parent_concept_uri or ""
        c_tbs = idx.c_tbs[c.concept_uri]
        c_cols = {
            tb.col_name.casefold()
            for tb in c_tbs
            if iso and is_sensitive_col(tb.col_name, idx.cols.get((tb.table_id, tb.col_name)))
        }
        for anc in lin:
            for a in anc.attributes:
                if a.is_pii or a.pii_category:
                    acf = a.name.casefold()
                    c_cols.add(acf)
                    c_cols.update(
                        tb.col_name.casefold()
                        for tb in c_tbs
                        if tb.attribute_name == a.name or tb.col_name.casefold() == acf
                    )
            if iso:
                for ck in ("pii_columns", "isolated_attributes"):
                    rv = anc.governance_constraints.get(ck)
                    c_cols.update(
                        cs
                        for x in ([rv] if isinstance(rv, str) else (rv or ()))
                        if (cs := x.strip().casefold())
                    )
        for ccf in c_cols:
            for tb in c_tbs:
                gp.setdefault((tb.table_id, ccf), c.concept_uri)
            for hn in idx.cfam[c.concept_uri]:
                ge.setdefault(hn, {}).setdefault(ccf, c.concept_uri)
    for rel in idx.rels:
        cands = v1b_rel_cands(idx, rel)
        for la in rel.link_attributes:
            if la.is_pii or la.pii_category:
                lacf = la.name.casefold()
                if rel.source_table_id:
                    gp.setdefault((rel.source_table_id, lacf), rel.relationship_uri)
                for lk in cands:
                    ge.setdefault(lk.link_name, {}).setdefault(lacf, rel.relationship_uri)
    if not gp and not ge:
        return []
    diags: list[VerifierDiagnostic] = []

    def emit(ent: str, msg: str, uri: str | None) -> None:
        diags.append(v1b_diag("DV-STR-021", "BLOCKER", ent, msg, uri))

    def sb_uri(
        fb: dict[str, str], sbs: Sequence[SourceBindingSpec], cn: str, tid: str = ""
    ) -> str | None:
        ccf = cn.casefold()
        for sb in sbs:
            mapped = sb.col_mappings.get(cn, cn).casefold()
            if (u := gp.get((sb.table_id, mapped)) or gp.get((sb.table_id, ccf))) is not None:
                return u
        return (gp.get((tid, ccf)) if tid else None) or fb.get(ccf)

    for h in idx.ir.hubs:
        for bk in h.business_keys:
            if (
                u := gp.get((bk.table_id, bk.col_name.casefold()))
                or (
                    bk.canonical_col_name
                    and gp.get((bk.table_id, bk.canonical_col_name.casefold()))
                )
                or ge.get(h.hub_name, {}).get(bk.col_name.casefold())
            ):
                emit(h.hub_name, f"Governed PII '{bk.col_name}' in Hub '{h.hub_name}'.", u)
    for k in idx.ir.links:
        for cn in [*k.degenerate_keys, *(a.name for a in k.attributes)]:
            if u := sb_uri(ge.get(k.link_name, {}), k.source_bindings, cn):
                emit(k.link_name, f"Governed PII '{cn}' on Link '{k.link_name}'.", u)

    pii_realized, pii_sat_gov = set[tuple[str, str]](), dict[str, dict[str, str]]()
    skip = ("HASH_KEY", "AUDIT_DTS", "AUDIT_SRC", "HASH_DIFF")
    for s in idx.ir.satellites:
        fb, bad, u0 = ge.get(s.parent_name, {}), set[str](), ""
        for fn, flag in [
            *((a.name, a.is_pii) for a in s.attributes),
            *((cf.name, cf.is_pii) for cf in s.columns if cf.classification_tag not in skip),
        ]:
            if (u := sb_uri(fb, s.source_bindings, fn, s.source_table_id)) is None:
                continue
            ccf = fn.casefold()
            if s.sat_kind == "PII":
                pii_sat_gov.setdefault(s.sat_name, {}).setdefault(ccf, u)
                if s.source_table_id:
                    pii_realized.add((s.source_table_id, ccf))
                for sb in s.source_bindings:
                    pii_realized.add((sb.table_id, sb.col_mappings.get(fn, fn).casefold()))
                    pii_realized.add((sb.table_id, ccf))
            if s.sat_kind != "PII" or not flag:
                bad.add(fn)
                u0 = u0 or u
        if bad:
            emit(s.sat_name, f"Governed PII {sorted(bad)} unisolated in '{s.sat_name}'.", u0)

    for e in idx.ir.column_triage:
        if (
            e.disposition == "MODELED"
            and (tk := (e.table_id, e.col_name.casefold())) in gp
            and tk not in pii_realized
        ):
            emit(
                e.target_ref or e.table_id,
                f"Modeled PII '{e.table_id}.{e.col_name}' lacks sat_kind='PII'.",
                gp[tk],
            )

    ep = {
        **{s.sat_name: (s.parent_name,) for s in idx.ir.satellites},
        **{k.link_name: tuple(p.hub_name for p in k.participants) for k in idx.ir.links},
    }
    for m in idx.ir.information_marts:
        if m.zone_id != "Z4" and m.view_kind not in ("CURRENT", "CURRENT_ENTITY", "VERIFIED_FACT"):
            continue
        mgov, jp = dict[str, str](), list[str]()
        for ent in (m.root_entity, *m.joined_entities):
            for ref in (ent, *ep.get(ent, ())):
                mgov.update(ge.get(ref, {}))
            if ent in pii_sat_gov:
                jp.append(ent)
                mgov.update(pii_sat_gov[ent])
        if not mgov:
            continue
        pat = re.compile(
            rf"(?i)(?<![A-Za-z0-9_])({'|'.join(map(re.escape, mgov))})(?![A-Za-z0-9_])"
        )
        ex_cf = {k.casefold(): v for k, v in m.select_exprs.items()}
        leak = next(
            (
                u
                for f in m.columns
                if (u := mgov.get(fcf := f.name.casefold()))
                and not _MASKING_EXPR_RE.search(ex_cf.get(fcf, ""))
            ),
            None,
        )
        for ocf, ex in () if leak else ex_cf.items():
            if _MASKING_EXPR_RE.search(ex):
                continue
            ex_low = ex.casefold()
            if (
                leak := mgov.get(ocf)
                or (mgov.get(cm.group(1).casefold()) if (cm := pat.search(ex)) else None)
                or next(
                    (
                        next(iter(pii_sat_gov[ps].values()))
                        for ps in jp
                        if f"{ps.casefold()}." in ex_low
                    ),
                    None,
                )
            ):
                break
        if leak:
            emit(m.view_name, f"Zone-4 Mart '{m.view_name}' exposes governed PII.", leak)
    return diags


def _matches_dts(s: CertifiedSatelliteSpec, cols: set[str]) -> bool:
    dts = s.applied_dts_col
    if not s.is_bitemporal or not dts:
        return False
    return dts.strip().casefold() in cols or any(
        sb.col_mappings.get(dts, "").strip().casefold() in cols for sb in s.source_bindings
    )


def _has_temp_sat(
    idx: V1bIndex,
    k_map: dict[str, CertifiedLinkSpec],
    hub_names: set[str],
    cfam: set[str],
    k_names: set[str],
    tids: set[str],
    cnames: set[str],
) -> bool:
    for s in idx.ir.satellites:
        stids = {s.source_table_id} | {sb.table_id for sb in s.source_bindings}
        lnk = k_map.get(s.parent_name)
        in_scope = (
            s.parent_name in cfam
            or s.parent_name in k_names
            or (not cfam and not k_names and bool(stids & tids))
            or (
                s.parent_name not in hub_names
                and (
                    bool(stids & tids)
                    or (
                        lnk is not None
                        and bool(cfam)
                        and any(p.hub_name in cfam for p in lnk.participants)
                    )
                )
            )
        )
        if (
            s.sat_kind == "ESAT"
            and lnk is not None
            and (
                s.parent_name in k_names
                or (bool(cfam) and any(p.hub_name in cfam for p in lnk.participants))
                or any(sb.table_id in tids for sb in lnk.source_bindings)
                or bool(stids & tids)
            )
        ):
            return True
        if in_scope and _matches_dts(s, cnames):
            return True
    return False


def check_v1b_tier_and_temporal(
    idx: V1bIndex,
) -> tuple[list[tuple[VerifierDiagnostic, V1bScope]], list[VerifierDiagnostic]]:
    """Run DV-STR-022 (tier/bkcc) and DV-STR-023 (temporal_role/user_excluded)."""
    h_map = {h.hub_name: h for h in idx.ir.hubs}
    locked = idx.locks.locked_hub_bks if idx.locks is not None else {}
    out_022: list[tuple[VerifierDiagnostic, V1bScope]] = []
    for c in idx.concepts:
        rhubs = idx.hubs.get(c.concept_uri, [])
        chubs = [
            h
            for h in rhubs
            if not h.is_planned_concept
            and not h.hub_name.endswith("_canonical")
            and not (h.hub_name in locked and len(idx.sal.get(h.hub_name, {h.hub_name})) > 1)
        ]
        if not chubs:
            continue
        c_tbls = {tb.table_id for tb in idx.c_tbs[c.concept_uri]}
        c_names = {c.concept_name, c.concept_uri, *(x.hub_name for x in rhubs)}
        fired: set[str] = set()
        issues: list[tuple[CertifiedHubSpec, str]] = []

        if c.key_authority_tier == "TIER_1_GLOBAL_STANDARD":
            for h in chubs:
                is_t3 = h.key_tier == "TIER_3_LOCAL_SCOPED" or (
                    bool(h.business_keys)
                    and all(b.key_tier == "TIER_3_LOCAL_SCOPED" for b in h.business_keys)
                )
                mates = idx.sal.get(h.hub_name, {h.hub_name}) - {h.hub_name}
                bridged = any(
                    m.endswith("_canonical")
                    or ((mh := h_map.get(m)) is not None and mh.key_tier != "TIER_3_LOCAL_SCOPED")
                    for m in mates
                )
                if is_t3 and not bridged:
                    fired.add(h.hub_name)
                    issues.append(
                        (h, f"Tier-1 '{c.concept_name}' downgraded to TIER_3 on '{h.hub_name}'.")
                    )
        bdef = (c.bkcc_default or "").strip()
        if (
            bdef
            and any(b.bkcc_col is None for h in chubs for b in h.business_keys)
            and not any(
                b.bkcc_value.strip().upper() == resolve_bkcc(h.key_tier, bdef)
                for h in rhubs
                for b in h.business_keys
                if b.bkcc_col is None
            )
            and (rep := next((h for h in chubs if h.hub_name not in fired), None)) is not None
        ):
            issues.append(
                (rep, f"Hub '{rep.hub_name}' BKCC mismatches '{resolve_bkcc(rep.key_tier, bdef)}'.")
            )
        for hub, msg in issues:
            tbls = (
                c_tbls
                | {b.table_id for b in hub.business_keys}
                | {s.table_id for s in hub.source_bindings}
            )
            d = v1b_diag("DV-STR-022", "ERROR", hub.hub_name, msg, c.concept_uri, waivable=True)
            out_022.append((d, V1bScope(frozenset(c_names | {hub.hub_name}), frozenset(tbls))))

    excl = [
        (e.table_id, e.col_name)
        for e in idx.ont.column_exclusions
        if e.category == "user_excluded"
        and e.confirmed_by == "human"
        and (not idx.wave or e.table_id in idx.wave)
    ]
    excl_set = {(t, c.casefold()) for t, c in excl}
    h_names, k_map = set(h_map), {k.link_name: k for k in idx.ir.links}
    diags_023: list[VerifierDiagnostic] = []
    for c in idx.concepts:
        c_tbs, chubs, cfam = (
            idx.c_tbs[c.concept_uri],
            idx.hubs.get(c.concept_uri, []),
            idx.cfam[c.concept_uri],
        )
        if not chubs and is_concept_severed_by_exclusions(c, c_tbs, idx.ir, idx.ont, idx.cols):
            continue
        for a in c.attributes:
            if a.temporal_role not in ("bitemporal_effective", "valid_at"):
                continue
            atbs = [
                tb
                for tb in c_tbs
                if tb.attribute_name == a.name
                or (tb.attribute_name is None and tb.col_name.casefold() == a.name.casefold())
            ]
            etbs = atbs or c_tbs
            if etbs and all(
                (tb.table_id, (tb.col_name if atbs else a.name).casefold()) in excl_set
                or (tb.table_id, a.name.casefold()) in excl_set
                for tb in etbs
            ):
                continue
            cnames = {a.name.casefold()} | {tb.col_name.casefold() for tb in atbs}
            if not _has_temp_sat(
                idx, k_map, h_names, cfam, set(), {tb.table_id for tb in etbs}, cnames
            ):
                ent = chubs[0].hub_name if chubs else c.concept_name
                msg = (
                    f"Concept '{c.concept_name}' temporal_role="
                    f"'{a.temporal_role}' on '{a.name}' unrealized."
                )
                diags_023.append(v1b_diag("DV-STR-023", "ERROR", ent, msg, c.concept_uri))
    for rel in idx.rels:
        sf = idx.cfam.get(rel.source_concept_uri, set())
        tf = idx.cfam.get(rel.target_concept_uri, set())
        cands = v1b_rel_cands(idx, rel) if sf and tf else []
        rtbls = {rel.source_table_id} if rel.source_table_id else set()
        for la in rel.link_attributes:
            if la.temporal_role not in ("bitemporal_effective", "valid_at") or (
                rel.source_table_id and (rel.source_table_id, la.name.casefold()) in excl_set
            ):
                continue
            if not _has_temp_sat(
                idx,
                k_map,
                h_names,
                set(),
                {k.link_name for k in cands},
                rtbls,
                {la.name.casefold()},
            ):
                ent = cands[0].link_name if cands else (rel.target_link or rel.relationship_name)
                msg = (
                    f"Rel '{rel.relationship_name}' temporal_role="
                    f"'{la.temporal_role}' on '{la.name}' unrealized."
                )
                diags_023.append(v1b_diag("DV-STR-023", "ERROR", ent, msg, rel.relationship_uri))
    for tid, cname in excl:
        ccf = cname.casefold()
        hits: list[tuple[str, str]] = [
            (h.hub_name, "Hub")
            for h in idx.ir.hubs
            if any(
                b.table_id == tid
                and (b.col_name.casefold() == ccf or (b.canonical_col_name or "").casefold() == ccf)
                for b in h.business_keys
            )
        ]
        for s in idx.ir.satellites:
            sbs = [sb for sb in s.source_bindings if sb.table_id == tid]
            hit = any(
                sb.col_mappings.get(a.name, a.name).casefold() == ccf
                for sb in sbs
                for a in s.attributes
            )
            if hit or (
                not s.source_bindings
                and s.source_table_id == tid
                and any(a.name.casefold() == ccf for a in s.attributes)
            ):
                hits.append((s.sat_name, "Sat"))
        for k in idx.ir.links:
            sbs = [sb for sb in k.source_bindings if sb.table_id == tid]
            cols_k = [*(a.name for a in k.attributes), *k.degenerate_keys]
            if any(sb.col_mappings.get(n, n).casefold() == ccf for sb in sbs for n in cols_k):
                hits.append((k.link_name, "Link"))
        for ent, kind in hits:
            diags_023.append(
                v1b_diag("DV-STR-023", "ERROR", ent, f"Excluded '{tid}.{cname}' in {kind} '{ent}'.")
            )
    return out_022, diags_023


__all__ = [
    "check_v1b_pii_isolation",
    "check_v1b_tier_and_temporal",
]
