"""Per-test isolated workspace, fake `agy` CLI, and DeterministicMockHarness API fixtures."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opendv.api.server import create_app
from opendv.service import OpenDVService
from tests.helpers.mock_harness import DeterministicMockHarness, MockFaultSpec, MockTurnScript


@dataclass(frozen=True)
class IsolatedE2EEnv:
    """Isolated per-test filesystem and environment mapping."""

    root: Path
    ws: Path
    state_root: Path
    env: dict[str, str]


def build_isolated_env_vars(
    base_dir: Path,
    *,
    agy_bin: str = "disabled",
    extra_workspace_roots: tuple[Path, ...] = (),
) -> IsolatedE2EEnv:
    """Create isolated workspace/state directories and environment variables."""
    ws = base_dir / "ws"
    state_root = base_dir / "state"
    roaming = state_root / "Roaming"
    ws.mkdir(parents=True, exist_ok=True)
    state_root.mkdir(parents=True, exist_ok=True)
    roaming.mkdir(parents=True, exist_ok=True)
    roots = [ws, base_dir, *extra_workspace_roots]
    ws_roots_str = os.pathsep.join(str(p) for p in roots)
    env = os.environ.copy()
    for llm_key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        env.pop(llm_key, None)
    env.update(
        {
            "OPENDV_HOME": str(ws / ".opendv"),
            "OPENDV_WORKSPACE_ROOTS": ws_roots_str,
            "HOME": str(state_root),
            "USERPROFILE": str(state_root),
            "LOCALAPPDATA": str(state_root),
            "APPDATA": str(roaming),
            "XDG_STATE_HOME": str(state_root),
            "XDG_DATA_HOME": str(state_root),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "OPENDV_AGY_CLI_BIN": agy_bin,
        }
    )
    return IsolatedE2EEnv(root=base_dir, ws=ws, state_root=state_root, env=env)


def apply_isolated_env(monkeypatch: pytest.MonkeyPatch, isolated: IsolatedE2EEnv) -> None:
    """Apply isolated environment variables via monkeypatch without mutating host state."""
    for llm_key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(llm_key, raising=False)
    for key, val in isolated.env.items():
        if key.startswith(("OPENDV_", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "XDG_", "PYTHON_KEYRING")):
            monkeypatch.setenv(key, val)


def create_fake_agy_binary(
    directory: Path,
    *,
    mode: str = "valid",
    terms_override: list[dict[str, Any]] | None = None,
) -> Path:
    """Create a cross-platform fake `agy` CLI script driven by `OPENDV_AGY_CLI_BIN`."""
    directory.mkdir(parents=True, exist_ok=True)
    py_script = directory / "fake_agy_e2e.py"
    counter_file = directory / "fake_agy_calls.txt"
    terms_payload = terms_override or [
        {
            "term_id": "order",
            "label": "Order",
            "definition": "Customer purchase order header record.",
            "aliases": ["orders", "order_id"],
            "kind": "entity",
            "expected_type": "string",
            "identifies": None,
            "domain_entity": None,
            "target_entity": None,
            "parent": None,
            "played_by": None,
            "role": None,
            "identifier_scope": "enterprise_sor",
            "pii_category_hint": None,
            "allowed_values": [],
            "pattern": None,
        },
        {
            "term_id": "customer",
            "label": "Customer",
            "definition": "Purchasing customer party.",
            "aliases": ["customers", "customer_id"],
            "kind": "entity",
            "expected_type": "string",
            "identifies": None,
            "domain_entity": None,
            "target_entity": None,
            "parent": None,
            "played_by": None,
            "role": None,
            "identifier_scope": "enterprise_sor",
            "pii_category_hint": None,
            "allowed_values": [],
            "pattern": None,
        },
    ]
    script_body = f'''import json, os, pathlib, sys

args = sys.argv[1:]
counter_path = pathlib.Path({json.dumps(str(counter_file))})
count = int(counter_path.read_text(encoding="utf-8")) + 1 if counter_path.exists() else 1
counter_path.write_text(str(count), encoding="utf-8")

mode = {json.dumps(mode)}
if mode == "fail":
    sys.stderr.write("Simulated agy CLI execution failure\\n")
    sys.exit(2)

schema = {{}}
for i, a in enumerate(args):
    if a == "--json-schema" and i + 1 < len(args):
        raw_arg = args[i + 1]
        if os.path.isfile(raw_arg):
            schema = json.loads(pathlib.Path(raw_arg).read_text(encoding="utf-8"))
        else:
            schema = json.loads(raw_arg)

title = schema.get("title", "")
if "BootstrapDraftOutput" in title:
    if mode == "retry_once" and count == 1:
        payload = {{"terms": [{{"term_id": "bad_ref", "label": "BadRef", "definition": "Broken ref", "kind": "attribute", "domain_entity": "missing_ent"}}]}}
    else:
        payload = {{"terms": json.loads({json.dumps(json.dumps(terms_payload))})}}
elif "TableRerankResult" in title:
    payload = {{"assignments": []}}
elif "Step4CoordinatorOutput" in title:
    payload = {{
        "proposed_ops": [],
        "clarification_questions": [],
        "staged_candidate_ids": [],
        "summary": "Constructed via fake agy binary.",
    }}
elif "SemanticCriticVerdict" in title:
    payload = {{"score": 95, "findings": [], "accepted_waiver_ids": []}}
elif "HorizonCriticVerdict" in title:
    payload = {{
        "score": 95,
        "classification": "REASONABLY_STABLE",
        "absorbed_natively": [],
        "bucket_a_ops": [],
        "bucket_b_questions": [],
        "bucket_c_watchlist": [],
    }}
else:
    payload = {{"status": "ok"}}

print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": json.dumps(payload)}}}}))
'''
    py_script.write_text(script_body, encoding="utf-8")
    if os.name == "nt":
        wrapper = directory / "fake_agy.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n',
            encoding="utf-8",
        )
        return wrapper
    wrapper = directory / "fake_agy.sh"
    wrapper.write_text(
        f'#!/usr/bin/env sh\n"{sys.executable}" "{py_script}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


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
    if upper.startswith(("DECIMAL", "NUMERIC")):
        return {"kind": "DECIMAL", "precision": 38, "scale": 10}
    if "BOOL" in upper:
        return "BOOLEAN"
    if upper in {"INT", "INT4", "INTEGER", "SMALLINT", "TINYINT"}:
        return "INT32"
    if any(tok in upper for tok in ("BIGINT", "INT8", "INT64", "HUGEINT")):
        return "INT64"
    if upper in {"DOUBLE", "FLOAT", "REAL", "FLOAT8", "FLOAT4"}:
        return {"kind": "DECIMAL", "precision": 38, "scale": 10}
    if upper == "DATE":
        return "DATE32"
    if "TIMESTAMP" in upper or "DATETIME" in upper:
        return "TIMESTAMP_UTC_US"
    if "JSON" in upper:
        return "JSON_DOCUMENT"
    if "BLOB" in upper or "BINARY" in upper:
        return "FIXED_BINARY_32"
    return "UTF8_STRING"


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


def _default_vault_ir_builder(req: Any, *, sharded: bool) -> dict[str, Any]:
    """Synthesize a valid V1-V6 compliant DraftVaultIR or DraftShardIR from `build_ship_vault_prompt`."""
    raw_prompt = getattr(req, "prompt", "")
    first_line = raw_prompt.split("\n", 1)[0].strip()
    payload = json.loads(first_line) if first_line.startswith("{") else {}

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
        raw_cols = list(tbl.get("columns") or [])
        cols: list[dict[str, Any]] = []
        for col in raw_cols:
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
        )
        if not bk_cols:
            bk_cols = [cols[0]]
        bk_names = {c["col_name"] for c in bk_cols}
        non_bk = [c for c in cols if c["col_name"] not in bk_names]
        matched_c = concept_by_table_id.get(table_id) or concept_by_slug.get(_norm_concept_slug(table_name))
        entry = {
            "table_id": table_id,
            "source_id": source_id,
            "table_name": table_name,
            "cols": cols,
            "bk_cols": bk_cols,
            "bk_names": bk_names,
            "non_bk": non_bk,
            "matched_c": matched_c,
        }
        parsed_tables.append(entry)
        table_by_id[table_id] = entry
        table_id_by_name.setdefault(table_name, table_id)

    # Collect FK edges from pk_containment_overlaps, declared fk_ref, and ontology relationships
    fk_edges_by_src: dict[str, list[tuple[list[str], str]]] = {}
    for ov in payload.get("pk_containment_overlaps") or []:
        if not isinstance(ov, dict) or ov.get("confidence_tier") == "LOW_SUPPRESSED":
            continue
        ltid = str(ov.get("left_table_id") or ov.get("l_tbl") or "")
        rtid = str(ov.get("right_table_id") or ov.get("r_tbl") or "")
        lcols = [str(c) for c in (ov.get("left_cols") or ov.get("l_cols") or ([ov["left_col"]] if ov.get("left_col") else []))]
        if ltid and rtid and ltid != rtid and lcols:
            fk_edges_by_src.setdefault(ltid, []).append((lcols, rtid))
    for entry in parsed_tables:
        ltid = entry["table_id"]
        existing_srcs = {tuple(lc) for lc, _ in fk_edges_by_src.get(ltid, [])}
        for col in entry["cols"]:
            fk_ref = col.get("fk_ref")
            if isinstance(fk_ref, str) and "." in fk_ref:
                rtbl_part, _ = fk_ref.rsplit(".", 1)
                rtid = rtbl_part if rtbl_part in table_by_id else table_id_by_name.get(rtbl_part.split(":", 1)[-1], "")
                if rtid and rtid != ltid and (col["col_name"],) not in existing_srcs:
                    fk_edges_by_src.setdefault(ltid, []).append(([col["col_name"]], rtid))
                    existing_srcs.add((col["col_name"],))
    for rel in ont.get("relationships") or []:
        if not isinstance(rel, dict):
            continue
        ltid = str(rel.get("source_table_id") or "")
        rtid = str(rel.get("target_table_id") or "")
        lcols = [str(c) for c in (rel.get("source_col_names") or [])]
        if ltid and rtid and ltid != rtid and lcols:
            existing_srcs = {tuple(lc) for lc, _ in fk_edges_by_src.get(ltid, [])}
            if tuple(lcols) not in existing_srcs:
                fk_edges_by_src.setdefault(ltid, []).append((lcols, rtid))

    # Identify 0-non-PK-attribute pure junction tables whose columns are all FKs to modeled entity tables
    pure_junction_ids: set[str] = set()
    for entry in parsed_tables:
        if entry["non_bk"] or len(entry["bk_cols"]) < 2:
            continue
        edges = [
            (lc, rtid)
            for lc, rtid in fk_edges_by_src.get(entry["table_id"], [])
            if rtid in table_by_id and table_by_id[rtid]["matched_c"] is not None
        ]
        covered_cols = {c for lc, _ in edges for c in lc}
        target_ids = {rtid for _, rtid in edges}
        if len(edges) >= 2 and len(target_ids) >= 2 and entry["bk_names"] <= covered_cols:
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
                        "rationale": "Omitted because table has no matching GraphAOntology concept.",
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
                            "rationale": "Secondary table omitted due to differing business key shape.",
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
        for sat_kind, group_cols, suffix in (
            ("STANDARD", std_cols, "core"),
            ("PII", pii_cols, "pii"),
        ):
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
        edges = [
            (lc, rtid)
            for lc, rtid in fk_edges_by_src.get(table_id, [])
            if rtid in hub_by_table_id
        ]
        # Deduplicate edges by source column tuple
        dedup_edges: list[tuple[list[str], str]] = []
        seen_edge_cols: set[tuple[str, ...]] = set()
        for lc, rtid in edges:
            key = tuple(lc)
            if key not in seen_edge_cols:
                seen_edge_cols.add(key)
                dedup_edges.append((lc, rtid))
        if len(dedup_edges) < 2:
            for col in cols:
                triage.append(
                    {
                        "table_id": table_id,
                        "col_name": col["col_name"],
                        "disposition": "OMITTED_INTENTIONALLY",
                        "target_ref": None,
                        "rationale": "Junction table omitted because fewer than 2 target Hubs exist in shard.",
                    }
                )
            continue

        link_name = f"lnk_{_slug_ident(table_name)}"
        while link_name in link_names_seen:
            link_name = f"{link_name}_{len(link_names_seen)}"
        link_names_seen.add(link_name)

        participants: list[dict[str, Any]] = []
        used_roles: set[str] = set()
        used_fk_cols: set[str] = set()
        for idx, (lc, rtid) in enumerate(dedup_edges):
            tgt_hub = hub_by_table_id[rtid]
            tgt_slug = _slug_ident(table_by_id[rtid]["table_name"])
            role_name = tgt_slug
            if role_name in used_roles:
                role_name = f"{tgt_slug}_{idx}"
            used_roles.add(role_name)
            fk_col = f"hk_{tgt_hub.removeprefix('hub_')}"
            if fk_col in used_fk_cols:
                fk_col = f"{fk_col}_{idx}"
            used_fk_cols.add(fk_col)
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
                    "rationale": "Junction table foreign key column modeled on Link.",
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


def default_arbitrary_selector(
    *,
    extra_terms: list[dict[str, Any]] | None = None,
    retry_invalid_once: bool = False,
    vault_ir_builder: Callable[[Any], dict[str, Any]] | None = None,
) -> Callable[[Any], MockTurnScript | dict[str, Any]]:
    """Build a deterministic AgentTurnRequest selector without touching internal DTO classes."""
    state = {"bootstrap_calls": 0}

    def _select(req: Any) -> MockTurnScript | dict[str, Any]:
        schema_cls = getattr(req, "output_schema", None)
        schema_name = getattr(schema_cls, "__name__", "")
        agent_id = getattr(req, "agent_id", "")

        if schema_name == "BootstrapDraftOutput" or agent_id == "glossary-bootstrapper":
            state["bootstrap_calls"] += 1
            if retry_invalid_once and state["bootstrap_calls"] == 1:
                return MockTurnScript(
                    structured_output={
                        "terms": [
                            {
                                "term_id": "dangling_attr",
                                "label": "Dangling Attr",
                                "definition": "Points to missing entity for retry test.",
                                "kind": "attribute",
                                "domain_entity": "nonexistent_entity",
                            }
                        ]
                    }
                )
            terms = list(extra_terms or [])
            if not terms:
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
                            if (
                                not cname
                                or slug in seen
                                or slug in {"created_at", "updated_at", "record_source"}
                                or slug.startswith(("etl_", "_etl_"))
                            ):
                                continue
                            seen.add(slug)
                            terms.append(
                                {
                                    "term_id": slug,
                                    "label": cname.replace("_", " ").title(),
                                    "definition": f"Business attribute or identifier for {cname}.",
                                    "aliases": [cname, slug],
                                    "kind": "identifier" if sig.get("is_pk") else "attribute",
                                    "expected_type": "string",
                                }
                            )
                if not terms:
                    col_tokens = re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", prompt_text)
                    for tok in col_tokens:
                        low = tok.lower()
                        if low in seen or low in {"table", "column", "varchar", "integer", "bigint", "string", "nullable", "draft", "domain", "glossary", "matching", "exclude", "audit", "timestamps", "bootstrapdraftoutput", "bootstraptermitem", "terms", "shard", "packet", "json"}:
                            continue
                        seen.add(low)
                        if len(terms) >= 8:
                            break
                        terms.append(
                            {
                                "term_id": low,
                                "label": tok.replace("_", " ").title(),
                                "definition": f"Business term for {tok}.",
                                "aliases": [low],
                                "kind": "entity" if low.endswith(("s", "order", "customer", "product", "patient")) else "attribute",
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
                            "rationale": "Matched via deterministic E2E selector.",
                        }
                        if col.get("table_id"):
                            item["table_id"] = col["table_id"]
                        if col.get("table_name"):
                            item["table_name"] = col["table_name"]
                        if col.get("signature_id"):
                            item["signature_id"] = col["signature_id"]
                        assignments.append(item)
                except (json.JSONDecodeError, KeyError, TypeError):
                    assignments = []
            if not assignments:
                for match in re.finditer(r"column_name[\"']?\s*[:=]\s*[\"']([A-Za-z0-9_ ]+)[\"']", prompt_text):
                    col = match.group(1)
                    assignments.append(
                        {
                            "column_name": col,
                            "selected_index": 0,
                            "abstain": False,
                            "confidence": 0.85,
                            "rationale": "Matched via deterministic E2E selector.",
                        }
                    )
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
            if vault_ir_builder is not None:
                return MockTurnScript(structured_output=vault_ir_builder(req))
            return MockTurnScript(
                structured_output=_default_vault_ir_builder(req, sharded=(schema_name == "DraftShardIR"))
            )

        return MockTurnScript(text_output="{}")

    return _select


def make_e2e_service_and_app(
    isolated: IsolatedE2EEnv,
    *,
    provider: str = "agy",
    selector: Callable[[Any], MockTurnScript | Any] | None = None,
    fault: MockFaultSpec | None = None,
) -> tuple[OpenDVService, Any, DeterministicMockHarness]:
    """Instantiate an isolated `OpenDVService` + FastAPI app with `DeterministicMockHarness` DI."""
    harness = DeterministicMockHarness(
        provider=provider,  # type: ignore[arg-type]
        selector=selector or default_arbitrary_selector(),
        fault=fault,
    )
    svc = OpenDVService(
        isolated.ws,
        state_dir=isolated.state_root / "opendv",
        harness=harness,
    )
    app = create_app(service=svc, workspace_root=isolated.ws)
    return svc, app, harness


@pytest.fixture
def e2e_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> IsolatedE2EEnv:
    """Provide an isolated per-test Open-DV workspace and state directory."""
    isolated = build_isolated_env_vars(tmp_path)
    apply_isolated_env(monkeypatch, isolated)
    return isolated


@pytest.fixture
def api_client_factory(
    e2e_env: IsolatedE2EEnv,
) -> Iterator[Callable[..., tuple[TestClient, OpenDVService, DeterministicMockHarness]]]:
    """Factory yielding lifespan-active FastAPI `TestClient` instances backed by `DeterministicMockHarness`."""
    clients: list[TestClient] = []

    def _create(
        *,
        provider: str = "agy",
        selector: Callable[[Any], MockTurnScript | Any] | None = None,
        fault: MockFaultSpec | None = None,
    ) -> tuple[TestClient, OpenDVService, DeterministicMockHarness]:
        svc, app, harness = make_e2e_service_and_app(
            e2e_env,
            provider=provider,
            selector=selector,
            fault=fault,
        )
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client, svc, harness

    try:
        yield _create
    finally:
        for client in reversed(clients):
            client.__exit__(None, None, None)
