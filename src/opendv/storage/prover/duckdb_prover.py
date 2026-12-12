"""DuckDbProverAdapter implementing opendv.verifier.ports.IRRuntimeProver (Gate V6).

Strictly Layer 2a: imports opendv.verifier.ports (NEVER non-ports opendv.verifier),
opendv.models, duckdb, stdlib, and sibling storage modules.
"""

from __future__ import annotations

import re
import threading
from collections import Counter, deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import duckdb

from opendv.models.competency import (
    CompetencyQuestionSpec,
    CqExecutionProofResult,
    MetamorphicSuiteReport,
)
from opendv.models.diagnostics import IRProverReport, RealDataRuleResult, VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import GraphAOntology, OntologyRelationship
from opendv.models.pii_tokenizer import RE_CC_PAN, RE_EMAIL, RE_IBAN, RE_PHONE, RE_SSN
from opendv.models.policy import CegarPolicy
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import PredicateBranch, PredicateLeaf, PredicateNode
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
)
from opendv.storage.prover._metamorphic_probes import (
    open_duckdb_conn as open_duckdb_conn,
)
from opendv.storage.prover._metamorphic_probes import (
    prepare_bronze_rows,
    run_metamorphic_suite,
    run_vault_batch,
)
from opendv.storage.prover._real_data_prover import run_real_data_proof_pass
from opendv.storage.prover.dyn_invariants import run_all_dyn_invariants
from opendv.storage.prover.edge_batches import run_adversarial_batches
from opendv.storage.sql_ast_verifier import SqlAstVerifier
from opendv.storage.sql_compiler._ddl_common import planned_exclusion_sets
from opendv.storage.sql_compiler.compiler import SqlGlotVaultCompiler
from opendv.verifier.ports import IRRuntimeProver

_SENT = frozenset({"0" * 64, "f" * 64, "F" * 64, "SYSTEM_SEED", "UNKNOWN"})
_SQ_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'")
_DQ_RE = re.compile(r'"(?:[^"\\]|\\.|"")*"')
_NUM_RE = re.compile(r"\b\d{6,}\b")


def scrub_prover_exception(msg: str) -> str:
    """Redact quoted literals, PII patterns, and long digit runs before 500-char truncation."""
    for rx, rep in (
        (_SQ_RE, "'<REDACTED>'"), (_DQ_RE, '"<REDACTED>"'), (RE_EMAIL, "<REDACTED>"),
        (RE_SSN, "<REDACTED>"), (RE_PHONE, "<REDACTED>"), (RE_IBAN, "<REDACTED>"),
        (RE_CC_PAN, "<REDACTED>"), (_NUM_RE, "<REDACTED>"),
    ):
        msg = rx.sub(rep, msg)
    return msg[:500]


def _ce_edge_key(ce: Mapping[str, str | int | float | None]) -> tuple[str, str] | None:
    r, e = ce.get("rule_id"), ce.get("entity_name")
    t = ce.get("hub_name") if r == "DV-DYN-007" else ce.get("parent_name")
    return (r, f"{e}->{t}") if isinstance(e, str) and isinstance(t, str) and r in (
        "DV-DYN-006", "DV-DYN-007"
    ) else None


def eval_cq_sql(
    conn: duckdb.DuckDBPyConnection, cq_id: str, sql: str, gsql: str | None, chasm: bool = False
) -> CqExecutionProofResult:
    """Execute read-only CQ SQL in DuckDB and detect sentinel leakage or fan-out."""
    try:
        tz = ["TIME ZONE" in (u := str(d).upper()) or u == "TIMESTAMPTZ"
              for d in conn.sql(sql).dtypes]
        if any(tz):
            p = ", ".join(
                f"CAST(_c{i} AS VARCHAR)" if z else f"_c{i}" for i, z in enumerate(tz)
            )
            q = f"SELECT {p} FROM ({sql}) AS _q({', '.join(f'_c{i}' for i in range(len(tz)))})"
        else:
            q = sql
        rows = conn.execute(q).fetchall()
        rc, sb = len(rows), (b"\x00" * 32, b"\xff" * 32)
        leaked = any(
            (isinstance(v, (bytes, bytearray, memoryview)) and bytes(v) in sb)
            or (isinstance(v, str) and v in _SENT) for r in rows for v in r
        )
        cnt = conn.execute(gsql).fetchone() if gsql else None
        tot, dcnt = (int(cnt[0]), int(cnt[1])) if cnt else (rc, int(rc > 0))
        fan = chasm or tot > dcnt
        err = (
            ("Chasm-trap fan-out." if chasm and tot <= dcnt else "Fan-out detected.")
            if fan else ("Zero-Key/Ghost leaked." if leaked else None)
        )
        return CqExecutionProofResult(
            cq_id=cq_id, passed=not (leaked or fan), sql=sql, row_count=rc,
            anchor_distinct_count=dcnt, fanout_detected=fan, zero_or_ghost_leaked=leaked,
            error_message=err,
        )
    except duckdb.Error as exc:
        return CqExecutionProofResult(
            cq_id=cq_id, passed=False, sql=sql, error_message=str(exc)[:500]
        )


def cq_err(msg: str) -> OpenDVError:
    return OpenDVError(msg, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)


def rel_expands(pu: str, cu: str, rel: OntologyRelationship) -> bool:
    s, t, k = rel.source_concept_uri, rel.target_concept_uri, rel.cardinality
    if (s, t) == (pu, cu):
        return k in ("ONE_TO_MANY", "MANY_TO_MANY")
    return (k in ("MANY_TO_ONE", "MANY_TO_MANY")) if (t, s) == (pu, cu) else k != "ONE_TO_ONE"


def _leaves(n: PredicateNode | None) -> list[PredicateLeaf]:
    if isinstance(n, PredicateLeaf):
        return [n]
    return [x for c in n.children for x in _leaves(c)] if isinstance(n, PredicateBranch) else []


CqEdge = tuple[str, str, OntologyRelationship | None, CertifiedLinkSpec | None]
CqGraph = tuple[
    CertifiedHubSpec, list[str], list[CqEdge], dict[str, CertifiedHubSpec | None],
    dict[str, CertifiedHubSpec], dict[str, CertifiedLinkSpec], list[CertifiedSatelliteSpec],
    dict[str, str], set[str], bool,
]


def cq_resolve_graph(
    cq: CompetencyQuestionSpec, ont: GraphAOntology, ir: CertifiedVaultIR
) -> CqGraph:
    """Resolve ontology/IR bindings, validate coverage, and build shortest-path Steiner tree."""
    ph, el, es = planned_exclusion_sets(ir)
    reqs, aggs = cq.required_attributes, cq.aggregation_grain_uris
    cs = {c.concept_uri: c for c in ont.concepts if not c.is_planned_deferral}
    rs = {
        r.relationship_uri: r for r in ont.relationships
        if not r.is_planned_deferral and r.source_concept_uri in cs and r.target_concept_uri in cs
    }
    hubs = {h.hub_name: h for h in ir.hubs if h.hub_name not in ph}
    lnks = {k.link_name: k for k in ir.links if k.link_name not in el}
    sats = [s for s in ir.satellites if s.sat_name not in es]
    hu = {h.concept_uri: h for h in hubs.values() if h.concept_uri}
    hsl = {h.hub_name.removeprefix("hub_").lower(): h for h in hubs.values()}
    hsb = {hn: {b.table_id for b in h.source_bindings} for hn, h in hubs.items()}
    c2h: dict[str, CertifiedHubSpec | None] = {}
    for u, cc in cs.items():
        sl = re.sub(
            r"[^a-z0-9]+", "_",
            re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", cc.concept_name)
            .lower(),
        ).strip("_")
        ct = {b.table_id for b in cc.table_bindings}
        c2h[u] = hu.get(u) or hsl.get(sl) or max(
            (h for h in hubs.values() if ct & hsb[h.hub_name]),
            key=lambda h: len(ct & hsb[h.hub_name]), default=None,
        )
    lu = {k.relationship_uri: k for k in lnks.values() if k.relationship_uri}
    r2l: dict[str, CertifiedLinkSpec | None] = {}
    for u, rl in rs.items():
        lk = lu.get(u) or lnks.get(rl.target_link)
        if not lk and (sh := c2h.get(rl.source_concept_uri)) and (
            th := c2h.get(rl.target_concept_uri)
        ):
            ms = [k for k in lnks.values()
                  if {sh.hub_name, th.hub_name} <= {p.hub_name for p in k.participants}]
            lk = next((k for k in ms if len(k.participants) == 2), ms[0] if ms else None)
        r2l[u] = lk
    own = {c.concept_name.lower(): u for u, c in cs.items()} | {
        r.relationship_name.lower(): u for u, r in rs.items()
    }
    anc, lvs = cq.anchor_concept_uri.strip(), _leaves(cq.filter_predicates)
    need = {r.attribute_name for r in reqs} | {f.column.rsplit(".", 1)[-1] for f in lvs}
    terms = [anc, *(x.strip() for x in (*cq.required_concept_uris, *aggs) if x.strip())]
    rrels = [u.strip() for u in cq.required_relationship_uris if u.strip()]
    for tok in (
        *(r.concept_uri for r in reqs),
        *(f.column.rsplit(".", 1)[0] for f in lvs if "." in f.column),
    ):
        if (u := own.get(tok.strip().lower(), tok.strip())) in rs:
            rrels.append(u)
        elif u in cs:
            terms.append(u)
    rrels = list(dict.fromkeys(rrels))
    for ru in rrels:
        if not (ro := rs.get(ru)) or not r2l.get(ru):
            raise cq_err(f"Rel '{ru}' missing.")
        terms.extend((ro.source_concept_uri, ro.target_concept_uri))
    terms = list(dict.fromkeys(terms))
    if miss := [u for u in terms if u not in cs]:
        raise cq_err(f"Concept '{miss[0]}' missing.")
    adj: dict[str, list[CqEdge]] = {}
    for ru, rl in sorted(rs.items(), key=lambda kv: (kv[0] not in rrels, kv[0])):
        if lk := r2l.get(ru):
            su, tu = rl.source_concept_uri, rl.target_concept_uri
            adj.setdefault(su, []).append((su, tu, rl, lk))
            if su != tu:
                adj.setdefault(tu, []).append((tu, su, rl, lk))
    folds = {
        pu: cu for cu, cc in cs.items()
        if (pu := cc.parent_concept_uri) and pu in cs and not c2h.get(pu) and c2h.get(cu)
    }
    for pu, cu in folds.items():
        for a, b in ((cu, pu), (pu, cu)):
            adj.setdefault(a, []).append((a, b, None, None))
    vis, nodes, edges = {anc}, [anc], list[CqEdge]()
    for tgt in terms:
        if tgt not in vis:
            q, seen, prev = deque(sorted(vis)), set(vis), dict[str, CqEdge]()
            while q and (u := q.popleft()) != tgt:
                for e in adj.get(u, ()):
                    if (nx := e[1]) not in seen:
                        seen.add(nx)
                        prev[nx] = e
                        q.append(nx)
            if tgt not in prev:
                raise cq_err(f"Concept '{tgt}' disconnected.")
            path, cur = [], tgt
            while cur not in vis:
                path.append(ev := prev[cur])
                cur = ev[0]
            for ev in reversed(path):
                vis.add(ev[1])
                nodes.append(ev[1])
                edges.append(ev)
    if not (ahub := c2h.get(anc) or (c2h.get(folds[anc]) if anc in folds else None)):
        raise cq_err(f"Anchor '{anc}' has no Hub.")
    chasm = all(r.agg_fn == "NONE" for r in reqs) and not aggs and any(
        v >= 2 for v in Counter(p for p, c, e, _ in edges if e and rel_expands(p, c, e)).values()
    )
    return ahub, nodes, edges, c2h, hubs, lnks, sats, own, need, chasm


class DuckDbProverAdapter(IRRuntimeProver):
    """Isolated :memory: DuckDB V6 runtime prover implementing IRRuntimeProver."""

    def __init__(
        self, *, memory_limit: str = "512MB", threads: int = 2, timeout_seconds: float = 30.0
    ) -> None:
        self.memory_limit = memory_limit
        self.threads = threads
        self.timeout_seconds = timeout_seconds
        self._compiler = SqlGlotVaultCompiler("duckdb_local")
        self._ast_verifier = SqlAstVerifier()

    def _open_conn(self) -> duckdb.DuckDBPyConnection:
        return open_duckdb_conn(memory_limit=self.memory_limit, threads=self.threads)

    @contextmanager
    def _timed_conn(self, timeout_s: float) -> Iterator[duckdb.DuckDBPyConnection]:
        conn = self._open_conn()
        t = threading.Timer(max(0.05, timeout_s), conn.interrupt)
        t.daemon = True
        t.start()
        try:
            yield conn
        finally:
            t.cancel()
            conn.close()

    def prove_competency_questions(
        self, certified_ir: CertifiedVaultIR, ontology: GraphAOntology,
        profiles: Sequence[SourceProfile] = (), *,
        source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> list[CqExecutionProofResult]:
        """Execute all ontology competency questions in an isolated :memory: DuckDB vault."""
        if not (cqs := ontology.competency_questions):
            return []
        bdl = self._compiler.compile(certified_ir)
        brows = prepare_bronze_rows(certified_ir, profiles, source_rows_by_table)
        try:
            with self._timed_conn(self.timeout_seconds) as conn:
                run_vault_batch(conn, certified_ir, bdl, brows, bdl.dml_statements)
                from opendv.storage.prover._cq_sql_prover import execute_and_prove_cq_sql

                return [
                    execute_and_prove_cq_sql(
                        conn, cq, ontology, certified_ir, aliases=bdl.physical_aliases
                    ) for cq in cqs
                ]
        except duckdb.Error as exc:
            msg = scrub_prover_exception(str(exc))
            return [
                CqExecutionProofResult(cq_id=cq.cq_id, passed=False, sql="", error_message=msg)
                for cq in cqs
            ]

    def prove_metamorphic(
        self, certified_ir: CertifiedVaultIR, profiles: Sequence[SourceProfile] = (), *,
        source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        disjoint_append_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        k_replays: int = 3,
    ) -> MetamorphicSuiteReport:
        """Execute DuckDB metamorphic suite MR-1..MR-3 on CertifiedVaultIR."""
        return run_metamorphic_suite(
            certified_ir, profiles, source_rows_by_table=source_rows_by_table,
            disjoint_append_rows_by_table=disjoint_append_rows_by_table, k_replays=k_replays,
        )

    def prove(
        self, certified_ir: CertifiedVaultIR, profiles: Sequence[SourceProfile], *,
        policy: CegarPolicy = "balanced",
        source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        table_sample_flags: Mapping[str, bool] | None = None,
        real_row_proving: bool = True,
        target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
        capped_digest_keys_by_table: Mapping[str, Sequence[str]] | None = None,
        proving_salt: bytes | str | None = None,
        ontology: GraphAOntology | None = None,
        run_metamorphic: bool = False,
    ) -> IRProverReport:
        """Execute Alg A.6 AST checks + isolated Pass-1 schema_proof + Pass-2 real_data_proof."""
        bdl = self._compiler.compile(certified_ir)
        ast_v = self._ast_verifier.verify_sql(bdl.full_sql, "duckdb_local", ir=certified_ir)
        pto, sr = max(0.05, self.timeout_seconds / 2.0), source_rows_by_table

        # Pass 1 (schema_proof): 15 DV-DYN invariants on deterministic edge fixtures
        p1: dict[str, bool]
        ce1: list[dict[str, str | int | float | None]]
        smells: list[VerifierDiagnostic]
        fri: dict[str, set[str]] = {}
        try:
            with self._timed_conn(pto) as c1:
                bs = run_adversarial_batches(
                    c1, certified_ir, profiles, bdl, source_rows_by_table=None, policy=policy,
                )
                p1, ce1 = run_all_dyn_invariants(
                    c1, certified_ir, bdl.physical_aliases, bdl.stg_hd_col_map,
                    bs, failed_ri_edges_out=fri,
                )
                smells = bs.empirical_smells
        except duckdb.Error as exc:
            p1, ce1 = {"DV-DYN-004": False}, [
                {"rule_id": "DV-DYN-004", "error": scrub_prover_exception(str(exc))}
            ]
            smells, fri = [], {}

        # Pass 2 (real_data_proof): isolated real-row pass or explicit opt-out
        p2: dict[str, RealDataRuleResult] = {}
        ce2: list[dict[str, str | int | float | None]] = []
        if not real_row_proving:
            p2 = {
                "DV-DYN-ALL": RealDataRuleResult(
                    status="DISABLED_BY_USER",
                    detail=(
                        "Real-row proving disabled by caller; duplicate BKs, cast failures, "
                        "unexpected NULLs, and empirical churn will only be caught in Step 7."
                    ),
                )
            }
        elif sr and any(sr.get(b.source_table_id) for b in certified_ir.bronze_tables):
            try:
                with self._timed_conn(pto) as c2:
                    p2, ce2 = run_real_data_proof_pass(
                        c2, certified_ir, profiles, bdl, source_rows_by_table=sr,
                        table_sample_flags=table_sample_flags,
                        target_key_digests_by_table=target_key_digests_by_table,
                        capped_digest_keys_by_table=capped_digest_keys_by_table,
                        proving_salt=proving_salt,
                    )
            except duckdb.Error as exc:
                sc = scrub_prover_exception(str(exc))
                p2["DV-DYN-004"] = RealDataRuleResult(status="FAIL", detail=sc)
                ce2.append({"rule_id": "DV-DYN-004", "error": sc})

        dyn, sup_r, sup_e = dict(p1), set[str](), set[tuple[str, str]]()
        for rid, res in p2.items():
            if res.status == "FAIL":
                dyn[rid] = False
            elif rid in ("DV-DYN-006", "DV-DYN-007"):
                vs = set(res.verified_edges)
                sup_e.update((rid, ek) for ek in vs)
                if res.status == "PASS_FULL":
                    # Pass 1 synthesizes per-table rows without FK joins; PASS_FULL verifies all
                    # rows across all participating tables.
                    dyn[rid] = True
                    sup_r.add(rid)
                elif fri.get(rid, set()) <= vs:
                    dyn[rid] = True

        fce = [
            c for c in ce1 if c.get("rule_id") not in sup_r and _ce_edge_key(c) not in sup_e
        ] if sup_r or sup_e else ce1
        return IRProverReport(
            dyn_results=dyn, ast_violations=ast_v, empirical_smells=smells,
            counterexamples=[*fce, *ce2][:25], schema_proof_results=p1,
            real_data_proof_results=p2,
            cq_proof_results={
                r.cq_id: r.passed for r in self.prove_competency_questions(
                    certified_ir, ontology, profiles, source_rows_by_table=sr
                )
            } if ontology and ontology.competency_questions else {},
            metamorphic_results={
                k: v.passed for k, v in self.prove_metamorphic(
                    certified_ir, profiles, source_rows_by_table=sr
                ).results.items()
            } if run_metamorphic else {},
        )


__all__ = ["DuckDbProverAdapter", "scrub_prover_exception"]
