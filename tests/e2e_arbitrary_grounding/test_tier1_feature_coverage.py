"""Tier-1 Happy-Path Feature Coverage Matrix (85 tests: 5 cases x 17 features)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from tests.e2e_arbitrary_grounding._builders import (
    build_clinical_synthea_omop,
    build_fibo_ground_request,
    build_iot_opaque_xlsx_corpus,
    build_northwind_sqlite,
    build_saas_and_multitenant_corpus,
    build_tpcds_duckdb_and_parquet,
    build_wide_catalog,
    write_oversized_glossary_yaml,
)
from tests.e2e_arbitrary_grounding._harness import (
    assert_problem_json,
    assert_zero_opendv_disk_writes,
    commit_staged_ontology,
    compute_sha256_jcs,
    compute_sha256_text,
    fill_commit_accountability_exclusions,
    get_active_ontology_rev_id,
    ground_profile_via_mode1_rerank,
    inspect_opendv_zip,
    invoke_cli_json,
    load_yaml_file,
    poll_run_until_settled,
    read_bundle_grounding_receipts,
    read_sse_events,
    run_loopback_api_server,
    verify_duckdb_table_has_rows,
)
from tests.e2e_arbitrary_grounding.conftest import (
    IsolatedE2EEnv,
    build_isolated_env_vars,
    create_fake_agy_binary,
    default_arbitrary_selector,
    make_e2e_service_and_app,
)


def _setup_managed_project(
    client: Any,
    project_id: str,
    *,
    domain_mode: str = "arbitrary",
    namespace: str = "retail",
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/projects",
        json={
            "project_id": project_id,
            "domain_namespace": namespace,
            "domain_mode": domain_mode,
        },
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def _attach_source_http(
    client: Any,
    project_id: str,
    *,
    kind: str,
    uri: str,
    sidecar_paths: list[str] | None = None,
    include_catalog_comments: bool = False,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/v1/projects/{project_id}/sources",
        json={
            "kind": kind,
            "uri_or_filename": uri,
            "sidecar_paths": sidecar_paths or [],
            "include_catalog_comments": include_catalog_comments,
        },
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


# ---------------------------------------------------------------------------
# Feature 1: Layer-1 Glossary & Description DTOs
# ---------------------------------------------------------------------------


def _t1_f01_01(env: IsolatedE2EEnv, _: Any) -> None:
    res = invoke_cli_json(["ontology", "spec", "--part", "glossary"], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    payload_str = json.dumps(res.data)
    for kind in ("party_role", "agreement", "temporal", "quantity_measure", "entity", "code"):
        assert kind in payload_str
    assert "played_by" in payload_str and "role" in payload_str


def _t1_f01_02(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    glossary_text = corpus["saas_glossary"].read_text(encoding="utf-8")
    res = invoke_cli_json(
        ["ontology", "glossary", "--action", "validate", "--draft-in", str(corpus["saas_glossary"])],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    assert res.data["draft_sha256"] == compute_sha256_text(glossary_text)
    assert "coverage_preview" in res.data


def _t1_f01_03(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    out_yaml = env.ws / "approved_glossary.yaml"
    res = invoke_cli_json(
        [
            "ontology",
            "glossary",
            "--action",
            "approve",
            "--draft-in",
            str(corpus["saas_glossary"]),
            "--approved-by",
            "steward",
            "--out",
            str(out_yaml),
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    loaded = load_yaml_file(out_yaml)
    assert loaded["version"] == 1
    assert loaded["terms"]["account_owner"]["played_by"] == "customer_party"
    assert loaded["terms"]["account_owner"]["role"] == "OwnerRole"


def _t1_f01_04(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    bundle_out = env.ws / "profile_bundle.json"
    res = invoke_cli_json(
        [
            "model",
            "profile",
            "--source",
            f"sqlite:{iot['sqlite']}",
            "--sidecar",
            str(iot["xlsx"]),
            "--include-catalog-comments",
            "--out",
            str(bundle_out),
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    bundle = json.loads(bundle_out.read_text(encoding="utf-8"))
    assert bundle["catalog_metadata"], "Expected non-empty catalog_metadata"
    first_meta = next(iter(bundle["catalog_metadata"].values()))
    assert first_meta["sidecar_report"]["matched_columns"] >= 1
    assert first_meta["sidecar_report"]["coverage_pct"] > 0.0
    assert len(first_meta["bundle_sha256"]) == 64


def _t1_f01_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f01-w2", domain_mode="arbitrary", namespace="saas")
    _attach_source_http(client, "p-f01-w2", kind="sqlite", uri=str(corpus["saas_w1"]))
    boot = client.post("/api/v1/projects/p-f01-w2/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert boot.status_code == 200, boot.text
    draft = boot.json()
    pin = client.post(
        "/api/v1/projects/p-f01-w2/ontology/glossary/approve",
        json={"expected_draft_sha256": draft["draft_sha256"], "approved_by": "steward"},
    )
    assert pin.status_code == 200, pin.text
    _attach_source_http(client, "p-f01-w2", kind="sqlite", uri=str(corpus["saas_w2"]))
    patch_resp = client.post(
        "/api/v1/projects/p-f01-w2/ontology/glossary/bootstrap",
        json={"mode": "additive_patch"},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    patch = patch_resp.json()
    assert len(patch["patch_sha256"]) == 64
    assert "operations" in patch


# ---------------------------------------------------------------------------
# Feature 2: Layer-1 Work-Packet & Diagnostic DTOs
# ---------------------------------------------------------------------------


def _t1_f02_01(env: IsolatedE2EEnv, _: Any) -> None:
    res = invoke_cli_json(["ontology", "spec", "--part", "packets"], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    data = res.data
    boot_schema = data["schemas"]["BootstrapDraftOutput"]
    raw_schema = json.dumps(boot_schema, separators=(",", ":"))
    assert len(raw_schema.encode("utf-8")) < 4096
    assert "GlossaryBootstrapPacketBundle" in data["schemas"]
    assert "RerankPacketBundle" in data["schemas"]


def _t1_f02_02(env: IsolatedE2EEnv, _: Any) -> None:
    res = invoke_cli_json(["ontology", "spec", "--part", "containment"], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    schema_txt = json.dumps(res.data)
    for key in (
        "suppressed_pairs",
        "suppression_counts_by_reason",
        "pii_asymmetry_pairs",
        "sampled_mismatch_pairs",
        "target_digests_tables_capped",
    ):
        assert key in schema_txt


def _t1_f02_03(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    prof_path = env.ws / "profile.json"
    pkt_path = env.ws / "boot_pkts.json"
    r1 = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof_path)],
        env=env,
    )
    assert r1.exit_code == 0, r1.stdout
    r2 = invoke_cli_json(
        ["ontology", "glossary", "--action", "emit-packet", "--profile", str(prof_path), "--out", str(pkt_path)],
        env=env,
    )
    assert r2.exit_code == 0 and r2.ok, r2.stdout
    pkt_bundle = json.loads(pkt_path.read_text(encoding="utf-8"))
    assert pkt_bundle["shards"]
    assert len(pkt_bundle["packet_bundle_sha256"]) == 64


def _t1_f02_04(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    prof_path = env.ws / "profile.json"
    pkt_path = env.ws / "rerank_pkts.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(prof_path)],
        env=env,
    ).exit_code == 0
    r = invoke_cli_json(
        [
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--glossary",
            str(corpus["saas_glossary"]),
            "--emit-rerank-packets",
            str(pkt_path),
        ],
        env=env,
    )
    assert r.exit_code == 0 and r.ok, r.stdout
    rerank_bundle = json.loads(pkt_path.read_text(encoding="utf-8"))
    assert "batches" in rerank_bundle and len(rerank_bundle["request_sha256"]) == 64


def _t1_f02_05(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof_path = env.ws / "mt_profile.json"
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{corpus['multitenant_db']}", "--out", str(prof_path)],
        env=env,
    )
    assert r.exit_code == 0 and r.ok, r.stdout
    bundle = json.loads(prof_path.read_text(encoding="utf-8"))
    diag = bundle.get("containment_diagnostics")
    assert isinstance(diag, dict)
    assert "suppression_counts_by_reason" in diag


# ---------------------------------------------------------------------------
# Feature 3: Layer-1 Grounding/SPI/Wire/Ontology DTOs
# ---------------------------------------------------------------------------


def _t1_f03_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    created = _setup_managed_project(client, "p-f03-init", domain_mode="arbitrary", namespace="iot")
    assert created["settings_snapshot"]["domain_mode"] == "arbitrary"
    cli_res = invoke_cli_json(
        ["project", "init", "--project", "p-f03-cli", "--namespace", "iot", "--domain-mode", "glossary"],
        env=env,
    )
    assert cli_res.exit_code == 0 and cli_res.ok, cli_res.stdout
    assert cli_res.data["settings_snapshot"]["domain_mode"] == "glossary"


def _t1_f03_02(env: IsolatedE2EEnv, _: Any) -> None:
    _, req_path = build_wide_catalog(env.ws / "wide55", num_tables=55, cols_per_table=12)
    res = invoke_cli_json(
        [
            "ontology",
            "ground",
            "--input",
            str(req_path),
            "--knowledge-source",
            "fibo",
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    assert len(res.data["tables"]) == 55


def _t1_f03_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f03-auto", domain_mode="glossary", namespace="saas")
    _attach_source_http(client, "p-f03-auto", kind="sqlite", uri=str(corpus["saas_w1"]))
    glossary_yaml = corpus["saas_glossary"].read_text(encoding="utf-8")
    boot = client.post("/api/v1/projects/p-f03-auto/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    pin = client.post(
        "/api/v1/projects/p-f03-auto/ontology/glossary/approve",
        json={
            "draft_yaml": glossary_yaml,
            "expected_draft_sha256": boot["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert pin.status_code == 200, pin.text
    g_resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "project_id": "p-f03-auto",
            "knowledge_source": "auto",
            "policy": {"mode": "deterministic_only", "skip_reason": "auto_pin_resolve"},
        },
    )
    assert g_resp.status_code == 200, g_resp.text
    assert "pinned" in str(g_resp.json().get("knowledge_source_id", "")).lower() or g_resp.json()["tables"]


def _t1_f03_04(env: IsolatedE2EEnv, _: Any) -> None:
    _, _, manifest = build_tpcds_duckdb_and_parquet(env.ws / "tpcds")
    prof_path = env.ws / "prof.json"
    g_path = env.ws / "ground.json"
    ont_path = env.ws / "graph_a.yaml"
    assert invoke_cli_json(
        ["model", "profile", "--sources-file", str(manifest), "--out", str(prof_path)],
        env=env,
    ).exit_code == 0
    assert invoke_cli_json(
        [
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--knowledge-source",
            "fibo",
            "--mode",
            "deterministic_only",
            "--skip-reason",
            "list_cols_check",
            "--out",
            str(g_path),
        ],
        env=env,
    ).exit_code == 0
    proj_res = invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    )
    assert proj_res.exit_code == 0 and proj_res.ok, proj_res.stdout
    ont = load_yaml_file(ont_path)
    rels = ont.get("relationships", [])
    assert rels, "Expected relationships projected from TPC-DS containment"
    for rel in rels:
        assert isinstance(rel.get("source_col_names"), list) and len(rel["source_col_names"]) >= 1
        assert isinstance(rel.get("target_col_names"), list) and len(rel["target_col_names"]) >= 1


def _t1_f03_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f03-audit", domain_mode="arbitrary")
    _attach_source_http(client, "p-f03-audit", kind="sqlite", uri=str(nw.sqlite_path))
    boot = client.post("/api/v1/projects/p-f03-audit/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    rej = client.post(
        "/api/v1/projects/p-f03-audit/ontology/glossary/reject",
        json={"expected_draft_sha256": boot["draft_sha256"], "feedback": "Please add more detail."},
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["approval_status"] == "REJECTED"


# ---------------------------------------------------------------------------
# Feature 4: Unified PII & Untrusted Text Sanitization
# ---------------------------------------------------------------------------


def _t1_f04_01(env: IsolatedE2EEnv, _: Any) -> None:
    clin = build_clinical_synthea_omop(env.ws / "clin")
    prof_path = env.ws / "clin_prof.json"
    res = invoke_cli_json(
        [
            "model",
            "profile",
            "--source",
            f"sqlite:{clin['sqlite']}",
            "--include-catalog-comments",
            "--out",
            str(prof_path),
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    raw_txt = prof_path.read_text(encoding="utf-8")
    assert "123-45-1001" not in raw_txt
    assert "patient1@clinic.example" not in raw_txt


def _t1_f04_02(env: IsolatedE2EEnv, _: Any) -> None:
    db_path = env.ws / "adv.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE adv_records (rec_id TEXT PRIMARY KEY, contact_col TEXT, dba_col TEXT, trunc_col TEXT)")
        conn.execute("INSERT INTO adv_records VALUES ('R1', 'x', 'y', 'z')")
        conn.commit()
    csv_path = env.ws / "obf.csv"
    csv_path.write_text(
        "table_name,column_name,description\n"
        "adv_records,contact_col,Contact jane&#64;example.com or j\u200bane@example.com\n",
        encoding="utf-8",
    )
    prof_path = env.ws / "prof.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{db_path}", "--sidecar", str(csv_path), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    raw_txt = prof_path.read_text(encoding="utf-8")
    assert "jane@example.com" not in raw_txt and "jane&#64;example.com" not in raw_txt


def _t1_f04_03(env: IsolatedE2EEnv, _: Any) -> None:
    db_path = env.ws / "dba.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE t1 (id TEXT PRIMARY KEY, note_col TEXT)")
        conn.execute("INSERT INTO t1 VALUES ('1', 'ok')")
        conn.commit()
    csv_path = env.ws / "dba.csv"
    csv_path.write_text(
        "table_name,column_name,description\n"
        "t1,note_col,Legacy [REDACTED_BY_DBA] account note <MASKED_PII>\n",
        encoding="utf-8",
    )
    prof_path = env.ws / "prof.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{db_path}", "--sidecar", str(csv_path), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    raw_txt = prof_path.read_text(encoding="utf-8")
    assert "[REDACTED_BY_DBA]" not in raw_txt and "<MASKED_PII>" not in raw_txt


def _t1_f04_04(env: IsolatedE2EEnv, _: Any) -> None:
    db_path = env.ws / "trunc.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE t1 (id TEXT PRIMARY KEY, long_col TEXT)")
        conn.execute("INSERT INTO t1 VALUES ('1', 'ok')")
        conn.commit()
    pad = "a" * 500
    csv_path = env.ws / "trunc.csv"
    csv_path.write_text(
        f"table_name,column_name,description\nt1,long_col,{pad} 123-45-6789 end\n",
        encoding="utf-8",
    )
    prof_path = env.ws / "prof.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{db_path}", "--sidecar", str(csv_path), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    raw_txt = prof_path.read_text(encoding="utf-8")
    assert "123-45-6789" not in raw_txt and "[REDACTED_" not in raw_txt


def _t1_f04_05(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof.json"
    pkt_path = env.ws / "rerank_pkts.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--out", str(prof_path)],
        env=env,
    ).exit_code == 0
    res = invoke_cli_json(
        [
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--glossary",
            str(iot["glossary"]),
            "--emit-rerank-packets",
            str(pkt_path),
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    pkts = json.loads(pkt_path.read_text(encoding="utf-8"))
    all_descs = [
        p.get("untrusted_description")
        for b in pkts["batches"]
        for p in b["packets"]
        if p.get("untrusted_description")
    ]
    assert all_descs, "Expected untrusted_description populated on rerank packets"


# ---------------------------------------------------------------------------
# Feature 5: Hardened ZIP/XML Guard & Sidecar Dictionary Reader
# ---------------------------------------------------------------------------


def _t1_f05_01(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof_csv.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["csv"]), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    meta = next(iter(json.loads(prof_path.read_text(encoding="utf-8"))["catalog_metadata"].values()))
    assert meta["sidecar_report"]["matched_columns"] >= 1


def _t1_f05_02(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof_xlsx.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    meta = next(iter(json.loads(prof_path.read_text(encoding="utf-8"))["catalog_metadata"].values()))
    assert meta["sidecar_report"]["matched_tables"] >= 2
    assert meta["sidecar_report"]["matched_columns"] >= 4


def _t1_f05_03(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof_md.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["md"]), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    txt = prof_path.read_text(encoding="utf-8")
    assert "Rotational spindle torque" in txt
    assert "Should be ignored inside code fence" not in txt


def _t1_f05_04(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof_norm.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    entries = next(iter(json.loads(prof_path.read_text(encoding="utf-8"))["catalog_metadata"].values()))["entries"]
    cols = {e["column_name"] for e in entries}
    assert {"matnr", "unitid"}.issubset({c.lower() for c in cols})


def _t1_f05_05(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof_multi.json"
    res = invoke_cli_json(
        [
            "model",
            "profile",
            "--source",
            f"sqlite:{iot['sqlite']}",
            "--sidecar",
            str(iot["xlsx"]),
            "--sidecar",
            str(iot["csv"]),
            "--out",
            str(prof_path),
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    meta = next(iter(json.loads(prof_path.read_text(encoding="utf-8"))["catalog_metadata"].values()))
    assert meta["sidecar_report"]["parse_warnings"], "Expected duplicate CSV warning"


# ---------------------------------------------------------------------------
# Feature 6: Bulk Catalog Comment & Constraint Extraction
# ---------------------------------------------------------------------------


def _t1_f06_01(env: IsolatedE2EEnv, _: Any) -> None:
    db_path, _, _ = build_tpcds_duckdb_and_parquet(env.ws / "tpcds", include_declared_fks=True)
    prof_path = env.ws / "duck_prof.json"
    res = invoke_cli_json(
        ["model", "profile", "--source", f"duckdb:{db_path}", "--include-catalog-comments", "--out", str(prof_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    bundle = json.loads(prof_path.read_text(encoding="utf-8"))
    assert "Net revenue paid excluding tax" in json.dumps(bundle["catalog_metadata"])
    sr_tbl = next(t for t in bundle["profiles"][0]["tables"] if t["table_name"] == "store_returns")
    assert any(c.get("fk_ref") for c in sr_tbl["columns"])


def _t1_f06_02(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    p_no = env.ws / "no_comments.json"
    p_yes = env.ws / "with_comments.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(p_no)],
        env=env,
    ).exit_code == 0
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--include-catalog-comments", "--out", str(p_yes)],
        env=env,
    ).exit_code == 0
    b_no = json.loads(p_no.read_text(encoding="utf-8"))
    b_yes = json.loads(p_yes.read_text(encoding="utf-8"))
    assert b_no["profiles"][0]["schema_fingerprint"] == b_yes["profiles"][0]["schema_fingerprint"]
    assert "Sales order header identifier" in json.dumps(b_yes["catalog_metadata"])


def _t1_f06_03(env: IsolatedE2EEnv, _: Any) -> None:
    clin = build_clinical_synthea_omop(env.ws / "clin")
    prof_path = env.ws / "pq_prof.json"
    res = invoke_cli_json(
        [
            "model",
            "profile",
            "--source",
            f"parquet:{clin['icd_parquet']}",
            "--include-catalog-comments",
            "--out",
            str(prof_path),
        ],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    assert "Official diagnosis name" in json.dumps(json.loads(prof_path.read_text(encoding="utf-8"))["catalog_metadata"])


def _t1_f06_04(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    assert invoke_cli_json(["project", "init", "--project", "p-f06-att", "--namespace", "iot", "--domain-mode", "arbitrary"], env=env).exit_code == 0
    att = invoke_cli_json(
        [
            "source",
            "attach",
            "--project",
            "p-f06-att",
            "--kind",
            "sqlite",
            "--uri",
            str(iot["sqlite"]),
            "--sidecar",
            str(iot["xlsx"]),
            "--include-catalog-comments",
        ],
        env=env,
    )
    assert att.exit_code == 0 and att.ok, att.stdout
    zip_out = env.ws / "f06.opendv.zip"
    assert invoke_cli_json(["project", "export", "--project", "p-f06-att", "--out", str(zip_out)], env=env).exit_code == 0
    _, entries = inspect_opendv_zip(zip_out)
    assert "artifacts/catalog_descriptions.json" in entries


def _t1_f06_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f06-det", domain_mode="arbitrary", namespace="iot")
    src = _attach_source_http(client, "p-f06-det", kind="sqlite", uri=str(iot["sqlite"]), include_catalog_comments=True)
    del_resp = client.delete(f"/api/v1/projects/p-f06-det/sources/{src['source_id']}")
    assert del_resp.status_code == 204, del_resp.text
    zip_resp = client.get("/api/v1/projects/p-f06-det/bundle")
    assert zip_resp.status_code == 200
    zip_path = env.ws / "detached.opendv.zip"
    zip_path.write_bytes(zip_resp.content)
    _, entries = inspect_opendv_zip(zip_path)
    if "artifacts/catalog_descriptions.json" in entries:
        desc_list = json.loads(entries["artifacts/catalog_descriptions.json"].decode("utf-8"))
        assert all(src["source_id"] not in str(item.get("key", "")) for item in desc_list)


# ---------------------------------------------------------------------------
# Feature 7: Inverted-Index Multi-Key Containment & Diagnostics
# ---------------------------------------------------------------------------


def _t1_f07_01(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw", include_fks=False)
    prof_path = env.ws / "nw_prof.json"
    res = invoke_cli_json(["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof_path)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    overlaps = json.loads(prof_path.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    assert any(o.get("edge_kind") == "self_table_hierarchy" and "ReportsTo" in o.get("left_col", "") for o in overlaps)
    assert any(o.get("right_table_id", "").endswith("Categories") for o in overlaps)


def _t1_f07_02(env: IsolatedE2EEnv, _: Any) -> None:
    db_path, _, _ = build_tpcds_duckdb_and_parquet(env.ws / "tpcds")
    prof_path = env.ws / "tpcds_prof.json"
    res = invoke_cli_json(["model", "profile", "--source", f"duckdb:{db_path}", "--out", str(prof_path)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    overlaps = json.loads(prof_path.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    assert any(len(o.get("left_cols", [])) >= 2 for o in overlaps)


def _t1_f07_03(env: IsolatedE2EEnv, _: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof_path = env.ws / "mt_prof.json"
    res = invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof_path)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    overlaps = json.loads(prof_path.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    rep_edge = [o for o in overlaps if o.get("left_col") == "sales_rep_id" and o.get("right_table_id", "").endswith("employees")]
    assert rep_edge and rep_edge[0]["overlap_ratio"] >= 0.90


def _t1_f07_04(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "norm.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE dim_codes (code_int INTEGER PRIMARY KEY, code_str VARCHAR);")
        con.execute("CREATE TABLE fact_items (id INTEGER PRIMARY KEY, ref_float DOUBLE, batch_str VARCHAR);")
        con.executemany("INSERT INTO dim_codes VALUES (?, ?)", [(101 + i, f"010{i}") for i in range(6)])
        con.executemany("INSERT INTO fact_items VALUES (?, ?, ?)", [(i, 101.0 + i, f"010{i}") for i in range(6)])
    finally:
        con.close()
    prof_path = env.ws / "norm_prof.json"
    res = invoke_cli_json(["model", "profile", "--source", f"duckdb:{db}", "--out", str(prof_path)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    overlaps = json.loads(prof_path.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    assert any(o.get("left_col") == "ref_float" and o.get("right_col") == "code_int" for o in overlaps)
    assert not any(o.get("left_col") == "batch_str" and o.get("right_col") == "code_int" for o in overlaps)


def _t1_f07_05(env: IsolatedE2EEnv, _: Any) -> None:
    clin = build_clinical_synthea_omop(env.ws / "clin")
    manifest = env.ws / "clin_sources.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "sources": [
                    {"kind": "sqlite", "uri": str(clin["sqlite"])},
                    {"kind": "parquet", "uri": str(clin["icd_parquet"])},
                ]
            }
        ),
        encoding="utf-8",
    )
    prof_path = env.ws / "clin_prof.json"
    res = invoke_cli_json(["model", "profile", "--sources-file", str(manifest), "--out", str(prof_path)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    diag = json.loads(prof_path.read_text(encoding="utf-8"))["containment_diagnostics"]
    assert diag["target_digests_tables_capped"] >= 1


# ---------------------------------------------------------------------------
# Feature 8: DF Cleaning, Posting-List BM25 & Secondary Recall
# ---------------------------------------------------------------------------


def _t1_f08_01(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof.json"
    out_path = env.ws / "ground.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--include-catalog-comments", "--out", str(prof_path)],
        env=env,
    ).exit_code == 0
    res = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_path), "--glossary", str(iot["glossary"]), "--mode", "deterministic_only", "--skip-reason", "df_strip", "--out", str(out_path)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    assert res.data["tables"]


def _t1_f08_02(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--out", str(prof_path)],
        env=env,
    ).exit_code == 0
    res = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_path), "--glossary", str(iot["glossary"]), "--mode", "deterministic_only", "--skip-reason", "opaque_rescue"],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    cols = [c for t in res.data["tables"] for c in t["columns"] if c["column_name"] in {"matnr", "f_042"}]
    assert any(c.get("choices") for c in cols)


def _t1_f08_03(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof_path = env.ws / "prof.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--out", str(prof_path)],
        env=env,
    ).exit_code == 0
    res = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_path), "--glossary", str(iot["glossary"]), "--mode", "deterministic_only", "--skip-reason", "rescue_veto"],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    rescued = [c for t in res.data["tables"] for c in t["columns"] if c["column_name"] == "f_042" and c.get("choices")]
    assert rescued
    assert rescued[0]["execution_mode_used"] != "symbolic_fast_path"
    assert rescued[0]["choices"][0]["suggested_predicate"] == "skos:closeMatch"
    lex_ev = [e for e in rescued[0]["choices"][0].get("evidence_contributions", []) if e.get("channel") == "lex"]
    assert lex_ev and "desc_lexical_score=" in lex_ev[0].get("detail", "")


def _t1_f08_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f08-prec", domain_mode="glossary", namespace="iot")
    _attach_source_http(
        client,
        "p-f08-prec",
        kind="sqlite",
        uri=str(iot["sqlite"]),
        sidecar_paths=[str(iot["xlsx"])],
        include_catalog_comments=True,
    )
    g_resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "project_id": "p-f08-prec",
            "knowledge_source": "glossary",
            "glossary_path": str(iot["glossary"]),
            "policy": {"mode": "deterministic_only", "skip_reason": "precedence_check"},
        },
    )
    assert g_resp.status_code == 200, g_resp.text
    data = g_resp.json()
    assert data.get("tables") and len(data["tables"]) >= 2
    cols_by_name = {c["column_name"]: c for t in data["tables"] for c in t["columns"]}
    assert "f_042" in cols_by_name and cols_by_name["f_042"].get("choices"), data
    f042 = cols_by_name["f_042"]
    assert f042["execution_mode_used"] != "symbolic_fast_path"
    assert f042["choices"][0]["suggested_predicate"] == "skos:closeMatch"
    assert "spindle" in str(f042["choices"][0].get("entry_id", "")).lower()
    assert "matnr" in cols_by_name and cols_by_name["matnr"].get("choices"), data


def _t1_f08_05(env: IsolatedE2EEnv, _: Any) -> None:
    req_path = build_fibo_ground_request(env.ws / "fibo", noisy_comments=False)
    res = invoke_cli_json(
        ["ontology", "ground", "--input", str(req_path), "--knowledge-source", "fibo"],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    cusip_col = next(c for c in res.data["tables"][0]["columns"] if c["column_name"] == "cusip")
    assert cusip_col["status"] == "MATCHED"
    assert cusip_col["choices"][0]["suggested_predicate"] == "skos:exactMatch"
    assert cusip_col["choices"][0]["confidence"]["point"] >= 0.95


# ---------------------------------------------------------------------------
# Feature 9: Glossary & FIBO KnowledgeSource SPI Extensions
# ---------------------------------------------------------------------------


def _t1_f09_01(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    res = invoke_cli_json(
        ["ontology", "glossary", "--action", "validate", "--draft-in", str(corpus["saas_glossary"])],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout


def _t1_f09_02(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    prof_path = env.ws / "prof.json"
    g_path = env.ws / "ground.json"
    ont_path = env.ws / "ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(prof_path)], env=env).exit_code == 0
    assert ground_profile_via_mode1_rerank(prof_path, env=env, out_path=g_path, glossary=corpus["saas_glossary"]).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    ).exit_code == 0
    ont_txt = ont_path.read_text(encoding="utf-8")
    assert "OwnerRole" in ont_txt or "played_by" in ont_txt or "role" in ont_txt


def _t1_f09_03(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    req_path = env.ws / "req.json"
    req_path.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "table_id": "t1",
                        "table_name": "accounts",
                        "columns": [
                            {"column_name": "account_id", "data_type": "VARCHAR", "is_pk": True},
                            {"column_name": "zzz_unrelated_xyz", "data_type": "VARCHAR"},
                        ],
                    }
                ],
                "policy": {"mode": "deterministic_only", "skip_reason": "cal_test"},
            }
        ),
        encoding="utf-8",
    )
    res = invoke_cli_json(
        ["ontology", "ground", "--input", str(req_path), "--glossary", str(corpus["saas_glossary"]), "--knowledge-source", "glossary"],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    cols = {c["column_name"]: c for c in res.data["tables"][0]["columns"]}
    assert cols["account_id"]["choices"] and cols["account_id"]["choices"][0]["confidence"]["point"] >= 0.65
    assert cols["zzz_unrelated_xyz"]["status"] == "NO_MATCH"


def _t1_f09_04(env: IsolatedE2EEnv, _: Any) -> None:
    big_yaml = write_oversized_glossary_yaml(env.ws / "glossary_2_5mb.yaml", target_bytes=2_500_000)
    req_path = build_fibo_ground_request(env.ws / "fibo")
    res = invoke_cli_json(
        ["ontology", "ground", "--input", str(req_path), "--knowledge-source", "glossary", "--glossary", str(big_yaml)],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout


def _t1_f09_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f09-q", domain_mode="arbitrary")
    _attach_source_http(client, "p-f09-q", kind="sqlite", uri=str(nw.sqlite_path))
    run_resp = client.post("/api/v1/projects/p-f09-q/ontology/construct", json={})
    assert run_resp.status_code == 202, run_resp.text
    settled = poll_run_until_settled(client, "p-f09-q", run_resp.json()["run_id"])
    assert settled["status"] == "HOLD_CHECKPOINTED"
    receipts = read_bundle_grounding_receipts(client, "p-f09-q", env.ws / "f09_05.opendv.zip")
    assert len(receipts) == 0, f"Expected 0 receipts during HOLD_CHECKPOINTED, got {receipts}"


# ---------------------------------------------------------------------------
# Feature 10: Layer-3 Multi-Key Modeling & Agent Routing/Skills
# ---------------------------------------------------------------------------


def _t1_f10_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, harness = api_client_factory(provider="agy")
    _setup_managed_project(client, "p-f10-boot", domain_mode="arbitrary")
    _attach_source_http(client, "p-f10-boot", kind="sqlite", uri=str(nw.sqlite_path))
    boot = client.post("/api/v1/projects/p-f10-boot/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert boot.status_code == 200, boot.text
    boot_reqs = [r for r in harness.requests if getattr(r, "agent_id", "") == "glossary-bootstrapper"]
    assert boot_reqs
    schema_bytes = json.dumps(boot_reqs[0].output_schema.model_json_schema(), separators=(",", ":")).encode("utf-8")
    assert len(schema_bytes) < 4096


def _t1_f10_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f10-bk", domain_mode="arbitrary", namespace="orders")
    _attach_source_http(client, "p-f10-bk", kind="sqlite", uri=str(mt["multitenant_db"]))
    run_resp = client.post("/api/v1/projects/p-f10-bk/ontology/construct", json={})
    assert run_resp.status_code == 202
    settled = poll_run_until_settled(client, "p-f10-bk", run_resp.json()["run_id"])
    assert settled["status"] == "HOLD_CHECKPOINTED"
    draft_sha = settled["pending_questions"][0].get("draft_sha256") or client.post(
        "/api/v1/projects/p-f10-bk/ontology/glossary/bootstrap", json={"mode": "cold_start"}
    ).json()["draft_sha256"]
    app_resp = client.post(
        "/api/v1/projects/p-f10-bk/ontology/glossary/approve",
        json={"expected_draft_sha256": draft_sha, "approved_by": "steward"},
    )
    assert app_resp.status_code in {200, 202}, app_resp.text


def _t1_f10_03(env: IsolatedE2EEnv, _: Any) -> None:
    db_path, _, _ = build_tpcds_duckdb_and_parquet(env.ws / "tpcds")
    prof_path = env.ws / "prof.json"
    g_path = env.ws / "ground.json"
    ont_path = env.ws / "ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"duckdb:{db_path}", "--out", str(prof_path)], env=env).exit_code == 0
    assert ground_profile_via_mode1_rerank(prof_path, env=env, out_path=g_path, knowledge_source="fibo", min_prior_score=0.70).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    ).exit_code == 0
    ont = load_yaml_file(ont_path)
    assert any(len(r.get("source_col_names", [])) >= 2 for r in ont.get("relationships", []))


def _t1_f10_04(env: IsolatedE2EEnv, _: Any) -> None:
    req = {
        "profiles": [
            {
                "source_id": "s1",
                "schema_fingerprint": "fp_s1",
                "table_count": 1,
                "tables": [
                    {
                        "table_id": "s1:t1",
                        "table_name": "t1",
                        "row_count_est": 10,
                        "columns": [
                            {"col_name": "k1", "sql_type": "VARCHAR", "nullable": False, "is_pk": True, "pk_ord": 1, "null_ratio": 0.0, "distinct_count_est": 10},
                            {"col_name": "k2", "sql_type": "VARCHAR", "nullable": False, "is_pk": True, "pk_ord": 2, "null_ratio": 0.0, "distinct_count_est": 10},
                            {"col_name": "v1", "sql_type": "VARCHAR", "nullable": True, "is_pk": False, "null_ratio": 0.0, "distinct_count_est": 5},
                        ],
                    }
                ],
            }
        ]
    }
    draft_ir = {
        "project_id": "p-m1",
        "ontology_version": "1.0.0",
        "wave_number": 1,
        "hubs": [
            {
                "hub_name": "hub_t1",
                "key_tier": "TIER_2_ENTERPRISE_SOR",
                "business_keys": [
                    {"table_id": "s1:t1", "col_name": "k1", "source_id": "s1", "key_tier": "TIER_2_ENTERPRISE_SOR", "bkcc_value": "M1"},
                    {"table_id": "s1:t1", "col_name": "k2", "source_id": "s1", "key_tier": "TIER_2_ENTERPRISE_SOR", "bkcc_value": "M1"},
                ],
                "source_bindings": [{"source_id": "s1", "table_id": "s1:t1", "col_mappings": {"k1": "k1", "k2": "k2"}}],
            }
        ],
        "satellites": [
            {
                "sat_name": "sat_t1_core",
                "sat_kind": "STANDARD",
                "parent_name": "hub_t1",
                "source_bindings": [{"source_id": "s1", "table_id": "s1:t1", "col_mappings": {"v1": "v1"}}],
                "attributes": [{"name": "v1", "logical_type": "UTF8_STRING", "nullable": True, "is_pii": False}],
            }
        ],
        "links": [],
        "column_triage": [
            {"table_id": "s1:t1", "col_name": "k1", "disposition": "MODELED", "target_ref": "hub_t1", "rationale": "Composite BK column."},
            {"table_id": "s1:t1", "col_name": "k2", "disposition": "MODELED", "target_ref": "hub_t1", "rationale": "Composite BK column."},
            {"table_id": "s1:t1", "col_name": "v1", "disposition": "MODELED", "target_ref": "sat_t1_core", "rationale": "Core satellite attribute."},
        ],
        "pending_clarifications": [],
    }
    req_p = env.ws / "req.json"
    ir_p = env.ws / "ir.json"
    req_p.write_text(json.dumps(req), encoding="utf-8")
    ir_p.write_text(json.dumps(draft_ir), encoding="utf-8")
    res = invoke_cli_json(["model", "verify", "--input", str(req_p), "--draft-ir", str(ir_p)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    assert res.data["status"] in {"CERTIFIED", "CERTIFIED_FAST"}


def _t1_f10_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    db_45, _ = build_wide_catalog(
        env.ws / "wide45", num_tables=45, cols_per_table=6, filename="wide45.sqlite"
    )
    client, _, harness = api_client_factory(provider="agy")
    _setup_managed_project(client, "p-f10-shard", domain_mode="arbitrary", namespace="orders")
    _attach_source_http(client, "p-f10-shard", kind="sqlite", uri=str(db_45))

    r1 = client.post("/api/v1/projects/p-f10-shard/ontology/construct", json={})
    assert r1.status_code == 202, r1.text
    held = poll_run_until_settled(client, "p-f10-shard", r1.json()["run_id"])
    assert held["status"] == "HOLD_CHECKPOINTED"

    boot = client.post(
        "/api/v1/projects/p-f10-shard/ontology/glossary/bootstrap", json={"mode": "cold_start"}
    )
    assert boot.status_code == 200, boot.text
    app_r = client.post(
        "/api/v1/projects/p-f10-shard/ontology/glossary/approve",
        json={"expected_draft_sha256": boot.json()["draft_sha256"], "approved_by": "steward"},
    )
    assert app_r.status_code == 202, app_r.text
    done4 = poll_run_until_settled(
        client, "p-f10-shard", app_r.json()["resumed_run_id"], timeout_seconds=120.0
    )
    assert done4["status"] == "COMPLETED", done4

    commit_staged_ontology(client, "p-f10-shard", rationale="Commit 45-table multi-shard ontology.")

    vb = client.post("/api/v1/projects/p-f10-shard/runs", json={"policy": "fast"})
    assert vb.status_code == 202, vb.text
    done6 = poll_run_until_settled(
        client, "p-f10-shard", vb.json()["run_id"], step="step6", timeout_seconds=120.0
    )
    assert done6["status"] == "COMPLETED", done6

    ship_reqs = [r for r in harness.requests if getattr(r, "agent_id", "") == "ship-vault"]
    assert len(ship_reqs) >= 2, f"Expected >= 2 sharded ship-vault requests, got {len(ship_reqs)}"
    shard_ids = {getattr(r, "cluster_id", None) for r in ship_reqs if getattr(r, "cluster_id", None)}
    assert len(shard_ids) >= 2, f"Expected >= 2 distinct cluster_id shards, got {shard_ids}"

    ir_resp = client.get("/api/v1/projects/p-f10-shard/vault/ir")
    assert ir_resp.status_code == 200, ir_resp.text
    ir_data = ir_resp.json()
    assert len(ir_data["bronze_tables"]) == 45
    assert len(ir_data["hubs"]) >= 45


# ---------------------------------------------------------------------------
# Feature 11: Layer-4 SQLite Revisions & `.opendv.zip` History
# ---------------------------------------------------------------------------


def _t1_f11_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f11-set", domain_mode="fibo")
    patch = client.patch("/api/v1/projects/p-f11-set/settings", json={"domain_mode": "arbitrary"})
    assert patch.status_code == 200, patch.text
    assert patch.json()["settings_snapshot"]["domain_mode"] == "arbitrary"

    init_res = invoke_cli_json(
        ["project", "init", "--project", "p-f11-cli", "--namespace", "iot", "--domain-mode", "fibo"],
        env=env,
    )
    assert init_res.exit_code == 0 and init_res.ok, init_res.stdout
    cli_res = invoke_cli_json(
        ["project", "settings", "set", "--project", "p-f11-cli", "--domain-mode", "glossary"],
        env=env,
    )
    assert cli_res.exit_code == 0 and cli_res.ok, cli_res.stdout
    assert cli_res.data["settings_snapshot"]["domain_mode"] == "glossary"


def _t1_f11_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f11-ver", domain_mode="arbitrary", namespace="saas")
    _attach_source_http(client, "p-f11-ver", kind="sqlite", uri=str(corpus["saas_w1"]))
    b1 = client.post("/api/v1/projects/p-f11-ver/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    p1 = client.post(
        "/api/v1/projects/p-f11-ver/ontology/glossary/approve",
        json={"expected_draft_sha256": b1["draft_sha256"], "approved_by": "steward"},
    ).json()["pinned_revision"]
    assert p1["rev_key"] == "v0001"
    _attach_source_http(client, "p-f11-ver", kind="sqlite", uri=str(corpus["saas_w2"]))
    b2 = client.post("/api/v1/projects/p-f11-ver/ontology/glossary/bootstrap", json={"mode": "additive_patch"}).json()
    p2 = client.post(
        "/api/v1/projects/p-f11-ver/ontology/glossary/approve",
        json={"approve_patch": True, "expected_draft_sha256": b2["patch_sha256"], "approved_by": "steward"},
    ).json()["pinned_revision"]
    assert p2["rev_key"] == "v0002" and p2["parent_sha256"] == p1["glossary_sha256"]


def _t1_f11_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f11-zip", domain_mode="arbitrary", namespace="saas")
    _attach_source_http(client, "p-f11-zip", kind="sqlite", uri=str(corpus["saas_w1"]), include_catalog_comments=True)
    b1 = client.post("/api/v1/projects/p-f11-zip/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    client.post(
        "/api/v1/projects/p-f11-zip/ontology/glossary/approve",
        json={"expected_draft_sha256": b1["draft_sha256"], "approved_by": "steward"},
    )
    zip_bytes = client.get("/api/v1/projects/p-f11-zip/bundle").content
    zip_path = env.ws / "exp.opendv.zip"
    zip_path.write_bytes(zip_bytes)
    _, entries = inspect_opendv_zip(zip_path)
    assert "artifacts/project_glossary.json" in entries
    assert "artifacts/catalog_descriptions.json" in entries
    if "artifacts/source_profiles.json" in entries:
        assert "target_key_digests" not in entries["artifacts/source_profiles.json"].decode(
            "utf-8", errors="ignore"
        )


def _t1_f11_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory(provider="agy")
    _setup_managed_project(client, "p-f11-imp", domain_mode="arbitrary", namespace="saas")
    src = _attach_source_http(client, "p-f11-imp", kind="sqlite", uri=str(corpus["saas_w1"]))
    r1 = client.post("/api/v1/projects/p-f11-imp/ontology/construct", json={})
    assert r1.status_code == 202, r1.text
    poll_run_until_settled(client, "p-f11-imp", r1.json()["run_id"])
    b1 = client.post("/api/v1/projects/p-f11-imp/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f11-imp/ontology/glossary/approve",
        json={
            "draft_yaml": corpus["saas_glossary"].read_text(encoding="utf-8"),
            "expected_draft_sha256": b1["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert app_r.status_code == 202, app_r.text
    pin_rev = app_r.json()["pinned_revision"]
    done4 = poll_run_until_settled(client, "p-f11-imp", app_r.json()["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4

    pre_zip = env.ws / "f11_04_pre.opendv.zip"
    pre_receipts = read_bundle_grounding_receipts(client, "p-f11-imp", pre_zip)
    assert any(r["provenance"] == "server_verified" for r in pre_receipts)

    zip_bytes = pre_zip.read_bytes()
    client.delete("/api/v1/projects/p-f11-imp")
    imp = client.post(
        "/api/v1/projects/import",
        files={"file": ("imp.opendv.zip", zip_bytes, "application/zip")},
        data={"conflict": "fail"},
    )
    assert imp.status_code == 200, imp.text
    report = imp.json()
    assert report["project_id"] == "p-f11-imp"
    assert report["resolved_conflict"] == "none"
    assert "READY_OFFLINE" in report["readiness_flags"]
    assert len(report["unverified_receipt_ids"]) >= 1
    assert bool(report["audit_claim_notice"])

    imp_receipts = read_bundle_grounding_receipts(client, "p-f11-imp", env.ws / "f11_04_imp.opendv.zip")
    assert imp_receipts and all(r["provenance"] == "imported_unverified" for r in imp_receipts)

    unverified_set = set(report["unverified_receipt_ids"])
    rec = next(
        (
            r
            for r in imp_receipts
            if r["receipt_id"] in unverified_set
            and r.get("mapping_type") in {"skos:exactMatch", "skos:closeMatch"}
        ),
        next(r for r in imp_receipts if r["receipt_id"] == report["unverified_receipt_ids"][0]),
    )
    unverified_id = rec["receipt_id"]
    base_rev = get_active_ontology_rev_id(client, "p-f11-imp")
    pre_com = client.post(
        "/api/v1/projects/p-f11-imp/ontology/commit",
        json={
            "base_revision_id": base_rev,
            "rationale": "Attempt pre-confirm commit referencing unverified receipt.",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:saas:PreConfirmTest",
                    "concept_name": "PreConfirmTest",
                    "description": "Pre-confirm anti-laundering check.",
                    "table_bindings": [
                        {
                            "source_id": src["source_id"],
                            "table_id": rec["table_id"],
                            "col_name": rec.get("source_column") or "account_id",
                        }
                    ],
                    "external_mappings": [
                        {
                            "standard_uri": rec["standard_uri"],
                            "reference_pack_id": rec["reference_pack_id"],
                            "reference_pack_sha256": rec["reference_pack_sha256"],
                            "mapping_type": rec["mapping_type"],
                            "confidence": str(rec["confidence"]),
                            "grounding_receipt_id": unverified_id,
                        }
                    ],
                }
            ],
        },
    )
    assert_problem_json(pre_com, status=422, error_code="ONT_EVO_CONTRACT_VIOLATION")

    cfm = client.post(
        "/api/v1/projects/p-f11-imp/ontology/glossary/confirm",
        json={"expected_glossary_sha256": pin_rev["glossary_sha256"], "confirmed_by": "steward"},
    )
    assert cfm.status_code == 200, cfm.text
    assert cfm.json()["rev_key"] == "v0002"
    assert cfm.json()["provenance"] == "local_steward_pinned"

    post_receipts = read_bundle_grounding_receipts(client, "p-f11-imp", env.ws / "f11_04_post.opendv.zip")
    assert len(post_receipts) >= 1
    post_base = get_active_ontology_rev_id(client, "p-f11-imp")
    post_payload = fill_commit_accountability_exclusions(
        client,
        "p-f11-imp",
        post_base,
        {
            "base_revision_id": post_base,
            "rationale": "Post-confirm steward-grounded commit.",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:saas:PostConfirmAccount",
                    "concept_name": "PostConfirmAccount",
                    "description": "Confirmed local glossary account concept.",
                    "table_bindings": [
                        {
                            "source_id": src["source_id"],
                            "table_id": rec["table_id"],
                            "col_name": rec.get("source_column") or "account_id",
                        }
                    ],
                }
            ],
        },
    )
    post_com = client.post("/api/v1/projects/p-f11-imp/ontology/commit", json=post_payload)
    assert post_com.status_code == 200, post_com.text


def _t1_f11_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f11-cfm", domain_mode="arbitrary", namespace="saas")
    _attach_source_http(client, "p-f11-cfm", kind="sqlite", uri=str(corpus["saas_w1"]))
    b1 = client.post("/api/v1/projects/p-f11-cfm/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    p1 = client.post(
        "/api/v1/projects/p-f11-cfm/ontology/glossary/approve",
        json={"expected_draft_sha256": b1["draft_sha256"], "approved_by": "steward"},
    ).json()["pinned_revision"]
    zip_bytes = client.get("/api/v1/projects/p-f11-cfm/bundle").content
    client.delete("/api/v1/projects/p-f11-cfm")
    client.post(
        "/api/v1/projects/import",
        files={"file": ("imp.opendv.zip", zip_bytes, "application/zip")},
        data={"conflict": "fail"},
    )
    cfm = client.post(
        "/api/v1/projects/p-f11-cfm/ontology/glossary/confirm",
        json={"expected_glossary_sha256": p1["glossary_sha256"], "confirmed_by": "steward"},
    )
    assert cfm.status_code == 200, cfm.text
    assert cfm.json()["rev_key"] == "v0002"
    assert cfm.json()["provenance"] == "local_steward_pinned"
    assert cfm.json()["glossary_sha256"] == p1["glossary_sha256"]


# ---------------------------------------------------------------------------
# Feature 12: Layer-4 Phase A Bootstrap & Steward Gate
# ---------------------------------------------------------------------------


def _t1_f12_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f12-hold", domain_mode="arbitrary")
    _attach_source_http(client, "p-f12-hold", kind="sqlite", uri=str(nw.sqlite_path))
    run_resp = client.post("/api/v1/projects/p-f12-hold/ontology/construct", json={})
    assert run_resp.status_code == 202
    settled = poll_run_until_settled(client, "p-f12-hold", run_resp.json()["run_id"])
    assert settled["status"] == "HOLD_CHECKPOINTED"
    assert settled["phase"] == "glossary_approval"


def _t1_f12_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    db = env.ws / "audit_prune.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE shipments (shipment_id TEXT PRIMARY KEY, created_at TEXT, updated_at TEXT, record_source TEXT)"
        )
        conn.execute("INSERT INTO shipments VALUES ('S1', '2025-01-01', '2025-01-01', 'ERP')")
        conn.commit()
    client, _, _ = api_client_factory(
        selector=default_arbitrary_selector(
            extra_terms=[
                {"term_id": "shipment", "label": "Shipment", "definition": "Logistics shipment.", "kind": "entity"},
                {"term_id": "created_at", "label": "Created At", "definition": "System audit timestamp.", "kind": "temporal"},
            ]
        )
    )
    _setup_managed_project(client, "p-f12-prune", domain_mode="arbitrary")
    _attach_source_http(client, "p-f12-prune", kind="sqlite", uri=str(db))
    boot = client.post("/api/v1/projects/p-f12-prune/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    doc = yaml.safe_load(boot["draft_glossary_yaml"])
    assert "shipment" in doc["terms"]
    assert "created_at" not in doc["terms"]


def _t1_f12_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, harness = api_client_factory(selector=default_arbitrary_selector(retry_invalid_once=True))
    _setup_managed_project(client, "p-f12-retry", domain_mode="arbitrary")
    _attach_source_http(client, "p-f12-retry", kind="sqlite", uri=str(nw.sqlite_path))
    boot = client.post("/api/v1/projects/p-f12-retry/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert boot.status_code == 200, boot.text
    boot_calls = [r for r in harness.requests if getattr(r, "agent_id", "") == "glossary-bootstrapper"]
    assert len(boot_calls) >= 2


def _t1_f12_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f12-rej", domain_mode="arbitrary")
    _attach_source_http(client, "p-f12-rej", kind="sqlite", uri=str(nw.sqlite_path))
    b1 = client.post("/api/v1/projects/p-f12-rej/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    rej = client.post(
        "/api/v1/projects/p-f12-rej/ontology/glossary/reject",
        json={"expected_draft_sha256": b1["draft_sha256"], "feedback": "Include Order Details composite key terms."},
    )
    assert rej.status_code == 200 and rej.json()["approval_status"] == "REJECTED"
    b2 = client.post("/api/v1/projects/p-f12-rej/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert b2.status_code == 200 and b2.json()["approval_status"] == "PENDING_STEWARD_APPROVAL"


def _t1_f12_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f12-edit", domain_mode="arbitrary", namespace="saas")
    _attach_source_http(client, "p-f12-edit", kind="sqlite", uri=str(corpus["saas_w1"]))
    run_resp = client.post("/api/v1/projects/p-f12-edit/ontology/construct", json={})
    settled = poll_run_until_settled(client, "p-f12-edit", run_resp.json()["run_id"])
    assert settled["status"] == "HOLD_CHECKPOINTED"
    b1 = client.post("/api/v1/projects/p-f12-edit/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    edited_yaml = corpus["saas_glossary"].read_text(encoding="utf-8")
    app_resp = client.post(
        "/api/v1/projects/p-f12-edit/ontology/glossary/approve",
        json={
            "draft_yaml": edited_yaml,
            "expected_draft_sha256": b1["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert app_resp.status_code == 202, app_resp.text
    resumed_id = app_resp.json()["resumed_run_id"]
    assert resumed_id
    done = poll_run_until_settled(client, "p-f12-edit", resumed_id)
    assert done["status"] == "COMPLETED", done
    assert done.get("phase") != "glossary_approval"
    receipts = read_bundle_grounding_receipts(client, "p-f12-edit", env.ws / "f12_05.opendv.zip")
    assert any(
        r.get("provenance") == "server_verified" and r.get("knowledge_source_kind") == "pinned_glossary"
        for r in receipts
    )


# ---------------------------------------------------------------------------
# Feature 13: Layer-4 Multi-Key Projection & Packed Reranking
# ---------------------------------------------------------------------------


def _t1_f13_01(env: IsolatedE2EEnv, _: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof_path = env.ws / "mt_prof.json"
    g_path = env.ws / "mt_ground.json"
    ont_path = env.ws / "mt_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof_path)], env=env).exit_code == 0
    assert ground_profile_via_mode1_rerank(prof_path, env=env, out_path=g_path, knowledge_source="fibo", min_prior_score=0.70).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    ).exit_code == 0
    ont = load_yaml_file(ont_path)
    rels = [r for r in ont.get("relationships", []) if len(r.get("source_col_names", [])) == 2]
    assert len(rels) >= 2


def _t1_f13_02(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    prof_path = env.ws / "nw_prof.json"
    g_path = env.ws / "nw_ground.json"
    ont_path = env.ws / "nw_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof_path)], env=env).exit_code == 0
    assert ground_profile_via_mode1_rerank(prof_path, env=env, out_path=g_path, knowledge_source="fibo", min_prior_score=0.70).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    ).exit_code == 0
    ont_txt = ont_path.read_text(encoding="utf-8")
    assert "Order Details" in ont_txt


def _t1_f13_03(env: IsolatedE2EEnv, _: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof_path = env.ws / "mt_prof.json"
    g_path = env.ws / "mt_ground.json"
    ont_path = env.ws / "mt_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof_path)], env=env).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_path), "--knowledge-source", "fibo", "--mode", "deterministic_only", "--skip-reason", "ap12_test", "--out", str(g_path)],
        env=env,
    ).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    ).exit_code == 0
    ont = load_yaml_file(ont_path)
    assert ont.get("enumerations") or any("status" in str(c).lower() for c in ont.get("concepts", []))


def _t1_f13_04(env: IsolatedE2EEnv, _: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof_path = env.ws / "mt_prof.json"
    g_path = env.ws / "mt_ground.json"
    ont_path = env.ws / "mt_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof_path)], env=env).exit_code == 0
    assert ground_profile_via_mode1_rerank(prof_path, env=env, out_path=g_path, knowledge_source="fibo", min_prior_score=0.70).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_path), "--profile", str(prof_path), "--out", str(ont_path)],
        env=env,
    ).exit_code == 0
    ont_txt = ont_path.read_text(encoding="utf-8")
    assert "hal_" in ont_txt or "supervisor" in ont_txt.lower()


def _t1_f13_05(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    prof_path = env.ws / "prof.json"
    pkt_path = env.ws / "rerank_pkts.json"
    res_path = env.ws / "rerank_res.json"
    out_path = env.ws / "ground_out.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(prof_path)], env=env).exit_code == 0
    assert invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_path), "--glossary", str(corpus["saas_glossary"]), "--emit-rerank-packets", str(pkt_path)],
        env=env,
    ).exit_code == 0
    pkts = json.loads(pkt_path.read_text(encoding="utf-8"))
    batch_results: dict[str, Any] = {}
    for batch in pkts["batches"]:
        assignments = [
            {
                "table_id": p.get("table_id"),
                "signature_id": p.get("signature_id"),
                "column_name": p["column_name"],
                "selected_index": 0 if p.get("candidates") else None,
                "abstain": not bool(p.get("candidates")),
                "confidence": 0.9 if p.get("candidates") else 0.0,
                "rationale": "Mode-1 rerank selection",
            }
            for p in batch["packets"]
        ]
        batch_results[batch["batch_id"]] = {"assignments": assignments}
    res_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "request_sha256": pkts["request_sha256"],
                "knowledge_source_sha256": pkts["knowledge_source_sha256"],
                "batch_results": batch_results,
            }
        ),
        encoding="utf-8",
    )
    g_res = invoke_cli_json(
        [
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--glossary",
            str(corpus["saas_glossary"]),
            "--rerank-results",
            str(res_path),
            "--out",
            str(out_path),
        ],
        env=env,
    )
    assert g_res.exit_code == 0 and g_res.ok, g_res.stdout


# ---------------------------------------------------------------------------
# Feature 14: Layer-4 Step 4-5 Orchestration, `agy` Parity & MCP
# ---------------------------------------------------------------------------


def _t1_f14_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory(provider="agy")
    _setup_managed_project(client, "p-f14-rcpt", domain_mode="arbitrary")
    _attach_source_http(client, "p-f14-rcpt", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f14-rcpt/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f14-rcpt", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f14-rcpt/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f14-rcpt/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    done = poll_run_until_settled(client, "p-f14-rcpt", app_r["resumed_run_id"])
    assert done["status"] == "COMPLETED", done
    receipts = read_bundle_grounding_receipts(client, "p-f14-rcpt", env.ws / "f14_01.opendv.zip")
    assert len(receipts) >= 1
    assert all(
        r.get("knowledge_source_kind") == "pinned_glossary" and r.get("provenance") == "server_verified"
        for r in receipts
    )


def _t1_f14_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    db, _ = build_wide_catalog(env.ws / "wide2", num_tables=2, cols_per_table=18)
    client, _, harness = api_client_factory(provider="agy")
    _setup_managed_project(client, "p-f14-agy", domain_mode="arbitrary")
    _attach_source_http(client, "p-f14-agy", kind="sqlite", uri=str(db))
    r1 = client.post("/api/v1/projects/p-f14-agy/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f14-agy", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f14-agy/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f14-agy/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    poll_run_until_settled(client, "p-f14-agy", app_r["resumed_run_id"])
    step4_reqs = [r for r in harness.requests if getattr(r, "step", "") == "step4"]
    assert step4_reqs
    prompt = step4_reqs[-1].prompt
    assert "entity_id" in prompt and "Projection Digest" in prompt


def _t1_f14_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory(provider="claude-cli")
    _setup_managed_project(client, "p-f14-mcp", domain_mode="arbitrary")
    _attach_source_http(client, "p-f14-mcp", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f14-mcp/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f14-mcp", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f14-mcp/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f14-mcp/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    done = poll_run_until_settled(client, "p-f14-mcp", app_r["resumed_run_id"])
    assert done["status"] == "COMPLETED", done
    assert done.get("phase") != "glossary_approval"
    receipts = read_bundle_grounding_receipts(client, "p-f14-mcp", env.ws / "f14_03.opendv.zip")
    assert any(
        r.get("provenance") == "server_verified" and r.get("knowledge_source_kind") == "pinned_glossary"
        for r in receipts
    )


def _t1_f14_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f14-hum", domain_mode="arbitrary", namespace="saas")
    src = _attach_source_http(client, "p-f14-hum", kind="sqlite", uri=str(corpus["saas_w1"]))
    r1 = client.post("/api/v1/projects/p-f14-hum/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f14-hum", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f14-hum/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f14-hum/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    poll_run_until_settled(client, "p-f14-hum", app_r["resumed_run_id"])
    base_rev = get_active_ontology_rev_id(client, "p-f14-hum")
    tbl = client.get("/api/v1/projects/p-f14-hum/evidence/tables/index").json()[0]
    commit_payload = fill_commit_accountability_exclusions(
        client,
        "p-f14-hum",
        base_rev,
        {
            "base_revision_id": base_rev,
            "rationale": "Human stewardship commit.",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:saas:CustomerAccount",
                    "concept_name": "CustomerAccount",
                    "description": "Subscriber organization.",
                    "table_bindings": [
                        {
                            "source_id": src["source_id"],
                            "table_id": tbl["table_id"],
                            "col_name": "account_id",
                        }
                    ],
                }
            ],
        },
    )
    commit_r = client.post("/api/v1/projects/p-f14-hum/ontology/commit", json=commit_payload)
    assert commit_r.status_code == 200, commit_r.text


def _t1_f14_05(env: IsolatedE2EEnv, _: Any) -> None:
    fake_bin = create_fake_agy_binary(env.root / "fake_bin")
    sub_env = build_isolated_env_vars(env.root, agy_bin=str(fake_bin))
    nw = build_northwind_sqlite(sub_env.ws / "nw")
    assert invoke_cli_json(
        ["project", "init", "--project", "p-f14-sub", "--namespace", "retail", "--domain-mode", "arbitrary"],
        env=sub_env,
        use_subprocess=True,
    ).exit_code == 0
    assert invoke_cli_json(
        ["source", "attach", "--project", "p-f14-sub", "--kind", "sqlite", "--uri", str(nw.sqlite_path)],
        env=sub_env,
        use_subprocess=True,
    ).exit_code == 0
    boot = invoke_cli_json(
        ["ontology", "glossary", "--project", "p-f14-sub", "--action", "bootstrap"],
        env=sub_env,
        use_subprocess=True,
    )
    assert boot.exit_code == 0 and boot.ok, boot.stdout


# ---------------------------------------------------------------------------
# Feature 15: Layer-5 CLI (`61->64`), REST API & Contracts
# ---------------------------------------------------------------------------


def _t1_f15_01(env: IsolatedE2EEnv, _: Any) -> None:
    for sub in ("spec", "glossary", "project"):
        r = invoke_cli_json(["ontology", sub, "--help"], env=env)
        assert r.exit_code == 0, f"Help failed for ontology {sub}"


def _t1_f15_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f15-boot", domain_mode="arbitrary")
    _attach_source_http(client, "p-f15-boot", kind="sqlite", uri=str(nw.sqlite_path))
    resp = client.post("/api/v1/projects/p-f15-boot/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["approval_status"] == "PENDING_STEWARD_APPROVAL"


def _t1_f15_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    # Idle 200
    _setup_managed_project(client, "p-f15-idle", domain_mode="arbitrary")
    _attach_source_http(client, "p-f15-idle", kind="sqlite", uri=str(nw.sqlite_path))
    b_idle = client.post("/api/v1/projects/p-f15-idle/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    a_idle = client.post(
        "/api/v1/projects/p-f15-idle/ontology/glossary/approve",
        json={"expected_draft_sha256": b_idle["draft_sha256"], "approved_by": "steward"},
    )
    assert a_idle.status_code == 200 and a_idle.json()["resumed_run_id"] is None

    # Paused 202 + SSE
    _setup_managed_project(client, "p-f15-sse", domain_mode="arbitrary")
    _attach_source_http(client, "p-f15-sse", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f15-sse/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f15-sse", r1["run_id"])
    b_run = client.post("/api/v1/projects/p-f15-sse/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    a_run = client.post(
        "/api/v1/projects/p-f15-sse/ontology/glossary/approve",
        json={"expected_draft_sha256": b_run["draft_sha256"], "approved_by": "steward"},
    )
    assert a_run.status_code == 202
    rid = a_run.json()["resumed_run_id"]
    assert rid
    frames = read_sse_events(client, f"/api/v1/projects/p-f15-sse/ontology/runs/{rid}/events")
    assert frames


def _t1_f15_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f15-rc", domain_mode="arbitrary")
    _attach_source_http(client, "p-f15-rc", kind="sqlite", uri=str(nw.sqlite_path))
    b = client.post("/api/v1/projects/p-f15-rc/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    rej = client.post(
        "/api/v1/projects/p-f15-rc/ontology/glossary/reject",
        json={"expected_draft_sha256": b["draft_sha256"], "feedback": "Refine product definitions."},
    )
    assert rej.status_code == 200 and rej.json()["approval_status"] == "REJECTED"


def _t1_f15_05(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    _, _, _ = None, None, None
    svc, _, _ = make_e2e_service_and_app(env)
    with run_loopback_api_server(svc) as base_url:
        r_init = invoke_cli_json(
            ["project", "init", "--project", "p-f15-loop", "--namespace", "iot", "--domain-mode", "arbitrary"],
            env=env,
            api_url=base_url,
        )
        assert r_init.exit_code == 0 and r_init.ok, r_init.stdout
        r_att = invoke_cli_json(
            [
                "source",
                "attach",
                "--project",
                "p-f15-loop",
                "--kind",
                "sqlite",
                "--uri",
                str(iot["sqlite"]),
                "--sidecar",
                str(iot["xlsx"]),
                "--include-catalog-comments",
            ],
            env=env,
            api_url=base_url,
        )
        assert r_att.exit_code == 0 and r_att.ok, r_att.stdout


# ---------------------------------------------------------------------------
# Feature 16: Mode-1 Stateless Skill & Bundle Workflow
# ---------------------------------------------------------------------------


def _t1_f16_01(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    m1_dir = env.ws / "mode1"
    m1_dir.mkdir(parents=True, exist_ok=True)
    prof = m1_dir / "profile.json"
    pkts = m1_dir / "boot.json"
    glos = m1_dir / "glossary.yaml"
    g_resp = m1_dir / "ground.json"
    graph_a = m1_dir / "graph_a.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(prof)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "spec", "--part", "all"], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "emit-packet", "--profile", str(prof), "--out", str(pkts)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(corpus["saas_glossary"])], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "approve", "--draft-in", str(corpus["saas_glossary"]), "--approved-by", "steward", "--out", str(glos)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(glos), "--mode", "deterministic_only", "--skip-reason", "m1_e2e", "--out", str(g_resp)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "project", "--grounding", str(g_resp), "--profile", str(prof), "--out", str(graph_a)], env=env).exit_code == 0
    assert_zero_opendv_disk_writes(env.ws)


def _t1_f16_02(env: IsolatedE2EEnv, _: Any) -> None:
    _, _, manifest = build_tpcds_duckdb_and_parquet(env.ws / "tpcds")
    prof = env.ws / "prof.json"
    g_resp = env.ws / "ground.json"
    graph_a = env.ws / "graph_a.yaml"
    assert invoke_cli_json(["model", "profile", "--sources-file", str(manifest), "--out", str(prof)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--knowledge-source", "fibo", "--mode", "deterministic_only", "--skip-reason", "tpcds_m1", "--out", str(g_resp)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "project", "--grounding", str(g_resp), "--profile", str(prof), "--out", str(graph_a)], env=env).exit_code == 0
    assert_zero_opendv_disk_writes(env.ws)
    assert graph_a.is_file()


def _t1_f16_03(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "fibo_m1.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE securities (cusip TEXT PRIMARY KEY, isin TEXT NOT NULL, maturity_date TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO securities VALUES (?, ?, ?)",
            [
                ("037833100", "US0378331005", "2030-01-15"),
                ("594918104", "US5949181045", "2035-06-30"),
                ("023135106", "US0231351067", "2040-12-31"),
            ],
        )
        conn.commit()
    prof = env.ws / "fibo_prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--out", str(prof)], env=env).exit_code == 0
    res = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof), "--knowledge-source", "auto", "--mode", "deterministic_only", "--skip-reason", "m1_fibo"],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    assert_zero_opendv_disk_writes(env.ws)


def _t1_f16_04(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    p1 = env.ws / "p1.json"
    g1 = env.ws / "g1.json"
    o1 = env.ws / "o1.yaml"
    p2 = env.ws / "p2.json"
    g2 = env.ws / "g2.json"
    o2 = env.ws / "o2.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(p1)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(p1), "--glossary", str(corpus["saas_glossary"]), "--mode", "deterministic_only", "--skip-reason", "w1", "--out", str(g1)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "project", "--grounding", str(g1), "--profile", str(p1), "--out", str(o1)], env=env).exit_code == 0
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w2']}", "--out", str(p2)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(p2), "--glossary", str(corpus["saas_glossary"]), "--mode", "deterministic_only", "--skip-reason", "w2", "--out", str(g2)], env=env).exit_code == 0
    r = invoke_cli_json(["ontology", "project", "--grounding", str(g2), "--profile", str(p2), "--existing-ontology", str(o1), "--out", str(o2)], env=env)
    assert r.exit_code == 0 and r.ok, r.stdout
    assert_zero_opendv_disk_writes(env.ws)


def _t1_f16_05(env: IsolatedE2EEnv, _: Any) -> None:
    _t1_f10_04(env, None)
    assert_zero_opendv_disk_writes(env.ws)


# ---------------------------------------------------------------------------
# Feature 17: Calibration, Benchmarks & Step-7 DuckDB Execution
# ---------------------------------------------------------------------------


def _t1_f17_01(env: IsolatedE2EEnv, _: Any) -> None:
    req = build_fibo_ground_request(env.ws / "fibo", noisy_comments=False)
    res = invoke_cli_json(
        ["ontology", "ground", "--input", str(req), "--knowledge-source", "auto"],
        env=env,
    )
    assert res.exit_code == 0 and res.ok, res.stdout
    cols = {c["column_name"]: c for c in res.data["tables"][0]["columns"]}
    assert cols["cusip"]["status"] == "MATCHED" and cols["cusip"]["choices"][0]["suggested_predicate"] == "skos:exactMatch"
    assert cols["isin"]["status"] == "MATCHED" and cols["isin"]["choices"][0]["suggested_predicate"] == "skos:exactMatch"


def _t1_f17_02(env: IsolatedE2EEnv, _: Any) -> None:
    clean_req = build_fibo_ground_request(env.ws / "fibo", noisy_comments=False, filename="clean.json")
    noisy_req = build_fibo_ground_request(env.ws / "fibo", noisy_comments=True, filename="noisy.json")
    r_clean = invoke_cli_json(["ontology", "ground", "--input", str(clean_req), "--knowledge-source", "fibo"], env=env)
    r_noisy = invoke_cli_json(["ontology", "ground", "--input", str(noisy_req), "--knowledge-source", "fibo"], env=env)
    assert r_clean.exit_code == 0 and r_noisy.exit_code == 0
    c_top = [c["choices"][0]["entry_id"] for c in r_clean.data["tables"][0]["columns"] if c["choices"]]
    n_top = [c["choices"][0]["entry_id"] for c in r_noisy.data["tables"][0]["columns"] if c["choices"]]
    assert c_top == n_top


def _t1_f17_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f17-sql", domain_mode="arbitrary")
    _attach_source_http(client, "p-f17-sql", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f17-sql/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f17-sql", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f17-sql/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f17-sql/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    done4 = poll_run_until_settled(client, "p-f17-sql", app_r["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4
    commit_staged_ontology(client, "p-f17-sql", rationale="Commit Northwind ontology for compile")
    vb_resp = client.post("/api/v1/projects/p-f17-sql/runs", json={"policy": "balanced"})
    assert vb_resp.status_code == 202, vb_resp.text
    done6 = poll_run_until_settled(client, "p-f17-sql", vb_resp.json()["run_id"], step="step6")
    assert done6["status"] == "COMPLETED", done6
    comp = client.post("/api/v1/projects/p-f17-sql/storage/compile", json={"target_id": "duckdb_local", "dbt_sql_dialect": "duckdb"})
    assert comp.status_code == 200, comp.text


def _t1_f17_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _setup_managed_project(client, "p-f17-mig", domain_mode="arbitrary")
    _attach_source_http(client, "p-f17-mig", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f17-mig/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f17-mig", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f17-mig/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f17-mig/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    done4 = poll_run_until_settled(client, "p-f17-mig", app_r["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4
    commit_staged_ontology(client, "p-f17-mig", rationale="Commit Northwind ontology for migrate")
    vb_resp = client.post("/api/v1/projects/p-f17-mig/runs", json={"policy": "balanced"})
    assert vb_resp.status_code == 202, vb_resp.text
    done6 = poll_run_until_settled(client, "p-f17-mig", vb_resp.json()["run_id"], step="step6")
    assert done6["status"] == "COMPLETED", done6
    comp = client.post("/api/v1/projects/p-f17-mig/storage/compile", json={"target_id": "duckdb_local", "dbt_sql_dialect": "duckdb"})
    assert comp.status_code == 200, comp.text
    mig = client.post("/api/v1/projects/p-f17-mig/storage/migrate", json={"target_id": "duckdb_local"})
    assert mig.status_code == 200, mig.text
    duck_files = list((env.ws / ".opendv").rglob("*.duckdb"))
    assert duck_files, "Expected materialized DuckDB file under .opendv"
    counts = verify_duckdb_table_has_rows(
        duck_files[0],
        [
            "bronze.bronze_Order Details",
            "bronze.bronze_Orders",
            "bronze.bronze_Employees",
            "raw_vault.hub_order_details",
            "raw_vault.hub_orders",
            "raw_vault.hub_employees",
        ],
    )
    assert all(cnt >= 1 for cnt in counts.values())


def _t1_f17_05(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw", include_fks=False)
    prof_path = env.ws / "nw_prof.json"
    res = invoke_cli_json(["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof_path)], env=env)
    assert res.exit_code == 0 and res.ok, res.stdout
    overlaps = json.loads(prof_path.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    predicted = {
        (
            o["left_table_id"].split(":", 1)[-1],
            tuple(o.get("left_cols") or [o["left_col"]]),
            o["right_table_id"].split(":", 1)[-1],
            tuple(o.get("right_cols") or [o["right_col"]]),
        )
        for o in overlaps
    }
    tp = len(predicted & nw.expected_fk_edges)
    prec = tp / len(predicted) if predicted else 0.0
    rec = tp / len(nw.expected_fk_edges)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    assert f1 >= 0.85, f"FK F1={f1:.3f} < 0.85; predicted={predicted}"


TIER1_CASES: list[tuple[str, Callable[[IsolatedE2EEnv, Any], None]]] = [
    ("T1-F01-01", _t1_f01_01),
    ("T1-F01-02", _t1_f01_02),
    ("T1-F01-03", _t1_f01_03),
    ("T1-F01-04", _t1_f01_04),
    ("T1-F01-05", _t1_f01_05),
    ("T1-F02-01", _t1_f02_01),
    ("T1-F02-02", _t1_f02_02),
    ("T1-F02-03", _t1_f02_03),
    ("T1-F02-04", _t1_f02_04),
    ("T1-F02-05", _t1_f02_05),
    ("T1-F03-01", _t1_f03_01),
    ("T1-F03-02", _t1_f03_02),
    ("T1-F03-03", _t1_f03_03),
    ("T1-F03-04", _t1_f03_04),
    ("T1-F03-05", _t1_f03_05),
    ("T1-F04-01", _t1_f04_01),
    ("T1-F04-02", _t1_f04_02),
    ("T1-F04-03", _t1_f04_03),
    ("T1-F04-04", _t1_f04_04),
    ("T1-F04-05", _t1_f04_05),
    ("T1-F05-01", _t1_f05_01),
    ("T1-F05-02", _t1_f05_02),
    ("T1-F05-03", _t1_f05_03),
    ("T1-F05-04", _t1_f05_04),
    ("T1-F05-05", _t1_f05_05),
    ("T1-F06-01", _t1_f06_01),
    ("T1-F06-02", _t1_f06_02),
    ("T1-F06-03", _t1_f06_03),
    ("T1-F06-04", _t1_f06_04),
    ("T1-F06-05", _t1_f06_05),
    ("T1-F07-01", _t1_f07_01),
    ("T1-F07-02", _t1_f07_02),
    ("T1-F07-03", _t1_f07_03),
    ("T1-F07-04", _t1_f07_04),
    ("T1-F07-05", _t1_f07_05),
    ("T1-F08-01", _t1_f08_01),
    ("T1-F08-02", _t1_f08_02),
    ("T1-F08-03", _t1_f08_03),
    ("T1-F08-04", _t1_f08_04),
    ("T1-F08-05", _t1_f08_05),
    ("T1-F09-01", _t1_f09_01),
    ("T1-F09-02", _t1_f09_02),
    ("T1-F09-03", _t1_f09_03),
    ("T1-F09-04", _t1_f09_04),
    ("T1-F09-05", _t1_f09_05),
    ("T1-F10-01", _t1_f10_01),
    ("T1-F10-02", _t1_f10_02),
    ("T1-F10-03", _t1_f10_03),
    ("T1-F10-04", _t1_f10_04),
    ("T1-F10-05", _t1_f10_05),
    ("T1-F11-01", _t1_f11_01),
    ("T1-F11-02", _t1_f11_02),
    ("T1-F11-03", _t1_f11_03),
    ("T1-F11-04", _t1_f11_04),
    ("T1-F11-05", _t1_f11_05),
    ("T1-F12-01", _t1_f12_01),
    ("T1-F12-02", _t1_f12_02),
    ("T1-F12-03", _t1_f12_03),
    ("T1-F12-04", _t1_f12_04),
    ("T1-F12-05", _t1_f12_05),
    ("T1-F13-01", _t1_f13_01),
    ("T1-F13-02", _t1_f13_02),
    ("T1-F13-03", _t1_f13_03),
    ("T1-F13-04", _t1_f13_04),
    ("T1-F13-05", _t1_f13_05),
    ("T1-F14-01", _t1_f14_01),
    ("T1-F14-02", _t1_f14_02),
    ("T1-F14-03", _t1_f14_03),
    ("T1-F14-04", _t1_f14_04),
    ("T1-F14-05", _t1_f14_05),
    ("T1-F15-01", _t1_f15_01),
    ("T1-F15-02", _t1_f15_02),
    ("T1-F15-03", _t1_f15_03),
    ("T1-F15-04", _t1_f15_04),
    ("T1-F15-05", _t1_f15_05),
    ("T1-F16-01", _t1_f16_01),
    ("T1-F16-02", _t1_f16_02),
    ("T1-F16-03", _t1_f16_03),
    ("T1-F16-04", _t1_f16_04),
    ("T1-F16-05", _t1_f16_05),
    ("T1-F17-01", _t1_f17_01),
    ("T1-F17-02", _t1_f17_02),
    ("T1-F17-03", _t1_f17_03),
    ("T1-F17-04", _t1_f17_04),
    ("T1-F17-05", _t1_f17_05),
]


@pytest.mark.parametrize(
    ("case_id", "runner"),
    TIER1_CASES,
    ids=[case[0] for case in TIER1_CASES],
)
def test_tier1_feature_coverage(
    case_id: str,
    runner: Callable[[IsolatedE2EEnv, Any], None],
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """Execute Tier-1 happy-path test case across Features #1-#17."""
    _ = case_id
    runner(e2e_env, api_client_factory)
