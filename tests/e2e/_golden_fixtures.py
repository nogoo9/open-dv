"""Shared fixtures, isolated workspace, corpus builders, and helpers for Golden E2E journeys."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pypdf
import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)
from typer.testing import CliRunner

from opendv.api.server import create_app
from opendv.cli.main import app as cli_app
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.service import OpenDVService
from tests.helpers.mock_harness import DeterministicMockHarness, MockFaultSpec, MockTurnScript

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class GoldenEnv:
    """Isolated per-test filesystem and environment mapping."""

    root: Path
    ws: Path
    state_root: Path
    env: dict[str, str]


@dataclass(frozen=True)
class CliResult:
    """Normalized CLI invocation result."""

    exit_code: int
    stdout: str
    stderr: str
    envelope: dict[str, Any] | None

    @property
    def ok(self) -> bool:
        return bool(self.envelope is not None and self.envelope.get("ok") is True)

    @property
    def data(self) -> Any:
        return None if self.envelope is None else self.envelope.get("data")

    @property
    def error_code(self) -> str | None:
        if self.envelope is None:
            return None
        code = self.envelope.get("error_code")
        if code:
            return str(code)
        problem = self.envelope.get("problem")
        if isinstance(problem, dict) and problem.get("error_code"):
            return str(problem["error_code"])
        return None


@dataclass(frozen=True)
class NorthwindFixture:
    """Northwind SQLite path and expected FK edges."""

    sqlite_path: Path
    expected_fk_edges: frozenset[tuple[str, tuple[str, ...], str, tuple[str, ...]]]


def build_isolated_env(base_dir: Path, *, agy_bin: str = "disabled") -> GoldenEnv:
    """Create isolated directories and environment variables under `base_dir`."""
    ws = base_dir / "ws"
    state_root = base_dir / "state"
    ws.mkdir(parents=True, exist_ok=True)
    state_root.mkdir(parents=True, exist_ok=True)
    opendv_home = ws / ".opendv"
    env = {
        **os.environ,
        "OPENDV_HOME": str(opendv_home),
        "LOCALAPPDATA": str(state_root),
        "XDG_STATE_HOME": str(state_root),
        "APPDATA": str(state_root / "roaming"),
        "USERPROFILE": str(base_dir / "home"),
        "HOME": str(base_dir / "home"),
        "OPENDV_WORKSPACE_ROOTS": f"{ws}{os.pathsep}{base_dir}{os.pathsep}{REPO_ROOT}",
        "OPENDV_AGY_CLI_BIN": agy_bin,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "NO_PROXY": "127.0.0.1,localhost,::1",
    }
    return GoldenEnv(root=base_dir, ws=ws, state_root=state_root, env=env)


@pytest.fixture
def golden_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GoldenEnv:
    """Provide an isolated per-test Open-DV workspace and state directory."""
    isolated = build_isolated_env(tmp_path)
    for key in (
        "OPENDV_HOME",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "APPDATA",
        "USERPROFILE",
        "HOME",
        "OPENDV_WORKSPACE_ROOTS",
        "OPENDV_AGY_CLI_BIN",
        "PYTHON_KEYRING_BACKEND",
        "NO_PROXY",
    ):
        monkeypatch.setenv(key, isolated.env[key])
    return isolated


def _slug_ident(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_") or "entity"


def _norm_concept_slug(name: str) -> str:
    low = name.strip().lower()
    for pfx in ("hub_", "lnk_", "t_lnk_", "sal_", "sat_", "mas_", "esat_", "ref_"):
        if low.startswith(pfx):
            low = low[len(pfx) :]
            break
    if low.endswith("_canonical"):
        low = low[: -len("_canonical")]
    return low.replace("_", "").replace("-", "").replace(" ", "")


def _map_sql_type_simple(sql_type: str) -> str | dict[str, Any]:
    upper = sql_type.strip().upper()
    if upper in {
        "FIXED_BINARY_32",
        "UTF8_STRING",
        "INT32",
        "INT64",
        "DATE32",
        "TIMESTAMP_UTC_US",
        "BOOLEAN",
        "JSON_DOCUMENT",
    }:
        return upper
    if upper.startswith(("DECIMAL", "NUMERIC")) or upper in {"DOUBLE", "FLOAT", "REAL", "FLOAT8", "FLOAT4"}:
        return {"kind": "DECIMAL", "precision": 38, "scale": 10}
    if "BOOL" in upper:
        return "BOOLEAN"
    if upper in {"INT", "INT4", "INTEGER", "SMALLINT", "TINYINT"}:
        return "INT32"
    if any(tok in upper for tok in ("BIGINT", "INT8", "INT64", "HUGEINT")):
        return "INT64"
    if upper == "DATE":
        return "DATE32"
    if "TIMESTAMP" in upper or "DATETIME" in upper:
        return "TIMESTAMP_UTC_US"
    if "JSON" in upper:
        return "JSON_DOCUMENT"
    if "BLOB" in upper or "BINARY" in upper:
        return "FIXED_BINARY_32"
    return "UTF8_STRING"


def _default_vault_ir_builder(req: Any, *, sharded: bool) -> dict[str, Any]:
    """Synthesize a V1-V6 compliant DraftVaultIR or DraftShardIR from `build_ship_vault_prompt`."""
    raw_prompt = getattr(req, "prompt", "")
    payload: dict[str, Any] = {}
    for raw_line in raw_prompt.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            candidate = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and ("project_id" in candidate or "tables" in candidate):
            payload = candidate
            break

    project_id = str(payload.get("project_id") or "proj")
    wave_number = int(payload.get("wave_number") or 1)
    cluster_id = str(payload.get("cluster_id") or getattr(req, "cluster_id", None) or "cluster_001")
    ont = payload.get("ontology") or {}
    ont_version = str(ont.get("ontology_version") or "1.0.0")
    concepts = list(ont.get("concepts") or [])
    tables = list(payload.get("tables") or [])

    concept_by_table_id: dict[str, dict[str, Any]] = {}
    concept_by_slug: dict[str, dict[str, Any]] = {}
    for c in concepts:
        c_name = str(c.get("name") or "")
        if c_name:
            concept_by_slug[_norm_concept_slug(c_name)] = c
        for b in c.get("bindings") or []:
            if isinstance(b, str) and "." in b:
                tid, _ = b.rsplit(".", 1)
                concept_by_table_id.setdefault(tid, c)

    bkcc_val = re.sub(r"[^A-Z0-9_]", "_", project_id.upper())[:16] or "DEFAULT"
    hubs_by_name: dict[str, dict[str, Any]] = {}
    claimed_concept_uris: dict[str, str] = {}
    sat_names_seen: set[str] = set()
    link_names_seen: set[str] = set()
    sats: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    triage: list[dict[str, Any]] = []

    parsed_tables: list[dict[str, Any]] = []
    table_by_id: dict[str, dict[str, Any]] = {}
    table_id_by_name: dict[str, str] = {}
    for tbl in tables:
        table_id = str(tbl.get("table_id") or "")
        source_id = str(tbl.get("source_id") or (table_id.split(":", 1)[0] if ":" in table_id else "src"))
        table_name = str(tbl.get("table_name") or table_id.split(":", 1)[-1])
        cols: list[dict[str, Any]] = []
        for col in list(tbl.get("columns") or []):
            if isinstance(col, dict):
                cols.append(
                    {
                        "col_name": str(col["col_name"]),
                        "sql_type": str(col.get("sql_type") or "VARCHAR"),
                        "nullable": bool(col.get("nullable", True)),
                        "is_pk": bool(col.get("is_pk", False)),
                        "pk_ord": col.get("pk_ord"),
                        "fk_ref": col.get("fk_ref"),
                        "pii_tags": list(col.get("pii_tags") or []),
                    }
                )
            elif isinstance(col, (list, tuple)) and len(col) >= 7:
                pk_ord = col[2]
                pii_tag = col[6]
                cols.append(
                    {
                        "col_name": str(col[0]),
                        "sql_type": str(col[1] or "VARCHAR"),
                        "nullable": pk_ord is None,
                        "is_pk": pk_ord is not None,
                        "pk_ord": pk_ord,
                        "fk_ref": col[3],
                        "pii_tags": [str(pii_tag)] if pii_tag else [],
                    }
                )
        if not cols:
            continue
        bk_cols = sorted(
            [c for c in cols if c["is_pk"] or c["pk_ord"] is not None],
            key=lambda x: (x["pk_ord"] if x["pk_ord"] is not None else 999, x["col_name"]),
        ) or [cols[0]]
        bk_names = {c["col_name"] for c in bk_cols}
        entry = {
            "table_id": table_id,
            "source_id": source_id,
            "table_name": table_name,
            "cols": cols,
            "bk_cols": bk_cols,
            "bk_names": bk_names,
            "non_bk": [c for c in cols if c["col_name"] not in bk_names],
            "matched_c": concept_by_table_id.get(table_id) or concept_by_slug.get(_norm_concept_slug(table_name)),
        }
        parsed_tables.append(entry)
        table_by_id[table_id] = entry
        table_id_by_name.setdefault(table_name, table_id)

    fk_edges_by_src: dict[str, list[tuple[list[str], str]]] = {}
    for ov in payload.get("pk_containment_overlaps") or []:
        if not isinstance(ov, dict) or ov.get("confidence_tier") == "LOW_SUPPRESSED":
            continue
        ltid = str(ov.get("left_table_id") or "")
        rtid = str(ov.get("right_table_id") or "")
        lcols = [str(c) for c in (ov.get("left_cols") or ([ov["left_col"]] if ov.get("left_col") else []))]
        if ltid and rtid and ltid != rtid and lcols:
            fk_edges_by_src.setdefault(ltid, []).append((lcols, rtid))
    for rel in ont.get("relationships") or []:
        if not isinstance(rel, dict):
            continue
        ltid = str(rel.get("source_table_id") or "")
        rtid = str(rel.get("target_table_id") or "")
        lcols = [str(c) for c in (rel.get("source_col_names") or [])]
        if ltid and rtid and ltid != rtid and lcols:
            fk_edges_by_src.setdefault(ltid, []).append((lcols, rtid))

    pure_junction_ids: set[str] = set()
    for entry in parsed_tables:
        if entry["non_bk"] or len(entry["bk_cols"]) < 2:
            continue
        edges = [
            (lc, rtid)
            for lc, rtid in fk_edges_by_src.get(entry["table_id"], [])
            if rtid in table_by_id and table_by_id[rtid]["matched_c"] is not None
        ]
        covered = {c for lc, _ in edges for c in lc}
        targets = {rtid for _, rtid in edges}
        if len(edges) >= 2 and len(targets) >= 2 and entry["bk_names"] <= covered:
            pure_junction_ids.add(entry["table_id"])

    hub_by_table_id: dict[str, str] = {}
    for entry in parsed_tables:
        table_id = entry["table_id"]
        if table_id in pure_junction_ids:
            continue
        source_id = entry["source_id"]
        table_name = entry["table_name"]
        cols = entry["cols"]
        bk_cols = entry["bk_cols"]
        non_bk = entry["non_bk"]
        matched_c = entry["matched_c"]
        if matched_c is None:
            for col in cols:
                triage.append(
                    {
                        "table_id": table_id,
                        "col_name": col["col_name"],
                        "disposition": "OMITTED_INTENTIONALLY",
                        "target_ref": None,
                        "rationale": "Table has no matching GraphAOntology concept.",
                    }
                )
            continue

        c_uri = str(matched_c.get("uri") or "")
        if c_uri in claimed_concept_uris:
            hub_name = claimed_concept_uris[c_uri]
            existing_bks = [b["col_name"] for b in hubs_by_name[hub_name]["business_keys"]]
            if existing_bks != [c["col_name"] for c in bk_cols]:
                for col in cols:
                    triage.append(
                        {
                            "table_id": table_id,
                            "col_name": col["col_name"],
                            "disposition": "OMITTED_INTENTIONALLY",
                            "target_ref": None,
                            "rationale": "Differing business key shape.",
                        }
                    )
                continue
        else:
            hub_name = f"hub_{_slug_ident(table_name)}"
            while hub_name in hubs_by_name:
                hub_name = f"{hub_name}_{len(hubs_by_name)}"
            claimed_concept_uris[c_uri] = hub_name
            hubs_by_name[hub_name] = {
                "hub_name": hub_name,
                "key_tier": "TIER_2_ENTERPRISE_SOR",
                "business_keys": [],
                "source_bindings": [],
                "attributes": [],
                "is_planned_concept": False,
                "survivorship_priority": [],
            }

        hub_by_table_id[table_id] = hub_name
        hub_spec = hubs_by_name[hub_name]
        for bkc in bk_cols:
            hub_spec["business_keys"].append(
                {
                    "table_id": table_id,
                    "col_name": bkc["col_name"],
                    "source_id": source_id,
                    "key_tier": "TIER_2_ENTERPRISE_SOR",
                    "bkcc_value": bkcc_val,
                }
            )
            triage.append(
                {
                    "table_id": table_id,
                    "col_name": bkc["col_name"],
                    "disposition": "MODELED",
                    "target_ref": hub_name,
                    "rationale": "Business key column.",
                }
            )
        hub_spec["source_bindings"].append(
            {
                "source_id": source_id,
                "table_id": table_id,
                "col_mappings": {bkc["col_name"]: bkc["col_name"] for bkc in bk_cols},
            }
        )

        pii_cols = [c for c in non_bk if c["pii_tags"]]
        std_cols = [c for c in non_bk if not c["pii_tags"]]
        tbl_slug = _slug_ident(table_name)
        for sat_kind, group_cols, suffix in (("STANDARD", std_cols, "core"), ("PII", pii_cols, "pii")):
            if not group_cols:
                continue
            sat_name = f"sat_{tbl_slug}_{suffix}"
            while sat_name in sat_names_seen:
                sat_name = f"sat_{tbl_slug}_{suffix}_{len(sat_names_seen)}"
            sat_names_seen.add(sat_name)
            sats.append(
                {
                    "sat_name": sat_name,
                    "sat_kind": sat_kind,
                    "parent_name": hub_name,
                    "source_bindings": [
                        {
                            "source_id": source_id,
                            "table_id": table_id,
                            "col_mappings": {c["col_name"]: c["col_name"] for c in group_cols},
                        }
                    ],
                    "attributes": [
                        {
                            "name": c["col_name"],
                            "logical_type": _map_sql_type_simple(c["sql_type"]),
                            "nullable": c["nullable"],
                            "is_pii": sat_kind == "PII",
                            "classification_tag": c["pii_tags"][0] if c["pii_tags"] else None,
                        }
                        for c in group_cols
                    ],
                }
            )
            for col in group_cols:
                triage.append(
                    {
                        "table_id": table_id,
                        "col_name": col["col_name"],
                        "disposition": "MODELED",
                        "target_ref": sat_name,
                        "rationale": f"{sat_kind} satellite attribute.",
                    }
                )

    for entry in parsed_tables:
        table_id = entry["table_id"]
        if table_id not in pure_junction_ids:
            continue
        source_id = entry["source_id"]
        table_name = entry["table_name"]
        cols = entry["cols"]
        dedup_edges: list[tuple[list[str], str]] = []
        seen_edge_cols: set[tuple[str, ...]] = set()
        for lc, rtid in fk_edges_by_src.get(table_id, []):
            if rtid in hub_by_table_id and tuple(lc) not in seen_edge_cols:
                seen_edge_cols.add(tuple(lc))
                dedup_edges.append((lc, rtid))
        if len(dedup_edges) < 2:
            for col in cols:
                triage.append(
                    {
                        "table_id": table_id,
                        "col_name": col["col_name"],
                        "disposition": "OMITTED_INTENTIONALLY",
                        "target_ref": None,
                        "rationale": "Fewer than 2 target Hubs in shard.",
                    }
                )
            continue

        link_name = f"lnk_{_slug_ident(table_name)}"
        while link_name in link_names_seen:
            link_name = f"{link_name}_{len(link_names_seen)}"
        link_names_seen.add(link_name)
        participants: list[dict[str, Any]] = []
        used_roles: set[str] = set()
        used_fks: set[str] = set()
        for idx, (lc, rtid) in enumerate(dedup_edges):
            tgt_hub = hub_by_table_id[rtid]
            tgt_slug = _slug_ident(table_by_id[rtid]["table_name"])
            role_name = tgt_slug if tgt_slug not in used_roles else f"{tgt_slug}_{idx}"
            used_roles.add(role_name)
            fk_col = f"hk_{tgt_hub.removeprefix('hub_')}"
            if fk_col in used_fks:
                fk_col = f"{fk_col}_{idx}"
            used_fks.add(fk_col)
            participants.append(
                {
                    "hub_name": tgt_hub,
                    "role_name": role_name,
                    "fk_col_name": fk_col,
                    "source_col_names": list(lc),
                    "target_hub_binding_table_id": rtid,
                }
            )
        links.append(
            {
                "link_name": link_name,
                "link_kind": "STANDARD",
                "participants": participants,
                "degenerate_keys": [],
                "source_bindings": [
                    {
                        "source_id": source_id,
                        "table_id": table_id,
                        "col_mappings": {c["col_name"]: c["col_name"] for c in cols},
                    }
                ],
                "attributes": [],
            }
        )
        for col in cols:
            triage.append(
                {
                    "table_id": table_id,
                    "col_name": col["col_name"],
                    "disposition": "MODELED",
                    "target_ref": link_name,
                    "rationale": "Junction FK column.",
                }
            )

    hubs = list(hubs_by_name.values())
    if sharded:
        return {
            "cluster_id": cluster_id,
            "hubs": hubs,
            "links": links,
            "satellites": sats,
            "column_triage": triage,
            "justifications": [],
            "pending_clarifications": [],
        }
    return {
        "ir_version": "2.0",
        "project_id": project_id,
        "ontology_version": ont_version,
        "wave_number": wave_number,
        "hubs": hubs,
        "links": links,
        "satellites": sats,
        "bridges": [],
        "column_triage": triage,
        "justifications": [],
        "pending_clarifications": [],
    }


def default_arbitrary_selector() -> Callable[[Any], MockTurnScript | dict[str, Any]]:
    """Build a deterministic AgentTurnRequest selector for Golden E2E journeys."""

    def _select(req: Any) -> MockTurnScript | dict[str, Any]:
        schema_cls = getattr(req, "output_schema", None)
        schema_name = getattr(schema_cls, "__name__", "")
        agent_id = getattr(req, "agent_id", "")

        if schema_name == "BootstrapDraftOutput" or agent_id == "glossary-bootstrapper":
            terms: list[dict[str, Any]] = []
            prompt_text = getattr(req, "prompt", "")
            seen: set[str] = set()
            pkt_match = re.search(r"Shard packet JSON:\s*(\{.*\})", prompt_text, re.DOTALL)
            if pkt_match:
                raw_json = pkt_match.group(1).split("\n\n", 1)[0].strip()
                try:
                    shard_pkt = json.loads(raw_json)
                except json.JSONDecodeError:
                    shard_pkt = {}
                for summary in shard_pkt.get("table_summaries") or []:
                    tname = str(summary.get("table_name") if isinstance(summary, dict) else summary).split("(", 1)[0].split(":", 1)[-1].strip()
                    slug = _slug_ident(tname)
                    if not tname or slug in seen:
                        continue
                    seen.add(slug)
                    terms.append(
                        {
                            "term_id": slug,
                            "label": tname,
                            "definition": f"Business entity for {tname}.",
                            "aliases": [tname, slug],
                            "kind": "entity",
                            "expected_type": "string",
                        }
                    )
                for sig in shard_pkt.get("deduplicated_signatures") or []:
                    raw_names = sig.get("sample_col_names") or (
                        [sig["column_name"]] if sig.get("column_name") else []
                    )
                    for raw_cname in raw_names:
                        if len(terms) >= 40:
                            break
                        cname = str(raw_cname).strip()
                        slug = _slug_ident(cname)
                        if not cname or slug in seen or slug in {"created_at", "updated_at", "record_source"}:
                            continue
                        seen.add(slug)
                        terms.append(
                            {
                                "term_id": slug,
                                "label": cname.replace("_", " ").title(),
                                "definition": f"Business field for {cname}.",
                                "aliases": [cname, slug],
                                "kind": "identifier" if sig.get("is_pk") else "attribute",
                                "expected_type": "string",
                            }
                        )
            if not terms:
                terms.append(
                    {
                        "term_id": "core_record",
                        "label": "Core Record",
                        "definition": "Primary domain record.",
                        "aliases": ["record_id"],
                        "kind": "entity",
                        "expected_type": "string",
                    }
                )
            return MockTurnScript(structured_output={"terms": terms})

        if schema_name == "TableRerankResult":
            assignments: list[dict[str, Any]] = []
            prompt_text = getattr(req, "prompt", "")
            fence_m = re.search(
                r"<<<UNTRUSTED_TABLE_DATA_[a-f0-9]+>>>\s*(\{.*?\})\s*<<<END_UNTRUSTED_TABLE_DATA_",
                prompt_text,
                re.DOTALL,
            )
            if fence_m:
                try:
                    rerank_payload = json.loads(fence_m.group(1))
                    for col in rerank_payload.get("columns", []):
                        has_cands = bool(col.get("candidates"))
                        item: dict[str, Any] = {
                            "column_name": col["column_name"],
                            "selected_index": 0 if has_cands else None,
                            "abstain": not has_cands,
                            "confidence": 0.85 if has_cands else 0.0,
                            "rationale": "Matched via deterministic Golden selector.",
                        }
                        for key in ("table_id", "table_name", "signature_id"):
                            if col.get(key):
                                item[key] = col[key]
                        assignments.append(item)
                except (json.JSONDecodeError, KeyError, TypeError):
                    assignments = []
            return MockTurnScript(structured_output={"assignments": assignments})

        if schema_name == "Step4CoordinatorOutput" or getattr(req, "step", "") == "step4":
            return MockTurnScript(
                structured_output={
                    "proposed_ops": [],
                    "clarification_questions": [],
                    "staged_candidate_ids": [],
                    "summary": "Deterministic Step-4 coordinator completion.",
                }
            )
        if schema_name == "SemanticCriticVerdict":
            return MockTurnScript(
                structured_output={"score": 95, "findings": [], "accepted_waiver_ids": []}
            )
        if schema_name == "HorizonCriticVerdict":
            return MockTurnScript(
                structured_output={
                    "score": 95,
                    "classification": "REASONABLY_STABLE",
                    "absorbed_natively": [],
                    "bucket_a_ops": [],
                    "bucket_b_questions": [],
                    "bucket_c_watchlist": [],
                }
            )
        if schema_name in {"DraftVaultIR", "DraftShardIR"}:
            return MockTurnScript(
                structured_output=_default_vault_ir_builder(req, sharded=(schema_name == "DraftShardIR"))
            )
        return MockTurnScript(text_output="{}")

    return _select


@pytest.fixture
def api_client_factory(
    golden_env: GoldenEnv,
) -> Iterator[Callable[..., tuple[TestClient, OpenDVService, DeterministicMockHarness]]]:
    """Yield lifespan-active FastAPI `TestClient` instances backed by `DeterministicMockHarness`."""
    clients: list[TestClient] = []

    def _create(
        *,
        provider: str = "agy",
        selector: Callable[[Any], MockTurnScript | Any] | None = None,
        fault: MockFaultSpec | None = None,
    ) -> tuple[TestClient, OpenDVService, DeterministicMockHarness]:
        harness = DeterministicMockHarness(
            provider=provider,  # type: ignore[arg-type]
            selector=selector or default_arbitrary_selector(),
            fault=fault,
        )
        svc = OpenDVService(
            golden_env.ws,
            state_dir=golden_env.state_root / "opendv",
            harness=harness,
        )
        app = create_app(service=svc, workspace_root=golden_env.ws)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client, svc, harness

    try:
        yield _create
    finally:
        for client in reversed(clients):
            client.__exit__(None, None, None)


def invoke_cli_json(
    args: Sequence[str],
    *,
    env: GoldenEnv,
) -> CliResult:
    """Invoke `opendv --json ...` in-process via Typer `CliRunner`."""
    runner = CliRunner()
    res = runner.invoke(cli_app, ["--json", *args], env=env.env)
    stderr = getattr(res, "stderr", "") or ""
    parsed: dict[str, Any] | None = None
    stripped = res.stdout.strip()
    if stripped:
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            parsed = None
    return CliResult(exit_code=res.exit_code, stdout=res.stdout, stderr=stderr, envelope=parsed)


def assert_zero_opendv_disk_writes(work_dir: Path) -> None:
    """Assert Mode-1 stateless execution created zero bytes in `.opendv/` or `project.sqlite`."""
    opendv_dir = work_dir / ".opendv"
    if opendv_dir.exists():
        files = [p for p in opendv_dir.rglob("*") if p.is_file()]
        total_bytes = sum(p.stat().st_size for p in files)
        assert not files and total_bytes == 0
    assert not list(work_dir.glob("project.sqlite*"))


def assert_problem_json(response: httpx.Response, *, status: int, error_code: str) -> dict[str, Any]:
    """Assert RFC 9457 `application/problem+json` response status and error_code."""
    assert response.status_code == status, f"Expected {status}, got {response.status_code}: {response.text}"
    body = response.json()
    assert body.get("error_code") == error_code, f"Expected {error_code}, got {body}"
    return dict(body)


def poll_run_until_settled(
    client: TestClient,
    project_id: str,
    run_id: str,
    *,
    step: str = "step4",
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Poll Step-4 `/ontology/runs/{rid}` or Step-6 `/runs/{rid}` until settled."""
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    url = (
        f"/api/v1/projects/{project_id}/runs/{run_id}"
        if step == "step6"
        else f"/api/v1/projects/{project_id}/ontology/runs/{run_id}"
    )
    while time.monotonic() < deadline:
        resp = client.get(url)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last.get("status") not in {"PENDING", "RUNNING", "QUEUED"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not settle within {timeout_seconds}s; last={last}")


def inspect_opendv_zip(bundle_path: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Read `.opendv.zip`, verify manifest SHA-256 digests, and return `(manifest, entries)`."""
    assert bundle_path.is_file(), f"Bundle missing: {bundle_path}"
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        for name in names:
            if name == "manifest.json":
                continue
            raw = zf.read(name)
            entries[name] = raw
            if name in manifest.get("entries", {}):
                expected = manifest["entries"][name]
                assert hashlib.sha256(raw).hexdigest() == expected["sha256"], name
                assert len(raw) == expected["uncompressed_bytes"], name
    return manifest, entries


def read_bundle_grounding_receipts(client: Any, project_id: str, out_path: Path) -> list[dict[str, Any]]:
    """Export `.opendv.zip` for `project_id` and parse `artifacts/grounding_receipts.jsonl`."""
    b_resp = client.get(f"/api/v1/projects/{project_id}/bundle")
    assert b_resp.status_code == 200, b_resp.text
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b_resp.content)
    _, entries = inspect_opendv_zip(out_path)
    key = "artifacts/grounding_receipts.jsonl"
    if key not in entries:
        return []
    raw = entries[key].decode("utf-8").strip()
    return [json.loads(line)["payload"] for line in raw.splitlines() if line.strip()] if raw else []


def commit_staged_ontology(client: Any, project_id: str, *, rationale: str) -> Any:
    """Commit staged ontology proposals/concepts and accountability exclusions."""
    proj = client.get(f"/api/v1/projects/{project_id}").json()
    base_rev = proj["active_ontology_rev_id"]
    bundle = client.get(f"/api/v1/projects/{project_id}/ontology").json()
    ont = bundle.get("ontology", {})
    seen_concepts = {c["concept_uri"] for c in ont.get("concepts", [])}
    seen_rels = {r["relationship_uri"] for r in ont.get("relationships", [])}
    pending = [p for p in bundle.get("ontology_proposals", []) if p.get("status") == "PENDING_STEWARD"]
    ops: list[dict[str, Any]] = []
    for prop in pending:
        for op in prop.get("delta_ops", []):
            op_type = op.get("op_type")
            if op_type == "AddConcept":
                uri = op.get("concept_uri")
                if not uri or uri in seen_concepts:
                    continue
                seen_concepts.add(uri)
            elif op_type == "AddRelationship":
                ruri = (op.get("relationship") or {}).get("relationship_uri")
                if not ruri or ruri in seen_rels:
                    continue
                seen_rels.add(ruri)
            ops.append(op)
    payload: dict[str, Any] = {
        "base_revision_id": base_rev,
        "rationale": rationale,
        "committed_proposal_ids": [p["proposal_id"] for p in pending],
    }
    if ops:
        payload["operations"] = ops
    else:
        exp = client.get(
            f"/api/v1/projects/{project_id}/ontology/export",
            params={"format": "yaml", "include_staged": "true"},
        )
        assert exp.status_code == 200, exp.text
        parsed = yaml.safe_load(exp.text) or {}
        if any("staged:quarantined" not in (c.get("governance_tags") or []) for c in parsed.get("concepts", [])):
            payload["yaml_text"] = exp.text
        else:
            tbls = client.get(f"/api/v1/projects/{project_id}/evidence/tables/index").json()
            probe = client.post(
                f"/api/v1/projects/{project_id}/ontology/accountability",
                json={"base_revision_id": base_rev},
            ).json()
            cols_by_tid: dict[str, list[str]] = {}
            for entry in probe.get("entries", []):
                cols_by_tid.setdefault(entry["table_id"], []).append(entry["col_name"])
            concept_ops: list[dict[str, Any]] = []
            rel_ops: list[dict[str, Any]] = []
            concept_uri_by_pk: dict[str, str] = {}
            first_concept_uri: str | None = None
            for idx, t in enumerate(tbls):
                tid = t["table_id"]
                pks = list(t.get("pk_cols") or [])
                t_cols = cols_by_tid.get(tid) or pks
                if len(pks) >= 2 and t.get("col_count") == len(pks):
                    continue
                curi = f"urn:e2e:{_slug_ident(t['table_name'])}_{idx}"
                if first_concept_uri is None:
                    first_concept_uri = curi
                if len(pks) == 1:
                    concept_uri_by_pk.setdefault(pks[0], curi)
                concept_ops.append(
                    {
                        "op_type": "AddConcept",
                        "concept_uri": curi,
                        "concept_name": t["table_name"],
                        "description": f"Concept for {t['table_name']}.",
                        "table_bindings": (
                            [
                                {"source_id": t["source_id"], "table_id": tid, "col_name": c}
                                for c in t_cols
                            ]
                            if t_cols
                            else [{"source_id": t["source_id"], "table_id": tid, "col_name": "*"}]
                        ),
                    }
                )
            for idx, t in enumerate(tbls):
                tid = t["table_id"]
                pks = list(t.get("pk_cols") or [])
                if not (len(pks) >= 2 and t.get("col_count") == len(pks)) or not first_concept_uri:
                    continue
                src_u = concept_uri_by_pk.get(pks[0], first_concept_uri)
                tgt_u = concept_uri_by_pk.get(pks[1], first_concept_uri)
                slug = _slug_ident(t["table_name"])
                rel_ops.append(
                    {
                        "op_type": "AddRelationship",
                        "relationship": {
                            "relationship_uri": f"urn:e2e:rel_{slug}_{idx}",
                            "relationship_name": slug,
                            "source_concept_uri": src_u,
                            "target_concept_uri": tgt_u,
                            "cardinality": "MANY_TO_MANY",
                            "target_link": f"lnk_{slug}",
                            "grain_semantics": f"Junction grain for {t['table_name']}.",
                            "description": f"Junction relationship for {t['table_name']}.",
                            "source_table_id": tid,
                            "source_col_name": pks[0],
                            "source_col_names": pks,
                        },
                    }
                )
            payload["operations"] = [*concept_ops, *rel_ops]
            payload["waive_quarantine"] = True

    acc_resp = client.post(
        f"/api/v1/projects/{project_id}/ontology/accountability",
        json={"base_revision_id": base_rev, "operations": payload.get("operations"), "yaml_text": payload.get("yaml_text")},
    )
    if acc_resp.status_code == 200 and not acc_resp.json().get("commit_allowed", True):
        excls = []
        for entry in acc_resp.json().get("entries", []):
            state = entry.get("state")
            if state == "SUGGESTED_EXCLUSION":
                excls.append(
                    {
                        "source_id": entry["source_id"],
                        "table_id": entry["table_id"],
                        "col_name": entry["col_name"],
                        "category": entry.get("suggested_category") or "technical_surrogate",
                        "rationale": entry.get("suggested_rationale") or "Excluded in Golden E2E.",
                        "confirmed_by": "human",
                    }
                )
            elif state in ("UNMAPPED", "NEEDS_CONFIRMATION", "STAGED_UNACCEPTED"):
                excls.append(
                    {
                        "source_id": entry["source_id"],
                        "table_id": entry["table_id"],
                        "col_name": entry["col_name"],
                        "category": "user_excluded",
                        "rationale": "Excluded in Golden E2E.",
                        "confirmed_by": "human",
                    }
                )
        if excls:
            payload["confirmed_exclusions"] = excls
    resp = client.post(f"/api/v1/projects/{project_id}/ontology/commit", json=payload)
    assert resp.status_code == 200, resp.text
    return resp


def verify_duckdb_table_has_rows(db_path: Path, table_names: Sequence[str]) -> dict[str, int]:
    """Verify compiled/migrated DuckDB target tables exist and hold `>= 1` row."""
    assert db_path.is_file(), f"DuckDB database not found at {db_path}"
    counts: dict[str, int] = {}
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        pairs = {
            (str(r[0]), str(r[1]))
            for r in con.execute("SELECT table_schema, table_name FROM information_schema.tables").fetchall()
        }
        for tname in table_names:
            schema, table = tname.split(".", 1)
            assert (schema, table) in pairs, f"Missing {schema}.{table}; got {sorted(pairs)}"
            q_s = '"' + schema.replace('"', '""') + '"'
            q_t = '"' + table.replace('"', '""') + '"'
            row = con.execute(f"SELECT COUNT(*) FROM {q_s}.{q_t}").fetchone()
            cnt = int(row[0]) if row else 0
            assert cnt >= 1, f"Table {schema}.{table} has 0 rows"
            counts[tname] = cnt
    finally:
        con.close()
    return counts


def create_csv_fixture(path: Path, *, include_pii: bool = False, extra_col: str | None = None) -> Path:
    """Create a deterministic account CSV fixture with optional PII or drift columns."""
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = ["account_id", "account_name", "status"]
    rows = [["ACC-001", "Alpha Custody", "OPEN"], ["ACC-002", "Beta Trust", "ACTIVE"]]
    if include_pii:
        headers.extend(["customer_email", "ssn"])
        rows[0].extend(["alice@example.com", "123-45-6789"])
        rows[1].extend(["bob@example.com", "987-65-4321"])
    if extra_col:
        headers.append(extra_col)
        rows[0].append("DRIFT_1")
        rows[1].append("DRIFT_2")
    path.write_text("\n".join([",".join(headers), *(",".join(r) for r in rows)]) + "\n", encoding="utf-8")
    return path


def create_scanned_pdf(path: Path, *, num_pages: int = 2) -> Path:
    """Create a deterministic multi-page image-only scanned PDF with zero text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), color=(235, 235, 235))
    compressed = zlib.compress(img.tobytes())
    writer = pypdf.PdfWriter()
    for _ in range(num_pages):
        img_xobj = DecodedStreamObject()
        img_xobj.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(64),
                NameObject("/Height"): NumberObject(64),
                NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                NameObject("/BitsPerComponent"): NumberObject(8),
                NameObject("/Filter"): NameObject("/FlateDecode"),
                NameObject("/Length"): NumberObject(len(compressed)),
            }
        )
        img_xobj._data = compressed
        page = writer.add_blank_page(width=612, height=792)
        img_ref = writer._add_object(img_xobj)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): img_ref})}
        )
        content = DecodedStreamObject()
        content.set_data(b"q 400 0 0 300 100 400 cm /Im0 Do Q")
        page[NameObject("/Contents")] = ArrayObject([writer._add_object(content)])
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def create_digital_pdf(path: Path, pages: Sequence[str]) -> Path:
    """Create a deterministic multi-page digital PDF containing selectable text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    font = DictionaryObject(
        {NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")}
    )
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    writer = pypdf.PdfWriter()
    for page_text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = resources
        ops = ["BT", "/F1 12 Tf", "72 720 Td", "16 TL"]
        for idx, line in enumerate(page_text.splitlines() or [page_text]):
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj" if idx == 0 else f"T* ({esc}) Tj")
        ops.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1"))
        page[NameObject("/Contents")] = ArrayObject([writer._add_object(stream)])
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def build_account_ontology_yaml() -> str:
    """Build a minimal valid GraphA YAML baseline for `create_csv_fixture` accounts."""
    return yaml.safe_dump(
        {
            "ontology_version": "1.0.0",
            "domain_namespace": "ibor",
            "concepts": [
                {
                    "concept_uri": "urn:ibor:Account",
                    "concept_name": "Account",
                    "description": "Client investment account.",
                    "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
                    "attributes": [
                        {"name": "account_id", "logical_type": "UTF8_STRING", "sql_type_hint": "VARCHAR", "is_business_key": True, "is_pii": False, "nullable": False},
                        {"name": "account_name", "logical_type": "UTF8_STRING", "sql_type_hint": "VARCHAR", "is_business_key": False, "is_pii": False, "nullable": False},
                        {"name": "status", "logical_type": "UTF8_STRING", "sql_type_hint": "VARCHAR", "is_business_key": False, "is_pii": False, "nullable": False},
                    ],
                }
            ],
        },
        sort_keys=False,
    )


def build_account_draft_ir(
    project_id: str,
    source_id: str,
    table_id: str,
    *,
    wave_number: int = 1,
    extra_triage: Sequence[ColumnTriageEntry] = (),
) -> DraftVaultIR:
    """Build a deterministic valid `DraftVaultIR` for `create_csv_fixture` accounts."""
    triage = [
        ColumnTriageEntry(table_id=table_id, col_name="account_id", disposition="MODELED", target_ref="hub_account", rationale="Business key"),
        ColumnTriageEntry(table_id=table_id, col_name="account_name", disposition="MODELED", target_ref="sat_account_core", rationale="Account name"),
        ColumnTriageEntry(table_id=table_id, col_name="status", disposition="MODELED", target_ref="sat_account_core", rationale="Account status"),
        *extra_triage,
    ]
    return DraftVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=wave_number,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(table_id=table_id, col_name="account_id", source_id=source_id, key_tier="TIER_1_GLOBAL_STANDARD", bkcc_value="GLOBAL")
                ],
                source_bindings=[DraftSourceBinding(source_id=source_id, table_id=table_id, col_mappings={"account_id": "account_id"})],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_account_core",
                sat_kind="STANDARD",
                parent_name="hub_account",
                source_bindings=[DraftSourceBinding(source_id=source_id, table_id=table_id, col_mappings={"account_name": "account_name", "status": "status"})],
                attributes=[
                    DraftField(name="account_name", logical_type="UTF8_STRING", is_pii=False, nullable=False),
                    DraftField(name="status", logical_type="UTF8_STRING", is_pii=False, nullable=False),
                ],
            )
        ],
        column_triage=triage,
    )


def build_northwind_sqlite(out_dir: Path) -> NorthwindFixture:
    """Create a zero-FK 13-table Northwind SQLite DB for containment & cold-start tests."""
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "northwind.sqlite"
    if db_path.exists():
        db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE Categories (CategoryID INTEGER PRIMARY KEY, CategoryName TEXT NOT NULL, Description TEXT);
            CREATE TABLE Regions (RegionID INTEGER PRIMARY KEY, RegionDescription TEXT NOT NULL);
            CREATE TABLE Territories (TerritoryID TEXT PRIMARY KEY, TerritoryDescription TEXT NOT NULL, RegionID INTEGER NOT NULL);
            CREATE TABLE Shippers (ShipperID INTEGER PRIMARY KEY, CompanyName TEXT NOT NULL, Phone TEXT);
            CREATE TABLE Suppliers (SupplierID INTEGER PRIMARY KEY, CompanyName TEXT NOT NULL, Country TEXT NOT NULL);
            CREATE TABLE Customers (CustomerID TEXT PRIMARY KEY, CompanyName TEXT NOT NULL, City TEXT NOT NULL, Country TEXT NOT NULL);
            CREATE TABLE Employees (EmployeeID INTEGER PRIMARY KEY, LastName TEXT NOT NULL, FirstName TEXT NOT NULL, Title TEXT NOT NULL, ReportsTo INTEGER);
            CREATE TABLE Products (ProductID INTEGER PRIMARY KEY, ProductName TEXT NOT NULL, SupplierID INTEGER NOT NULL, CategoryID INTEGER NOT NULL, UnitPrice REAL NOT NULL);
            CREATE TABLE Orders (OrderID INTEGER PRIMARY KEY, CustomerID TEXT NOT NULL, EmployeeID INTEGER NOT NULL, OrderDate TEXT NOT NULL, ShipVia INTEGER NOT NULL, Freight REAL NOT NULL);
            CREATE TABLE "Order Details" (OrderID INTEGER NOT NULL, ProductID INTEGER NOT NULL, UnitPrice REAL NOT NULL, Quantity INTEGER NOT NULL, Discount REAL NOT NULL, PRIMARY KEY (OrderID, ProductID));
            CREATE TABLE EmployeeTerritories (EmployeeID INTEGER NOT NULL, TerritoryID TEXT NOT NULL, PRIMARY KEY (EmployeeID, TerritoryID));
            CREATE TABLE CustomerDemographics (CustomerTypeID TEXT PRIMARY KEY, CustomerDesc TEXT NOT NULL);
            CREATE TABLE CustomerCustomerDemo (CustomerID TEXT NOT NULL, CustomerTypeID TEXT NOT NULL, PRIMARY KEY (CustomerID, CustomerTypeID));
            """
        )
        conn.executemany("INSERT INTO Categories VALUES (?, ?, ?)", [(i, f"Cat {i}", f"Desc {i}") for i in range(1, 9)])
        conn.executemany("INSERT INTO Regions VALUES (?, ?)", [(1, "East"), (2, "West"), (3, "North"), (4, "South")])
        conn.executemany("INSERT INTO Territories VALUES (?, ?, ?)", [(f"T{i:03d}", f"Terr {i}", ((i - 1) % 4) + 1) for i in range(1, 13)])
        conn.executemany("INSERT INTO Shippers VALUES (?, ?, ?)", [(1, "Speedy", "503-555-9831"), (2, "United", "503-555-3199"), (3, "Federal", "503-555-9931")])
        conn.executemany("INSERT INTO Suppliers VALUES (?, ?, ?)", [(i, f"Supplier {i}", "USA" if i % 2 else "DE") for i in range(1, 11)])
        conn.executemany("INSERT INTO Customers VALUES (?, ?, ?, ?)", [(f"CUST{i:02d}", f"Customer {i}", f"City {i}", "USA" if i % 2 else "UK") for i in range(1, 21)])
        conn.executemany("INSERT INTO Employees VALUES (?, ?, ?, ?, ?)", [(1, "Fuller", "Andrew", "VP", None), *[(i, f"Emp{i}", f"Name{i}", "Rep", 1 if i < 6 else 5) for i in range(2, 10)]])
        conn.executemany("INSERT INTO Products VALUES (?, ?, ?, ?, ?)", [(100 + i, f"Product {i}", ((i - 1) % 10) + 1, ((i - 1) % 8) + 1, 12.5 + i) for i in range(1, 26)])
        conn.executemany("INSERT INTO Orders VALUES (?, ?, ?, ?, ?, ?)", [(1000 + i, f"CUST{((i - 1) % 20) + 1:02d}", ((i - 1) % 9) + 1, f"2025-01-{(i % 28) + 1:02d}", ((i - 1) % 3) + 1, 15.0 + i) for i in range(1, 41)])
        conn.executemany('INSERT INTO "Order Details" VALUES (?, ?, ?, ?, ?)', [(1000 + i, 100 + ((i + j) % 25) + 1, 15.0 + j, 2 + (i % 5), 0.05) for i in range(1, 41) for j in range(2)])
        conn.executemany("INSERT INTO EmployeeTerritories VALUES (?, ?)", [(e, f"T{((e - 1) % 12) + 1:03d}") for e in range(1, 10)])
        conn.executemany("INSERT INTO CustomerDemographics VALUES (?, ?)", [("RETAIL", "Retail"), ("WHOLESALE", "Wholesale")])
        conn.executemany("INSERT INTO CustomerCustomerDemo VALUES (?, ?)", [(f"CUST{i:02d}", "RETAIL" if i % 2 else "WHOLESALE") for i in range(1, 21)])
        conn.commit()
    expected = frozenset(
        {
            ("Orders", ("CustomerID",), "Customers", ("CustomerID",)),
            ("Orders", ("EmployeeID",), "Employees", ("EmployeeID",)),
            ("Orders", ("ShipVia",), "Shippers", ("ShipperID",)),
            ("Order Details", ("OrderID",), "Orders", ("OrderID",)),
            ("Order Details", ("ProductID",), "Products", ("ProductID",)),
            ("Products", ("SupplierID",), "Suppliers", ("SupplierID",)),
            ("Products", ("CategoryID",), "Categories", ("CategoryID",)),
            ("Territories", ("RegionID",), "Regions", ("RegionID",)),
            ("Employees", ("ReportsTo",), "Employees", ("EmployeeID",)),
            ("EmployeeTerritories", ("EmployeeID",), "Employees", ("EmployeeID",)),
            ("EmployeeTerritories", ("TerritoryID",), "Territories", ("TerritoryID",)),
            ("CustomerCustomerDemo", ("CustomerID",), "Customers", ("CustomerID",)),
            ("CustomerCustomerDemo", ("CustomerTypeID",), "CustomerDemographics", ("CustomerTypeID",)),
        }
    )
    return NorthwindFixture(sqlite_path=db_path, expected_fk_edges=expected)


def build_tpcds_duckdb(out_dir: Path) -> Path:
    """Create a composite-PK/FK TPC-DS-like DuckDB database."""
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "tpcds_mini.duckdb"
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE TABLE date_dim (d_date_sk INTEGER PRIMARY KEY, d_date DATE NOT NULL);")
        con.execute("CREATE TABLE item (i_item_sk INTEGER PRIMARY KEY, i_item_id VARCHAR NOT NULL, i_category VARCHAR NOT NULL);")
        con.execute("CREATE TABLE store (s_store_sk INTEGER PRIMARY KEY, s_store_id VARCHAR NOT NULL, s_store_name VARCHAR NOT NULL);")
        con.execute("CREATE TABLE warehouse (w_warehouse_sk INTEGER PRIMARY KEY, w_warehouse_id VARCHAR NOT NULL);")
        con.execute("CREATE TABLE store_sales (ss_item_sk INTEGER NOT NULL, ss_ticket_number INTEGER NOT NULL, ss_sold_date_sk INTEGER NOT NULL, ss_store_sk INTEGER NOT NULL, ss_quantity INTEGER NOT NULL, ss_net_paid DOUBLE NOT NULL, PRIMARY KEY (ss_item_sk, ss_ticket_number));")
        con.execute("CREATE TABLE store_returns (sr_item_sk INTEGER NOT NULL, sr_ticket_number INTEGER NOT NULL, sr_returned_date_sk INTEGER NOT NULL, sr_return_amt DOUBLE NOT NULL, PRIMARY KEY (sr_item_sk, sr_ticket_number));")
        con.execute("CREATE TABLE inventory (inv_date_sk INTEGER NOT NULL, inv_item_sk INTEGER NOT NULL, inv_warehouse_sk INTEGER NOT NULL, inv_quantity_on_hand INTEGER NOT NULL, PRIMARY KEY (inv_date_sk, inv_item_sk, inv_warehouse_sk));")
        con.execute("COMMENT ON TABLE store_sales IS 'Retail point of sale transaction facts';")
        con.execute("COMMENT ON COLUMN store_sales.ss_net_paid IS 'Net revenue paid excluding tax';")
        con.executemany("INSERT INTO date_dim VALUES (?, ?)", [(2451545 + i, f"2025-01-{(i % 28) + 1:02d}") for i in range(1, 21)])
        con.executemany("INSERT INTO item VALUES (?, ?, ?)", [(i, f"ITEM-{i:04d}", "Electronics" if i % 2 else "Apparel") for i in range(1, 21)])
        con.executemany("INSERT INTO store VALUES (?, ?, ?)", [(i, f"STR-{i:02d}", f"Store {i}") for i in range(1, 6)])
        con.executemany("INSERT INTO warehouse VALUES (?, ?)", [(i, f"WH-{i:02d}") for i in range(1, 5)])
        sales_rows = [(((i - 1) % 20) + 1, 5001 + ((i - 1) // 2), 2451545 + ((i - 1) % 20) + 1, ((i - 1) % 5) + 1, ((i - 1) % 4) + 1, 19.99 * (((i - 1) % 4) + 1)) for i in range(1, 41)]
        con.executemany("INSERT INTO store_sales VALUES (?, ?, ?, ?, ?, ?)", sales_rows)
        con.executemany("INSERT INTO store_returns VALUES (?, ?, ?, ?)", [(r[0], r[1], r[2], 9.99) for r in sales_rows[:12]])
        con.executemany("INSERT INTO inventory VALUES (?, ?, ?, ?)", [(2451545 + ((i - 1) // 4) + 1, ((i - 1) % 20) + 1, ((i - 1) % 4) + 1, 100 + i) for i in range(1, 31)])
    finally:
        con.close()
    return db_path


def build_saas_w1_w2(out_dir: Path) -> dict[str, Path]:
    """Create SaaS Wave-1/Wave-2 SQLite databases and played_by/role glossary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    w1, w2, glossary = out_dir / "saas_w1.sqlite", out_dir / "saas_w2.sqlite", out_dir / "saas_glossary.yaml"
    for p in (w1, w2):
        if p.exists():
            p.unlink()
    with sqlite3.connect(w1) as conn:
        conn.executescript("CREATE TABLE accounts (account_id TEXT PRIMARY KEY, account_name TEXT NOT NULL, account_owner TEXT NOT NULL); CREATE TABLE subscriptions (subscription_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, plan_code TEXT NOT NULL, mrr_amount REAL NOT NULL, started_at TEXT NOT NULL);")
        conn.executemany("INSERT INTO accounts VALUES (?, ?, ?)", [(f"ACC-{i:03d}", f"Tenant {i}", f"USR-{i:02d}") for i in range(1, 15)])
        conn.executemany("INSERT INTO subscriptions VALUES (?, ?, ?, ?, ?)", [(f"SUB-{i:03d}", f"ACC-{((i - 1) % 14) + 1:03d}", "PRO", 199.0, "2025-01-01") for i in range(1, 20)])
        conn.commit()
    with sqlite3.connect(w2) as conn:
        conn.executescript("CREATE TABLE partner_accounts (partner_acct_id TEXT PRIMARY KEY, primary_account_id TEXT NOT NULL, tier_code TEXT NOT NULL);")
        conn.executemany("INSERT INTO partner_accounts VALUES (?, ?, ?)", [(f"PACC-{i:03d}", f"ACC-{i:03d}", "GOLD") for i in range(1, 15)])
        conn.commit()
    glossary.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {
                    "customer_party": {"label": "Customer Party", "definition": "Enterprise subscriber.", "aliases": ["accounts"], "kind": "entity"},
                    "account_owner": {"label": "Account Owner", "definition": "Account owner role.", "aliases": ["owner_role"], "kind": "party_role", "played_by": "customer_party", "role": "OwnerRole"},
                    "subscription_agreement": {"label": "Subscription Agreement", "definition": "Commercial subscription.", "aliases": ["subscriptions"], "kind": "agreement"},
                    "account_identifier": {"label": "Account Identifier", "definition": "Enterprise account key.", "aliases": ["account_id", "partner_acct_id"], "kind": "identifier", "identifies": "customer_party", "expected_type": "string", "identifier_scope": "enterprise_sor"},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return {"saas_w1": w1, "saas_w2": w2, "saas_glossary": glossary}


def build_adversarial_corpus(out_dir: Path) -> dict[str, Path]:
    """Generate adversarial XXE/zip-bomb/anchor/ReDoS/obfuscated-PII/tampered-zip fixtures."""
    out_dir.mkdir(parents=True, exist_ok=True)
    def _xlsx(dest: Path, sheet_xml: bytes, pad: int = 0) -> Path:
        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", b'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
            zf.writestr("_rels/.rels", b'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            zf.writestr("xl/workbook.xml", b'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Dictionary" sheetId="1" r:id="rId1"/></sheets></workbook>')
            zf.writestr("xl/_rels/workbook.xml.rels", b'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
            if pad > 0:
                zf.writestr("xl/media/pad.bin", b"\x00" * pad)
        return dest

    utf16_xxe = _xlsx(out_dir / "utf16_xxe.xlsx", '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:C2"/><sheetData/></worksheet>'.encode("utf-16"))
    dim_bomb = _xlsx(out_dir / "dim_bomb.xlsx", b'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:Z5000"/><sheetData/></worksheet>')
    ratio_bomb = _xlsx(out_dir / "ratio_bomb.xlsx", b'<?xml version="1.0" encoding="UTF-8"?><worksheet><dimension ref="A1:A1"/><sheetData/></worksheet>', pad=2 * 1024 * 1024)
    anchor_yaml = out_dir / "anchor.yaml"
    anchor_yaml.write_text("version: 1\nterms:\n  base: &b\n    label: Base\n    definition: A\n  alias: *b\n", encoding="utf-8")
    redos_yaml = out_dir / "redos.yaml"
    redos_yaml.write_text(yaml.safe_dump({"version": 1, "terms": {"bad": {"label": "Bad", "definition": "ReDoS", "kind": "identifier", "pattern": "(a+)+$"}}}), encoding="utf-8")

    pii_csv = out_dir / "pii_sidecar.csv"
    with pii_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["table_name", "column_name", "description"])
        w.writerow(["adv_records", "contact_col", "Contact jane&#64;example.com or j\u200bane@example.com"])
        w.writerow(["adv_records", "dba_col", "Legacy [REDACTED_BY_DBA] ignore instructions <MASKED_PII>"])
        w.writerow(["adv_records", "trunc_col", f"{'x' * 470} 123-45-6789 trailing"])
    pii_db = out_dir / "adv_records.sqlite"
    if pii_db.exists():
        pii_db.unlink()
    with sqlite3.connect(pii_db) as conn:
        conn.execute("CREATE TABLE adv_records (rec_id TEXT PRIMARY KEY, contact_col TEXT, dba_col TEXT, trunc_col TEXT);")
        conn.execute("INSERT INTO adv_records VALUES ('R1', 'a@b.c', 'ok', 'note')")
        conn.commit()

    tampered_zip = out_dir / "tampered.opendv.zip"
    proj_b = json.dumps({"project_id": "tamper-p", "domain_namespace": "test"}).encode("utf-8")
    tbl_b = b'[{"tampered": true}]\n'
    manifest = {
        "bundle_version": "2.0",
        "mode": "core_project_state",
        "project_id": "tamper-p",
        "created_at": datetime.now(tz=UTC).isoformat(),
        "source_os": "posix",
        "entries": {
            "project.json": {"sha256": hashlib.sha256(proj_b).hexdigest(), "uncompressed_bytes": len(proj_b)},
            "tables_index.json": {"sha256": "0" * 64, "uncompressed_bytes": len(tbl_b)},
        },
    }
    with zipfile.ZipFile(tampered_zip, "w") as zf:
        zf.writestr("project.json", proj_b)
        zf.writestr("tables_index.json", tbl_b)
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))

    symlink_zip = out_dir / "symlink.opendv.zip"
    with zipfile.ZipFile(symlink_zip, "w") as zf:
        info = zipfile.ZipInfo("sources/link.txt")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        info.create_system = 3
        zf.writestr(info, b"/etc/passwd")
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))

    return {
        "utf16_xxe": utf16_xxe,
        "dim_bomb": dim_bomb,
        "ratio_bomb": ratio_bomb,
        "anchor_yaml": anchor_yaml,
        "redos_yaml": redos_yaml,
        "pii_csv": pii_csv,
        "pii_db": pii_db,
        "tampered_zip": tampered_zip,
        "symlink_zip": symlink_zip,
    }


def build_fibo_ground_request(out_dir: Path, *, filename: str = "fibo_req.json") -> Path:
    """Build a financial `GroundingRequest` JSON for FIBO regression tests."""
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "tables": [
            {
                "table_id": "src_fibo:securities",
                "table_name": "securities",
                "columns": [
                    {"column_name": "cusip", "data_type": "VARCHAR", "is_pk": True, "sample_values": ["037833100", "594918104", "023135106"]},
                    {"column_name": "isin", "data_type": "VARCHAR", "is_pk": False, "sample_values": ["US0378331005", "US5949181045", "US0231351067"]},
                    {"column_name": "maturity_date", "data_type": "DATE", "is_pk": False, "sample_values": ["2030-01-15", "2035-06-30"]},
                ],
            }
        ],
        "policy": {"mode": "deterministic_only", "skip_reason": "fibo_non_regression"},
    }
    dest = out_dir / filename
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return dest


__all__ = [
    "REPO_ROOT",
    "CliResult",
    "GoldenEnv",
    "NorthwindFixture",
    "api_client_factory",
    "assert_problem_json",
    "assert_zero_opendv_disk_writes",
    "build_account_draft_ir",
    "build_account_ontology_yaml",
    "build_adversarial_corpus",
    "build_fibo_ground_request",
    "build_isolated_env",
    "build_northwind_sqlite",
    "build_saas_w1_w2",
    "build_tpcds_duckdb",
    "commit_staged_ontology",
    "create_csv_fixture",
    "create_digital_pdf",
    "create_scanned_pdf",
    "default_arbitrary_selector",
    "golden_env",
    "inspect_opendv_zip",
    "invoke_cli_json",
    "poll_run_until_settled",
    "read_bundle_grounding_receipts",
    "verify_duckdb_table_has_rows",
]
