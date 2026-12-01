"""Tier-2 Boundary, Negative & Error Matrix (85 tests: 5 cases x 17 features)."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from tests.e2e_arbitrary_grounding._builders import (
    build_adversarial_fixtures,
    build_clinical_synthea_omop,
    build_fibo_ground_request,
    build_iot_opaque_xlsx_corpus,
    build_northwind_sqlite,
    build_saas_and_multitenant_corpus,
    build_wide_catalog,
    write_oversized_glossary_yaml,
)
from tests.e2e_arbitrary_grounding._harness import (
    assert_problem_json,
    assert_zero_opendv_disk_writes,
    commit_staged_ontology,
    get_active_ontology_rev_id,
    ground_profile_via_mode1_rerank,
    invoke_cli_json,
    poll_run_until_settled,
    read_bundle_grounding_receipts,
)
from tests.e2e_arbitrary_grounding.conftest import (
    IsolatedE2EEnv,
    build_isolated_env_vars,
    create_fake_agy_binary,
)
from tests.helpers.mock_harness import MockFaultSpec


def _init_proj(client: Any, pid: str, *, domain_mode: str = "arbitrary") -> None:
    r = client.post(
        "/api/v1/projects",
        json={"project_id": pid, "domain_namespace": "testdom", "domain_mode": domain_mode},
    )
    assert r.status_code == 200, r.text


def _attach(client: Any, pid: str, *, kind: str, uri: str) -> None:
    r = client.post(
        f"/api/v1/projects/{pid}/sources",
        json={"kind": kind, "uri_or_filename": uri},
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# Feature 1: Layer-1 Glossary & Description DTOs (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f01_01(env: IsolatedE2EEnv, _: Any) -> None:
    bad_yaml = env.ws / "empty_terms.yaml"
    bad_yaml.write_text("version: 1\nterms: {}\n", encoding="utf-8")
    res = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(bad_yaml)], env=env)
    assert res.exit_code == 2
    assert res.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f01_02(env: IsolatedE2EEnv, _: Any) -> None:
    bad_yaml = env.ws / "extra_field.yaml"
    bad_yaml.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {"t1": {"label": "T1", "definition": "Def", "unknown_extra_field": True}},
            }
        ),
        encoding="utf-8",
    )
    res = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(bad_yaml)], env=env)
    assert res.exit_code == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f01_03(env: IsolatedE2EEnv, _: Any) -> None:
    bad_yaml = env.ws / "bad_kind.yaml"
    bad_yaml.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {"t1": {"label": "T1", "definition": "Def", "kind": "invalid_kind_xyz"}},
            }
        ),
        encoding="utf-8",
    )
    res = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(bad_yaml)], env=env)
    assert res.exit_code == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f01_04(env: IsolatedE2EEnv, _: Any) -> None:
    bad_yaml = env.ws / "bad_type.yaml"
    bad_yaml.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {"t1": {"label": "T1", "definition": "Def", "expected_type": "complex128"}},
            }
        ),
        encoding="utf-8",
    )
    res = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(bad_yaml)], env=env)
    assert res.exit_code == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f01_05(env: IsolatedE2EEnv, _: Any) -> None:
    bad_yaml = env.ws / "bad_version.yaml"
    bad_yaml.write_text(
        yaml.safe_dump(
            {
                "version": 99,
                "terms": {"t1": {"label": "T1", "definition": "Def"}},
            }
        ),
        encoding="utf-8",
    )
    res = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(bad_yaml)], env=env)
    assert res.exit_code == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"


# ---------------------------------------------------------------------------
# Feature 2: Layer-1 Work-Packet & Diagnostic DTOs (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f02_01(env: IsolatedE2EEnv, _: Any) -> None:
    res = invoke_cli_json(["ontology", "spec", "--part", "nonexistent_part"], env=env)
    assert res.exit_code == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f02_02(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    prof = env.ws / "prof.json"
    bad_res = env.ws / "bad_rerank_res.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(prof)], env=env).exit_code == 0
    bad_res.write_text(
        json.dumps({"schema_version": 1, "request_sha256": "0" * 64, "knowledge_source_sha256": "0" * 64, "batch_results": {"missing_batch": {"assignments": []}}}),
        encoding="utf-8",
    )
    r = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof), "--glossary", str(corpus["saas_glossary"]), "--rerank-results", str(bad_res)],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code in {"SYNTAX_INVALID_ARGUMENT", "ONT_EVO_CONTRACT_VIOLATION"}


def _t2_f02_03(env: IsolatedE2EEnv, _: Any) -> None:
    bad_prof = env.ws / "bad_prof.json"
    bad_prof.write_text('{"not_a_profile": true}', encoding="utf-8")
    r = invoke_cli_json(
        ["ontology", "glossary", "--action", "emit-packet", "--profile", str(bad_prof), "--out", str(env.ws / "pkt.json")],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f02_04(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    prof = env.ws / "prof.json"
    bad_res = env.ws / "bad_assign.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{corpus['saas_w1']}", "--out", str(prof)], env=env).exit_code == 0
    bad_res.write_text('{"schema_version": 1, "batch_results": "not_a_dict"}', encoding="utf-8")
    r = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof), "--glossary", str(corpus["saas_glossary"]), "--rerank-results", str(bad_res)],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f02_05(env: IsolatedE2EEnv, _: Any) -> None:
    r = invoke_cli_json(
        ["ontology", "glossary", "--action", "emit-packet", "--profile", str(env.ws / "missing.json"), "--out", str(env.ws / "pkt.json")],
        env=env,
    )
    assert r.exit_code in {2, 3}


# ---------------------------------------------------------------------------
# Feature 3: Layer-1 Grounding/SPI/Wire/Ontology DTOs (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f03_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    r = client.post(
        "/api/v1/projects",
        json={"project_id": "p-bad-dm", "domain_namespace": "ns", "domain_mode": "unknown_mode"},
    )
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f03_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    _, req_51 = build_wide_catalog(env.ws / "w51", num_tables=51, cols_per_table=3)
    payload = json.loads(req_51.read_text(encoding="utf-8"))
    r = client.post("/api/v1/ontology/ground", json={"request": payload, "knowledge_source": "fibo"})
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f03_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    _, req_501 = build_wide_catalog(env.ws / "w501", num_tables=10, cols_per_table=51)
    payload = json.loads(req_501.read_text(encoding="utf-8"))
    r = client.post("/api/v1/ontology/ground", json={"request": payload, "knowledge_source": "fibo"})
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f03_04(env: IsolatedE2EEnv, _: Any) -> None:
    req = build_fibo_ground_request(env.ws / "fibo")
    r = invoke_cli_json(
        ["ontology", "ground", "--input", str(req), "--knowledge-source", "glossary", "--mode", "deterministic_only", "--skip-reason", "no_glos"],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f03_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f03-set-extra")
    r = client.patch("/api/v1/projects/p-f03-set-extra/settings", json={"domain_mode": "arbitrary", "bogus_key": 1})
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


# ---------------------------------------------------------------------------
# Feature 4: Unified PII & Untrusted Text Sanitization (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f04_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    req_payload = {
        "tables": [
            {
                "table_id": "t1",
                "table_name": "accounts",
                "columns": [
                    {"column_name": "acct_id", "data_type": "VARCHAR", "steward_note": "See [REDACTED_BY_DBA] note"}
                ],
            }
        ],
        "policy": {"mode": "deterministic_only", "skip_reason": "leak_check"},
    }
    r = client.post("/api/v1/ontology/ground", json={"request": req_payload, "knowledge_source": "fibo"})
    assert r.status_code in {200, 422}
    if r.status_code == 422:
        assert r.json()["error_code"] == "REDACTED_PLACEHOLDER_LEAK"
    else:
        assert "[REDACTED_BY_DBA]" not in r.text


def _t2_f04_02(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    prof = env.ws / "adv_prof.json"
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["pii_csv"]), "--include-catalog-comments", "--out", str(prof)],
        env=env,
    )
    assert r.exit_code == 0 and r.ok, r.stdout
    txt = prof.read_text(encoding="utf-8")
    for leak in ("jane@example.com", "jane&#64;example.com", "123-45-6789", "[REDACTED_BY_DBA]", "<MASKED_PII>"):
        assert leak not in txt


def _t2_f04_03(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "bidi.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t1 (id TEXT PRIMARY KEY, mail TEXT)")
        conn.execute("INSERT INTO t1 VALUES ('1', 'x')")
        conn.commit()
    csv_p = env.ws / "bidi.csv"
    csv_p.write_text("table_name,column_name,description\nt1,mail,a\u202elice@example.com\n", encoding="utf-8")
    prof = env.ws / "prof.json"
    r = invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--sidecar", str(csv_p), "--out", str(prof)], env=env)
    assert r.exit_code == 0 and r.ok, r.stdout
    assert "\u202e" not in prof.read_text(encoding="utf-8")


def _t2_f04_04(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "sql_op.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t1 (id TEXT PRIMARY KEY, threshold REAL)")
        conn.execute("INSERT INTO t1 VALUES ('1', 10.0)")
        conn.commit()
    csv_p = env.ws / "sql_op.csv"
    csv_p.write_text("table_name,column_name,description\nt1,threshold,Value must be < 100 and > 0\n", encoding="utf-8")
    prof = env.ws / "prof.json"
    r = invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--sidecar", str(csv_p), "--out", str(prof)], env=env)
    assert r.exit_code == 0 and r.ok, r.stdout
    assert "< 100" in prof.read_text(encoding="utf-8")


def _t2_f04_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    client, _, harness = api_client_factory()
    _init_proj(client, "p-f04-inj", domain_mode="arbitrary")
    _attach(client, "p-f04-inj", kind="sqlite", uri=str(adv["pii_db"]))
    r1 = client.post("/api/v1/projects/p-f04-inj/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f04-inj", r1["run_id"])
    for req in harness.requests:
        assert "123-45-6789" not in req.prompt
        assert "[REDACTED_BY_DBA]" not in req.prompt


# ---------------------------------------------------------------------------
# Feature 5: Hardened ZIP/XML Guard & Sidecar Reader (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f05_01(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["utf16_xxe"]), "--out", str(env.ws / "out.json")],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "ARCHIVE_SECURITY_VIOLATION"


def _t2_f05_02(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["dim_bomb"]), "--out", str(env.ws / "out.json")],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "ARCHIVE_SIZE_LIMIT_EXCEEDED"


def _t2_f05_03(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["ratio_bomb"]), "--out", str(env.ws / "out.json")],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "ARCHIVE_SECURITY_VIOLATION"


def _t2_f05_04(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["over_10mb"]), "--out", str(env.ws / "out.json")],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "ARCHIVE_SIZE_LIMIT_EXCEEDED"


def _t2_f05_05(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof = env.ws / "formula_prof.json"
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["formula_xlsx"]), "--out", str(prof)],
        env=env,
    )
    assert r.exit_code == 0 and r.ok, r.stdout
    meta = next(iter(json.loads(prof.read_text(encoding="utf-8"))["catalog_metadata"].values()))
    assert meta["sidecar_report"]["parse_warnings"] or meta["sidecar_report"]["coverage_pct"] == 0.0


# ---------------------------------------------------------------------------
# Feature 6: Bulk Catalog Comment & Constraint Extraction (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f06_01(env: IsolatedE2EEnv, _: Any) -> None:
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{env.ws / 'missing_db.sqlite'}", "--include-catalog-comments", "--out", str(env.ws / "p.json")],
        env=env,
    )
    assert r.exit_code in {2, 4}


def _t2_f06_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f06-ssrf")
    r = client.post(
        "/api/v1/projects/p-f06-ssrf/sources",
        json={
            "kind": "databricks_uc",
            "uri_or_filename": "databricks://169.254.169.254/main/sales",
            "secret_refs": ["dbx_token"],
            "options": {"http_path": "/sql/1.0/warehouses/wh1", "catalog": "main", "schema": "sales"},
            "include_catalog_comments": True,
        },
    )
    assert_problem_json(r, status=400, error_code="DATABRICKS_SSRF_BLOCKED")


def _t2_f06_03(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "literal_dash.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE lit_tbl (id TEXT PRIMARY KEY DEFAULT '--not a comment', code TEXT -- Real comment\n)"
        )
        conn.execute("INSERT INTO lit_tbl VALUES ('1', 'A')")
        conn.commit()
    prof = env.ws / "prof.json"
    r = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{db}", "--include-catalog-comments", "--out", str(prof)],
        env=env,
    )
    assert r.exit_code == 0 and r.ok, r.stdout
    meta_txt = json.dumps(json.loads(prof.read_text(encoding="utf-8"))["catalog_metadata"])
    assert "Real comment" in meta_txt and "not a comment" not in meta_txt


def _t2_f06_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f06-xxe")
    r = client.post(
        "/api/v1/projects/p-f06-xxe/sources",
        json={"kind": "sqlite", "uri_or_filename": str(adv["pii_db"]), "sidecar_paths": [str(adv["utf16_xxe"])]},
    )
    assert_problem_json(r, status=422, error_code="ARCHIVE_SECURITY_VIOLATION")


def _t2_f06_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f06-trav")
    r = client.post(
        "/api/v1/projects/p-f06-trav/sources",
        json={"kind": "sqlite", "uri_or_filename": str(adv["pii_db"]), "sidecar_paths": ["../../outside.csv"]},
    )
    assert r.status_code in {400, 403, 422}


# ---------------------------------------------------------------------------
# Feature 7: Inverted-Index Multi-Key Containment & Diagnostics (5 boundary/negative cases)
# ---------------------------------------------------------------------------


def _t2_f07_01(env: IsolatedE2EEnv, _: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof = env.ws / "mt_prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof)], env=env).exit_code == 0
    bundle = json.loads(prof.read_text(encoding="utf-8"))
    overlaps = bundle["pk_containment_overlaps"]
    # INT_SEQ seq_num -> products.id must be suppressed, not in pk_containment_overlaps
    assert not any(o.get("left_col") == "seq_num" and o.get("right_col") == "id" for o in overlaps)
    assert bundle["containment_diagnostics"]["suppression_counts_by_reason"]


def _t2_f07_02(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "sentinel.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE dim_s (code VARCHAR PRIMARY KEY);")
        con.execute("CREATE TABLE fact_s (id INTEGER PRIMARY KEY, code_ref VARCHAR);")
        con.executemany("INSERT INTO dim_s VALUES (?)", [("UNKNOWN",), ("-1",), ("N/A",), ("A1",), ("A2",)])
        con.executemany("INSERT INTO fact_s VALUES (?, ?)", [(i, "UNKNOWN" if i <= 8 else "Z99") for i in range(1, 11)])
    finally:
        con.close()
    prof = env.ws / "s_prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"duckdb:{db}", "--out", str(prof)], env=env).exit_code == 0
    overlaps = json.loads(prof.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    assert not any(o.get("left_col") == "code_ref" for o in overlaps)


def _t2_f07_03(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "id_alias.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE emps (emp_id INTEGER PRIMARY KEY, alias_emp_id INTEGER NOT NULL)")
        conn.executemany("INSERT INTO emps VALUES (?, ?)", [(i, i) for i in range(1, 15)])
        conn.commit()
    prof = env.ws / "id_prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--out", str(prof)], env=env).exit_code == 0
    bundle = json.loads(prof.read_text(encoding="utf-8"))
    assert not any(o.get("edge_kind") == "self_table_hierarchy" for o in bundle["pk_containment_overlaps"])


def _t2_f07_04(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "below_min.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE dim_big (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE fact_tiny (id INTEGER PRIMARY KEY, ref_id INTEGER)")
        conn.executemany("INSERT INTO dim_big VALUES (?)", [(i,) for i in range(1, 50)])
        conn.executemany("INSERT INTO fact_tiny VALUES (?, ?)", [(1, 1), (2, 2), (3, 3)])
        conn.commit()
    prof = env.ws / "min_prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--out", str(prof)], env=env).exit_code == 0
    overlaps = json.loads(prof.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    assert not any(o.get("left_col") == "ref_id" for o in overlaps)


def _t2_f07_05(env: IsolatedE2EEnv, _: Any) -> None:
    clin = build_clinical_synthea_omop(env.ws / "clin")
    prof = env.ws / "cap_prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"parquet:{clin['icd_parquet']}", "--out", str(prof)], env=env).exit_code == 0
    diag = json.loads(prof.read_text(encoding="utf-8"))["containment_diagnostics"]
    assert diag["target_digests_tables_capped"] >= 1


# ---------------------------------------------------------------------------
# Feature 8: DF Cleaning, Posting-List BM25 & Secondary Recall (5 boundary/negative cases)
# ---------------------------------------------------------------------------


def _t2_f08_01(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof = env.ws / "prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--out", str(prof)], env=env).exit_code == 0
    bundle = json.loads(prof.read_text(encoding="utf-8"))
    req = {
        "tables": [
            {
                "table_id": t["table_id"],
                "table_name": t["table_name"],
                "columns": [
                    {"column_name": c["col_name"], "data_type": c["sql_type"], "catalog_description": "Internal legacy ERP staging field."}
                    for c in t["columns"]
                ],
            }
            for t in bundle["profiles"][0]["tables"]
        ],
        "policy": {"mode": "deterministic_only", "skip_reason": "disable_desc_recall", "enable_description_recall": False},
    }
    req_p = env.ws / "req_off.json"
    req_p.write_text(json.dumps(req), encoding="utf-8")
    r = invoke_cli_json(["ontology", "ground", "--input", str(req_p), "--glossary", str(iot["glossary"]), "--knowledge-source", "glossary"], env=env)
    assert r.exit_code == 0 and r.ok, r.stdout
    f042 = next(c for t in r.data["tables"] for c in t["columns"] if c["column_name"] == "f_042")
    assert f042["status"] == "NO_MATCH"


def _t2_f08_02(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    prof = env.ws / "prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--out", str(prof)], env=env).exit_code == 0
    r = invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(iot["glossary"]), "--mode", "deterministic_only", "--skip-reason", "cap_check"], env=env)
    assert r.exit_code == 0 and r.ok, r.stdout
    rescued = [
        c
        for t in r.data["tables"]
        for c in t["columns"]
        if c["column_name"] == "f_042" and c.get("choices")
    ]
    assert rescued, f"Expected secondary BM25 rescue for f_042, got: {r.data}"
    assert rescued[0]["execution_mode_used"] != "symbolic_fast_path"
    assert rescued[0]["choices"][0]["suggested_predicate"] == "skos:closeMatch"
    lex_ev = [e for e in rescued[0]["choices"][0].get("evidence_contributions", []) if e.get("channel") == "lex"]
    assert lex_ev and "desc_lexical_score=" in lex_ev[0].get("detail", "")
    # Verify secondary BM25 lexical contribution stays <= 0.6400 (mapped to [0.52, 0.62])
    raw_score_str = lex_ev[0]["detail"].split("desc_lexical_score=", 1)[1].split("(", 1)[0]
    assert float(raw_score_str) <= 0.6400
    assert rescued[0]["choices"][0]["confidence"]["point"] >= 0.65

    # Verify fast_path_eligible is vetoed in agentic packet emission (f_042 must enter rerank packets)
    pkts_p = env.ws / "pkts.json"
    r_pkt = invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(iot["glossary"]), "--emit-rerank-packets", str(pkts_p)], env=env)
    assert r_pkt.exit_code == 0 and r_pkt.ok
    pkt_cols = {p["column_name"] for b in json.loads(pkts_p.read_text(encoding="utf-8"))["batches"] for p in b["packets"]}
    assert "f_042" in pkt_cols


def _t2_f08_03(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    req_p = env.ws / "non_opaque.json"
    req_p.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "table_id": "t1",
                        "table_name": "materials",
                        "columns": [
                            {"column_name": "material_sku", "data_type": "VARCHAR", "catalog_description": "Unrelated noise description"}
                        ],
                    }
                ],
                "policy": {"mode": "deterministic_only", "skip_reason": "non_opaque"},
            }
        ),
        encoding="utf-8",
    )
    r = invoke_cli_json(["ontology", "ground", "--input", str(req_p), "--glossary", str(iot["glossary"]), "--knowledge-source", "glossary"], env=env)
    assert r.exit_code == 0 and r.ok, r.stdout
    col = r.data["tables"][0]["columns"][0]
    assert col["choices"]


def _t2_f08_04(env: IsolatedE2EEnv, _: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    req_p = env.ws / "noise_only.json"
    req_p.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "table_id": "t1",
                        "table_name": "eqp",
                        "columns": [
                            {"column_name": "f_999", "data_type": "VARCHAR", "catalog_description": "zzz qqq xxx"}
                        ],
                    }
                ],
                "policy": {"mode": "deterministic_only", "skip_reason": "noise_abstain"},
            }
        ),
        encoding="utf-8",
    )
    r = invoke_cli_json(["ontology", "ground", "--input", str(req_p), "--glossary", str(iot["glossary"]), "--knowledge-source", "glossary"], env=env)
    assert r.exit_code == 0 and r.ok
    assert r.data["tables"][0]["columns"][0]["status"] == "NO_MATCH"


def _t2_f08_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    iot = build_iot_opaque_xlsx_corpus(env.ws / "iot")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f08-slice", domain_mode="glossary")
    _attach(client, "p-f08-slice", kind="sqlite", uri=str(iot["sqlite"]))
    r = client.post(
        "/api/v1/ontology/ground",
        json={
            "project_id": "p-f08-slice",
            "knowledge_source": "glossary",
            "glossary_path": str(iot["glossary"]),
            "policy": {"mode": "deterministic_only", "skip_reason": "slice_check"},
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data.get("tables", [])) == 2
    assert data.get("knowledge_source_id")
    f042 = next(c for t in data["tables"] for c in t["columns"] if c["column_name"] == "f_042")
    assert f042["status"] == "NO_MATCH" or f042["execution_mode_used"] != "symbolic_fast_path"


# ---------------------------------------------------------------------------
# Feature 9: Glossary & FIBO KnowledgeSource SPI Extensions (5 boundary/negative cases)
# ---------------------------------------------------------------------------


def _t2_f09_01(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["anchor_yaml"])], env=env)
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f09_02(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["redos_yaml"])], env=env)
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f09_03(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["dangling_yaml"])], env=env)
    assert r.exit_code == 2 and r.error_code == "ONT_EVO_CONTRACT_VIOLATION"


def _t2_f09_04(env: IsolatedE2EEnv, _: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    r = invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["cycle_yaml"])], env=env)
    assert r.exit_code == 2 and r.error_code == "ONT_EVO_CONTRACT_VIOLATION"


def _t2_f09_05(env: IsolatedE2EEnv, _: Any) -> None:
    over_8mb = write_oversized_glossary_yaml(env.ws / "over_8mb.yaml", target_bytes=8 * 1024 * 1024 + 256)
    req = build_fibo_ground_request(env.ws / "fibo")
    r = invoke_cli_json(
        ["ontology", "ground", "--input", str(req), "--knowledge-source", "glossary", "--glossary", str(over_8mb)],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


# ---------------------------------------------------------------------------
# Feature 10: Layer-3 Multi-Key Modeling & Agent Routing (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f10_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory(fault=MockFaultSpec(raise_error_code="AGENT_EXECUTION_FAILED"))  # type: ignore[arg-type]
    _init_proj(client, "p-f10-fail")
    _attach(client, "p-f10-fail", kind="sqlite", uri=str(nw.sqlite_path))
    r = client.post("/api/v1/projects/p-f10-fail/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert_problem_json(r, status=502, error_code="AGENT_EXECUTION_FAILED")


def _t2_f10_02(env: IsolatedE2EEnv, _: Any) -> None:
    fake_bin = create_fake_agy_binary(env.root / "fake_fail", mode="fail")
    sub_env = build_isolated_env_vars(env.root, agy_bin=str(fake_bin))
    nw = build_northwind_sqlite(sub_env.ws / "nw")
    assert invoke_cli_json(["project", "init", "--project", "p-f10-sf", "--namespace", "ns", "--domain-mode", "arbitrary"], env=sub_env, use_subprocess=True).exit_code == 0
    assert invoke_cli_json(["source", "attach", "--project", "p-f10-sf", "--kind", "sqlite", "--uri", str(nw.sqlite_path)], env=sub_env, use_subprocess=True).exit_code == 0
    r = invoke_cli_json(["ontology", "glossary", "--project", "p-f10-sf", "--action", "bootstrap"], env=sub_env, use_subprocess=True)
    assert r.exit_code == 1 and r.error_code == "AGENT_EXECUTION_FAILED"


def _t2_f10_03(env: IsolatedE2EEnv, _: Any) -> None:
    req = {
        "project_id": "p-bad-ir",
        "ontology_version": "1.0.0",
        "wave_number": 1,
        "tables": [{"table_id": "s1:t1", "table_name": "t1", "columns": [{"col_name": "k1", "sql_type": "VARCHAR", "is_pk": True}, {"col_name": "k2", "sql_type": "VARCHAR", "is_pk": True}]}],
    }
    bad_ir = {
        "project_id": "p-bad-ir",
        "ontology_version": "1.0.0",
        "wave_number": 1,
        "hubs": [],
        "satellites": [],
        "links": [],
        "column_triage": [],
        "pending_clarifications": [],
    }
    req_p = env.ws / "req.json"
    ir_p = env.ws / "bad_ir.json"
    req_p.write_text(json.dumps(req), encoding="utf-8")
    ir_p.write_text(json.dumps(bad_ir), encoding="utf-8")
    r = invoke_cli_json(["model", "verify", "--input", str(req_p), "--draft-ir", str(ir_p)], env=env)
    assert r.exit_code in {2, 5}


def _t2_f10_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory(
        selector=lambda _req: {"terms": [{"term_id": "bad", "label": "Bad", "definition": "Bad", "kind": "attribute", "domain_entity": "missing"}]}
    )
    _init_proj(client, "p-f10-retry-ex")
    _attach(client, "p-f10-retry-ex", kind="sqlite", uri=str(nw.sqlite_path))
    r = client.post("/api/v1/projects/p-f10-retry-ex/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    assert r.status_code in {422, 502}


def _t2_f10_05(env: IsolatedE2EEnv, _: Any) -> None:
    res = invoke_cli_json(["ontology", "spec", "--part", "packets"], env=env)
    assert res.exit_code == 0 and res.ok
    schema_txt = json.dumps(res.data["schemas"]["BootstrapDraftOutput"])
    assert '"additionalProperties":true' not in schema_txt.replace(" ", "").lower()


# ---------------------------------------------------------------------------
# Feature 11: Layer-4 SQLite Revisions & `.opendv.zip` History (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f11_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f11-occ")
    _attach(client, "p-f11-occ", kind="sqlite", uri=str(nw.sqlite_path))
    client.post("/api/v1/projects/p-f11-occ/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    r = client.post(
        "/api/v1/projects/p-f11-occ/ontology/glossary/approve",
        json={"expected_draft_sha256": "f" * 64, "approved_by": "steward"},
    )
    assert_problem_json(r, status=409, error_code="REVISION_CONFLICT")


def _t2_f11_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f11-rej-occ")
    _attach(client, "p-f11-rej-occ", kind="sqlite", uri=str(nw.sqlite_path))
    client.post("/api/v1/projects/p-f11-rej-occ/ontology/glossary/bootstrap", json={"mode": "cold_start"})
    r = client.post(
        "/api/v1/projects/p-f11-rej-occ/ontology/glossary/reject",
        json={"expected_draft_sha256": "e" * 64, "feedback": "Stale digest rejection test."},
    )
    assert_problem_json(r, status=409, error_code="REVISION_CONFLICT")


def _t2_f11_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    client, _, _ = api_client_factory()
    r = client.post(
        "/api/v1/projects/import",
        files={"file": ("tampered.opendv.zip", adv["tampered_zip"].read_bytes(), "application/zip")},
        data={"conflict": "fail"},
    )
    assert_problem_json(r, status=422, error_code="BUNDLE_HASH_MISMATCH")


def _t2_f11_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    adv = build_adversarial_fixtures(env.ws / "adv")
    client, _, _ = api_client_factory()
    r = client.post(
        "/api/v1/projects/import",
        files={"file": ("symlink.opendv.zip", adv["symlink_zip"].read_bytes(), "application/zip")},
        data={"conflict": "fail"},
    )
    assert_problem_json(r, status=422, error_code="ARCHIVE_SECURITY_VIOLATION")


def _t2_f11_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory(provider="agy")
    _init_proj(client, "p-f11-launder", domain_mode="arbitrary")
    src = client.post(
        "/api/v1/projects/p-f11-launder/sources",
        json={"kind": "sqlite", "uri_or_filename": str(corpus["saas_w1"])},
    ).json()
    r1 = client.post("/api/v1/projects/p-f11-launder/ontology/construct", json={})
    assert r1.status_code == 202, r1.text
    poll_run_until_settled(client, "p-f11-launder", r1.json()["run_id"])
    b1 = client.post("/api/v1/projects/p-f11-launder/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f11-launder/ontology/glossary/approve",
        json={
            "draft_yaml": corpus["saas_glossary"].read_text(encoding="utf-8"),
            "expected_draft_sha256": b1["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert app_r.status_code == 202, app_r.text
    done4 = poll_run_until_settled(client, "p-f11-launder", app_r.json()["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4

    pre_zip = env.ws / "f11_05_pre.opendv.zip"
    pre_receipts = read_bundle_grounding_receipts(client, "p-f11-launder", pre_zip)
    assert len(pre_receipts) >= 1
    zip_bytes = pre_zip.read_bytes()
    client.delete("/api/v1/projects/p-f11-launder")
    imp = client.post(
        "/api/v1/projects/import",
        files={"file": ("imp.opendv.zip", zip_bytes, "application/zip")},
        data={"conflict": "fail"},
    )
    assert imp.status_code == 200, imp.text
    unverified_ids = imp.json()["unverified_receipt_ids"]
    assert len(unverified_ids) >= 1
    imp_receipts = read_bundle_grounding_receipts(client, "p-f11-launder", env.ws / "f11_05_imp.opendv.zip")
    unverified_set = set(unverified_ids)
    rec = next(
        (
            r
            for r in imp_receipts
            if r["receipt_id"] in unverified_set
            and r.get("mapping_type") in {"skos:exactMatch", "skos:closeMatch"}
        ),
        next(r for r in imp_receipts if r["receipt_id"] == unverified_ids[0]),
    )

    # Pre-confirm commit attempt referencing imported_unverified receipt must fail closed with 422
    c_resp = client.post(
        "/api/v1/projects/p-f11-launder/ontology/commit",
        json={
            "base_revision_id": get_active_ontology_rev_id(client, "p-f11-launder"),
            "rationale": "Attempt pre-confirm commit",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:testdom:UnverifiedAttempt",
                    "concept_name": "UnverifiedAttempt",
                    "description": "Must fail pre-confirm anti-laundering check.",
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
                            "grounding_receipt_id": rec["receipt_id"],
                        }
                    ],
                }
            ],
        },
    )
    assert_problem_json(c_resp, status=422, error_code="ONT_EVO_CONTRACT_VIOLATION")


# ---------------------------------------------------------------------------
# Feature 12: Layer-4 Phase A Bootstrap & Steward Gate (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f12_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f12-hold-blk")
    src = client.post(
        "/api/v1/projects/p-f12-hold-blk/sources",
        json={"kind": "sqlite", "uri_or_filename": str(nw.sqlite_path)},
    ).json()
    r1 = client.post("/api/v1/projects/p-f12-hold-blk/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f12-hold-blk", r1["run_id"])
    tbl = client.get("/api/v1/projects/p-f12-hold-blk/evidence/tables/index").json()[0]
    c_resp = client.post(
        "/api/v1/projects/p-f12-hold-blk/ontology/commit",
        json={
            "base_revision_id": get_active_ontology_rev_id(client, "p-f12-hold-blk"),
            "rationale": "Bypass hold attempt",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:testdom:BypassHold",
                    "concept_name": "BypassHold",
                    "description": "Should fail while glossary_approval hold is active.",
                    "table_bindings": [
                        {
                            "source_id": src["source_id"],
                            "table_id": tbl["table_id"],
                            "col_name": "*",
                        }
                    ],
                }
            ],
        },
    )
    assert_problem_json(c_resp, status=202, error_code="HOLD_CHECKPOINTED")


def _t2_f12_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f12-ans-blk")
    _attach(client, "p-f12-ans-blk", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f12-ans-blk/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f12-ans-blk", r1["run_id"])
    ans = client.post(
        f"/api/v1/projects/p-f12-ans-blk/ontology/runs/{r1['run_id']}/answers",
        json={"answers": {"q1": "approve"}},
    )
    assert_problem_json(ans, status=422, error_code="ONT_EVO_CONTRACT_VIOLATION")


def _t2_f12_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    adv = build_adversarial_fixtures(env.ws / "adv")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f12-bad-edit")
    _attach(client, "p-f12-bad-edit", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f12-bad-edit/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f12-bad-edit", r1["run_id"])
    b = client.post("/api/v1/projects/p-f12-bad-edit/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f12-bad-edit/ontology/glossary/approve",
        json={
            "draft_yaml": adv["anchor_yaml"].read_text(encoding="utf-8"),
            "expected_draft_sha256": b["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert_problem_json(app_r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")
    run_state = client.get(f"/api/v1/projects/p-f12-bad-edit/ontology/runs/{r1['run_id']}").json()
    assert run_state["status"] == "HOLD_CHECKPOINTED"


def _t2_f12_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f12-short-fb")
    _attach(client, "p-f12-short-fb", kind="sqlite", uri=str(nw.sqlite_path))
    b = client.post("/api/v1/projects/p-f12-short-fb/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    rej = client.post(
        "/api/v1/projects/p-f12-short-fb/ontology/glossary/reject",
        json={"expected_draft_sha256": b["draft_sha256"], "feedback": "bad"},
    )
    assert_problem_json(rej, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f12_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    db_45, _ = build_wide_catalog(
        env.ws / "w45_bgt", num_tables=45, cols_per_table=6, filename="w45_bgt.sqlite"
    )
    client, _, _ = api_client_factory(fault=MockFaultSpec(budget_exhaustion=True))
    _init_proj(client, "p-f12-bgt")
    _attach(client, "p-f12-bgt", kind="sqlite", uri=str(db_45))
    r1 = client.post("/api/v1/projects/p-f12-bgt/ontology/construct", json={})
    assert r1.status_code == 202, r1.text
    settled = poll_run_until_settled(client, "p-f12-bgt", r1.json()["run_id"])
    assert settled["status"] == "UNCERTIFIED_DRAFT", settled

    client_ok, _, _ = api_client_factory()
    r2 = client_ok.post("/api/v1/projects/p-f12-bgt/ontology/construct", json={})
    assert r2.status_code == 202, r2.text
    resumed = poll_run_until_settled(client_ok, "p-f12-bgt", r2.json()["run_id"])
    assert resumed["status"] == "HOLD_CHECKPOINTED", resumed
    assert resumed["phase"] == "glossary_approval"


# ---------------------------------------------------------------------------
# Feature 13: Layer-4 Multi-Key Projection & Packed Reranking (5 boundary/negative cases)
# ---------------------------------------------------------------------------


def _t2_f13_01(env: IsolatedE2EEnv, _: Any) -> None:
    mt = build_saas_and_multitenant_corpus(env.ws / "mt")
    prof = env.ws / "mt_prof.json"
    g_out = env.ws / "mt_ground.json"
    ont_out = env.ws / "mt_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof)], env=env).exit_code == 0
    assert ground_profile_via_mode1_rerank(prof, env=env, out_path=g_out, knowledge_source="fibo", min_prior_score=0.70).exit_code == 0
    assert invoke_cli_json(["ontology", "project", "--grounding", str(g_out), "--profile", str(prof), "--out", str(ont_out)], env=env).exit_code == 0
    ont = yaml.safe_load(ont_out.read_text(encoding="utf-8"))
    orders_concepts = [c for c in ont.get("concepts", []) if "order" in c["concept_name"].lower()]
    assert orders_concepts, f"Expected Orders concept in projected ontology: {ont}"
    attr_names = {a["name"] for a in orders_concepts[0].get("attributes", [])}
    assert "customer_id" not in attr_names
    orders_rels = [
        r for r in ont.get("relationships", []) if r.get("source_concept_uri") == orders_concepts[0]["concept_uri"]
    ]
    assert any(set(r.get("source_col_names", [])) >= {"tenant_id", "customer_id"} for r in orders_rels)


def _t2_f13_02(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "conflict.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE regions (region_id TEXT PRIMARY KEY, name TEXT)")
        conn.execute("CREATE TABLE orders (order_id TEXT PRIMARY KEY, region_id TEXT)")
        conn.executemany("INSERT INTO regions VALUES (?, ?)", [(f"R{i}", f"Region {i}") for i in range(1, 21)])
        # 74% overlap (MEDIUM)
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?)",
            [(f"O{i}", f"R{((i - 1) % 20) + 1}" if i <= 37 else f"X{i}") for i in range(1, 51)],
        )
        conn.commit()
    glos = env.ws / "code_glos.yaml"
    glos.write_text(
        yaml.safe_dump(
            {"version": 1, "terms": {"region_code": {"label": "Region Code", "definition": "Region enum", "aliases": ["region_id"], "kind": "code"}}}
        ),
        encoding="utf-8",
    )
    prof = env.ws / "c_prof.json"
    g_out = env.ws / "c_ground.json"
    ont_out = env.ws / "c_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--out", str(prof)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(glos), "--mode", "deterministic_only", "--skip-reason", "row8", "--out", str(g_out)], env=env).exit_code == 0
    res = invoke_cli_json(["ontology", "project", "--grounding", str(g_out), "--profile", str(prof), "--out", str(ont_out)], env=env)
    assert res.exit_code == 0 and res.ok
    assert res.data.get("clarification_questions") or ont_out.is_file()


def _t2_f13_03(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "slug_chars.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE "Order Details (2025)" ("Line Item ID" INTEGER PRIMARY KEY, "Unit Price $" REAL)')
        conn.execute('INSERT INTO "Order Details (2025)" VALUES (1, 9.99)')
        conn.commit()
    prof = env.ws / "slug_prof.json"
    g_out = env.ws / "slug_ground.json"
    ont_out = env.ws / "slug_ont.yaml"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{db}", "--out", str(prof)], env=env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--knowledge-source", "fibo", "--mode", "deterministic_only", "--skip-reason", "slug", "--out", str(g_out)], env=env).exit_code == 0
    res = invoke_cli_json(["ontology", "project", "--grounding", str(g_out), "--profile", str(prof), "--out", str(ont_out)], env=env)
    assert res.exit_code == 0 and res.ok


def _t2_f13_04(env: IsolatedE2EEnv, _: Any) -> None:
    bad_g = env.ws / "bad_ground.json"
    bad_g.write_text('{"invalid": true}', encoding="utf-8")
    prof = env.ws / "empty_prof.json"
    prof.write_text('{"schema_version": 1, "profiles": []}', encoding="utf-8")
    r = invoke_cli_json(["ontology", "project", "--grounding", str(bad_g), "--profile", str(prof), "--out", str(env.ws / "o.yaml")], env=env)
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f13_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory(fault=MockFaultSpec(raise_error_code="AGENT_EXECUTION_FAILED"))  # type: ignore[arg-type]
    _init_proj(client, "p-f13-err")
    _attach(client, "p-f13-err", kind="sqlite", uri=str(nw.sqlite_path))
    r = client.post("/api/v1/ontology/ground", json={"project_id": "p-f13-err", "knowledge_source": "fibo"})
    assert_problem_json(r, status=502, error_code="AGENT_EXECUTION_FAILED")


# ---------------------------------------------------------------------------
# Feature 14: Layer-4 Step 4-5 Orchestration, `agy` Parity & MCP (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f14_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory(provider="claude-cli")
    _init_proj(client, "p-f14-draft-com")
    src = client.post(
        "/api/v1/projects/p-f14-draft-com/sources",
        json={"kind": "sqlite", "uri_or_filename": str(nw.sqlite_path)},
    ).json()
    r1 = client.post("/api/v1/projects/p-f14-draft-com/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f14-draft-com", r1["run_id"])
    receipts = read_bundle_grounding_receipts(client, "p-f14-draft-com", env.ws / "f14_01_hold.opendv.zip")
    assert len(receipts) == 0
    tbl = client.get("/api/v1/projects/p-f14-draft-com/evidence/tables/index").json()[0]
    c_resp = client.post(
        "/api/v1/projects/p-f14-draft-com/ontology/commit",
        json={
            "base_revision_id": get_active_ontology_rev_id(client, "p-f14-draft-com"),
            "rationale": "Draft commit fail",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:testdom:DraftQuarantine",
                    "concept_name": "DraftQuarantine",
                    "description": "Should fail while draft glossary approval hold is open.",
                    "table_bindings": [
                        {
                            "source_id": src["source_id"],
                            "table_id": tbl["table_id"],
                            "col_name": "*",
                        }
                    ],
                }
            ],
        },
    )
    assert_problem_json(c_resp, status=202, error_code="HOLD_CHECKPOINTED")


def _t2_f14_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f14-occ-com")
    _attach(client, "p-f14-occ-com", kind="sqlite", uri=str(nw.sqlite_path))
    c_resp = client.post(
        "/api/v1/projects/p-f14-occ-com/ontology/commit",
        json={
            "base_revision_id": "rev_stale_9999",
            "rationale": "Stale OCC commit",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:testdom:StaleOcc",
                    "concept_name": "StaleOcc",
                    "description": "OCC stale revision rejection test.",
                }
            ],
        },
    )
    assert_problem_json(c_resp, status=409, error_code="REVISION_CONFLICT")


def _t2_f14_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    db, _ = build_wide_catalog(env.ws / "w20", num_tables=1, cols_per_table=20)
    client, _, harness = api_client_factory(provider="agy")
    _init_proj(client, "p-f14-colclip")
    _attach(client, "p-f14-colclip", kind="sqlite", uri=str(db))
    r1 = client.post("/api/v1/projects/p-f14-colclip/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f14-colclip", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f14-colclip/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f14-colclip/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    poll_run_until_settled(client, "p-f14-colclip", app_r["resumed_run_id"])
    step4_reqs = [r for r in harness.requests if getattr(r, "step", "") == "step4"]
    assert step4_reqs
    assert "entity_id" in step4_reqs[-1].prompt and "ref_parent_id" in step4_reqs[-1].prompt


def _t2_f14_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f14-val")
    _attach(client, "p-f14-val", kind="sqlite", uri=str(nw.sqlite_path))
    v_resp = client.post(
        "/api/v1/projects/p-f14-val/ontology/validate",
        json={"yaml_text": "ontology_version: '1.0.0'\nconcepts: [\n"},
    )
    assert_problem_json(v_resp, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f14_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f14-notfound")
    r = client.post(
        "/api/v1/projects/missing_project/ontology/glossary/confirm",
        json={"expected_glossary_sha256": "a" * 64, "confirmed_by": "steward"},
    )
    assert_problem_json(r, status=404, error_code="RESOURCE_NOT_FOUND")
    _ = corpus


# ---------------------------------------------------------------------------
# Feature 15: Layer-5 CLI, REST API & Contracts (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f15_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f15-2mb")
    _attach(client, "p-f15-2mb", kind="sqlite", uri=str(nw.sqlite_path))
    boot = client.post("/api/v1/projects/p-f15-2mb/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    over_2mb = write_oversized_glossary_yaml(env.ws / "over_2mb.yaml", target_bytes=2 * 1024 * 1024 + 256)
    r = client.post(
        "/api/v1/projects/p-f15-2mb/ontology/glossary/approve",
        json={
            "draft_yaml": over_2mb.read_text(encoding="utf-8"),
            "expected_draft_sha256": boot["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f15_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    over_2mb = write_oversized_glossary_yaml(env.ws / "http_2mb.yaml", target_bytes=2 * 1024 * 1024 + 256)
    req = json.loads(build_fibo_ground_request(env.ws / "fibo").read_text(encoding="utf-8"))
    r = client.post(
        "/api/v1/ontology/ground",
        json={"request": req, "knowledge_source": "glossary", "glossary_path": str(over_2mb)},
    )
    assert r.status_code in {400, 413}


def _t2_f15_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    req = json.loads(build_fibo_ground_request(env.ws / "fibo").read_text(encoding="utf-8"))
    r = client.post(
        "/api/v1/ontology/ground",
        json={"request": req, "knowledge_source": "glossary", "glossary_path": "../escape.yaml"},
    )
    assert r.status_code in {400, 403, 422}


def _t2_f15_04(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    req = json.loads(build_fibo_ground_request(env.ws / "fibo").read_text(encoding="utf-8"))
    r = client.post(
        "/api/v1/ontology/ground",
        json={"request": req, "knowledge_source": "glossary", "glossary_path": str(env.ws / "g.yaml:ads_stream")},
    )
    assert r.status_code in {400, 403, 422}


def _t2_f15_05(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    r = client.post(
        "/api/v1/projects",
        content=b"project_id=x",
        headers={"Content-Type": "text/plain"},
    )
    assert_problem_json(r, status=415, error_code="UNSUPPORTED_MEDIA_TYPE")


# ---------------------------------------------------------------------------
# Feature 16: Mode-1 Stateless Skill & Bundle Workflow (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f16_01(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    prof = env.ws / "prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof)], env=env).exit_code == 0
    draft_bundle = env.ws / "draft_bundle.json"
    draft_bundle.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "draft_sha256": "a" * 64,
                "approval_status": "PENDING_STEWARD_APPROVAL",
                "source_profile_fingerprints": {},
                "draft_glossary_yaml": "version: 1\nterms:\n  t1:\n    label: T1\n    definition: D1\n",
                "coverage_preview": {
                    "total_tables": 1,
                    "total_columns": 1,
                    "anchored_tables_pct": 100.0,
                    "covered_columns_pct": 100.0,
                    "high_conf_fks_wired": 0,
                    "composite_fks_wired": 0,
                    "self_hierarchies_wired": 0,
                    "ap12_tables_detected": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    r = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof), "--glossary", str(draft_bundle), "--mode", "deterministic_only", "--skip-reason", "draft_block"],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code in {"ONT_EVO_CONTRACT_VIOLATION", "SYNTAX_INVALID_ARGUMENT"}
    assert_zero_opendv_disk_writes(env.ws)


def _t2_f16_02(env: IsolatedE2EEnv, _: Any) -> None:
    req = build_fibo_ground_request(env.ws / "fibo")
    r = invoke_cli_json(
        ["ontology", "ground", "--project", "some_proj", "--input", str(req)],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f16_03(env: IsolatedE2EEnv, _: Any) -> None:
    req = build_fibo_ground_request(env.ws / "fibo")
    r = invoke_cli_json(
        ["ontology", "ground", "--input", str(req), "--mode", "deterministic_only"],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f16_04(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    prof = env.ws / "prof.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof)], env=env).exit_code == 0
    r = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof), "--input", str(env.ws / "req.json")],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def _t2_f16_05(env: IsolatedE2EEnv, _: Any) -> None:
    corpus = build_saas_and_multitenant_corpus(env.ws / "saas")
    r = invoke_cli_json(
        ["ontology", "glossary", "--action", "approve", "--draft-in", str(corpus["saas_glossary"]), "--approved-by", ""],
        env=env,
    )
    assert r.exit_code == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"
    assert_zero_opendv_disk_writes(env.ws)


# ---------------------------------------------------------------------------
# Feature 17: Calibration, Benchmarks & Step-7 DuckDB Execution (5 negative/boundary cases)
# ---------------------------------------------------------------------------


def _t2_f17_01(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f17-nostate")
    r = client.post("/api/v1/projects/p-f17-nostate/storage/compile", json={"target_id": "invalid_target", "dbt_sql_dialect": "duckdb"})
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f17_02(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f17-nomig")
    _attach(client, "p-f17-nomig", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f17-nomig/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f17-nomig", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f17-nomig/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f17-nomig/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    done4 = poll_run_until_settled(client, "p-f17-nomig", app_r["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4
    commit_staged_ontology(client, "p-f17-nomig", rationale="Commit ontology before source binary removal")
    vb_resp = client.post("/api/v1/projects/p-f17-nomig/runs", json={"policy": "balanced"})
    assert vb_resp.status_code == 202, vb_resp.text
    done6 = poll_run_until_settled(client, "p-f17-nomig", vb_resp.json()["run_id"], step="step6")
    assert done6["status"] == "COMPLETED", done6
    nw.sqlite_path.unlink()
    r = client.post("/api/v1/projects/p-f17-nomig/storage/migrate", json={"target_id": "duckdb_local"})
    assert_problem_json(r, status=409, error_code="SOURCE_BINARY_ABSENT")


def _t2_f17_03(env: IsolatedE2EEnv, api_client_factory: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw")
    client, _, _ = api_client_factory()
    _init_proj(client, "p-f17-rw")
    _attach(client, "p-f17-rw", kind="sqlite", uri=str(nw.sqlite_path))
    r1 = client.post("/api/v1/projects/p-f17-rw/ontology/construct", json={}).json()
    poll_run_until_settled(client, "p-f17-rw", r1["run_id"])
    boot = client.post("/api/v1/projects/p-f17-rw/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app_r = client.post(
        "/api/v1/projects/p-f17-rw/ontology/glossary/approve",
        json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
    ).json()
    done4 = poll_run_until_settled(client, "p-f17-rw", app_r["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4
    commit_staged_ontology(client, "p-f17-rw", rationale="Commit ontology before DuckDB migrate and query guard")
    vb_resp = client.post("/api/v1/projects/p-f17-rw/runs", json={"policy": "balanced"})
    assert vb_resp.status_code == 202, vb_resp.text
    done6 = poll_run_until_settled(client, "p-f17-rw", vb_resp.json()["run_id"], step="step6")
    assert done6["status"] == "COMPLETED", done6
    comp = client.post("/api/v1/projects/p-f17-rw/storage/compile", json={"target_id": "duckdb_local", "dbt_sql_dialect": "duckdb"})
    assert comp.status_code == 200, comp.text
    mig = client.post("/api/v1/projects/p-f17-rw/storage/migrate", json={"target_id": "duckdb_local"})
    assert mig.status_code == 200, mig.text
    r = client.post("/api/v1/projects/p-f17-rw/storage/query", json={"sql": "DROP TABLE Orders", "limit": 10})
    assert_problem_json(r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")


def _t2_f17_04(env: IsolatedE2EEnv, _: Any) -> None:
    db = env.ws / "empty_duck.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE empty_tbl (id INTEGER PRIMARY KEY, label VARCHAR);")
    finally:
        con.close()
    prof = env.ws / "empty_prof.json"
    r = invoke_cli_json(["model", "profile", "--source", f"duckdb:{db}", "--out", str(prof)], env=env)
    assert r.exit_code == 0 and r.ok
    assert json.loads(prof.read_text(encoding="utf-8"))["pk_containment_overlaps"] == []


def _t2_f17_05(env: IsolatedE2EEnv, _: Any) -> None:
    nw = build_northwind_sqlite(env.ws / "nw", include_fks=False)
    prof = env.ws / "nw_prof.json"
    g_out = env.ws / "nw_ground.json"
    nw_gloss = env.ws / "nw_glossary.yaml"
    nw_gloss.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {
                    "order": {"label": "Order", "definition": "Sales order header.", "aliases": ["Orders", "OrderID"], "kind": "entity"},
                    "customer": {"label": "Customer", "definition": "Purchasing customer.", "aliases": ["Customers", "CustomerID"], "kind": "entity"},
                    "employee": {"label": "Employee", "definition": "Company employee.", "aliases": ["Employees", "EmployeeID"], "kind": "entity"},
                    "product": {"label": "Product", "definition": "Catalog product.", "aliases": ["Products", "ProductID"], "kind": "entity"},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--out", str(prof)], env=env).exit_code == 0
    r = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof), "--knowledge-source", "auto", "--glossary", str(nw_gloss), "--mode", "deterministic_only", "--skip-reason", "no_fibo_leak", "--out", str(g_out)],
        env=env,
    )
    assert r.exit_code == 0 and r.ok
    assert r.data["tables"]
    for t in r.data["tables"]:
        for c in t["columns"]:
            for ch in c.get("choices", []):
                assert not str(ch.get("entry_id", "")).startswith("https://spec.edmcouncil.org/fibo/")


TIER2_CASES: list[tuple[str, Callable[[IsolatedE2EEnv, Any], None]]] = [
    ("T2-F01-01", _t2_f01_01),
    ("T2-F01-02", _t2_f01_02),
    ("T2-F01-03", _t2_f01_03),
    ("T2-F01-04", _t2_f01_04),
    ("T2-F01-05", _t2_f01_05),
    ("T2-F02-01", _t2_f02_01),
    ("T2-F02-02", _t2_f02_02),
    ("T2-F02-03", _t2_f02_03),
    ("T2-F02-04", _t2_f02_04),
    ("T2-F02-05", _t2_f02_05),
    ("T2-F03-01", _t2_f03_01),
    ("T2-F03-02", _t2_f03_02),
    ("T2-F03-03", _t2_f03_03),
    ("T2-F03-04", _t2_f03_04),
    ("T2-F03-05", _t2_f03_05),
    ("T2-F04-01", _t2_f04_01),
    ("T2-F04-02", _t2_f04_02),
    ("T2-F04-03", _t2_f04_03),
    ("T2-F04-04", _t2_f04_04),
    ("T2-F04-05", _t2_f04_05),
    ("T2-F05-01", _t2_f05_01),
    ("T2-F05-02", _t2_f05_02),
    ("T2-F05-03", _t2_f05_03),
    ("T2-F05-04", _t2_f05_04),
    ("T2-F05-05", _t2_f05_05),
    ("T2-F06-01", _t2_f06_01),
    ("T2-F06-02", _t2_f06_02),
    ("T2-F06-03", _t2_f06_03),
    ("T2-F06-04", _t2_f06_04),
    ("T2-F06-05", _t2_f06_05),
    ("T2-F07-01", _t2_f07_01),
    ("T2-F07-02", _t2_f07_02),
    ("T2-F07-03", _t2_f07_03),
    ("T2-F07-04", _t2_f07_04),
    ("T2-F07-05", _t2_f07_05),
    ("T2-F08-01", _t2_f08_01),
    ("T2-F08-02", _t2_f08_02),
    ("T2-F08-03", _t2_f08_03),
    ("T2-F08-04", _t2_f08_04),
    ("T2-F08-05", _t2_f08_05),
    ("T2-F09-01", _t2_f09_01),
    ("T2-F09-02", _t2_f09_02),
    ("T2-F09-03", _t2_f09_03),
    ("T2-F09-04", _t2_f09_04),
    ("T2-F09-05", _t2_f09_05),
    ("T2-F10-01", _t2_f10_01),
    ("T2-F10-02", _t2_f10_02),
    ("T2-F10-03", _t2_f10_03),
    ("T2-F10-04", _t2_f10_04),
    ("T2-F10-05", _t2_f10_05),
    ("T2-F11-01", _t2_f11_01),
    ("T2-F11-02", _t2_f11_02),
    ("T2-F11-03", _t2_f11_03),
    ("T2-F11-04", _t2_f11_04),
    ("T2-F11-05", _t2_f11_05),
    ("T2-F12-01", _t2_f12_01),
    ("T2-F12-02", _t2_f12_02),
    ("T2-F12-03", _t2_f12_03),
    ("T2-F12-04", _t2_f12_04),
    ("T2-F12-05", _t2_f12_05),
    ("T2-F13-01", _t2_f13_01),
    ("T2-F13-02", _t2_f13_02),
    ("T2-F13-03", _t2_f13_03),
    ("T2-F13-04", _t2_f13_04),
    ("T2-F13-05", _t2_f13_05),
    ("T2-F14-01", _t2_f14_01),
    ("T2-F14-02", _t2_f14_02),
    ("T2-F14-03", _t2_f14_03),
    ("T2-F14-04", _t2_f14_04),
    ("T2-F14-05", _t2_f14_05),
    ("T2-F15-01", _t2_f15_01),
    ("T2-F15-02", _t2_f15_02),
    ("T2-F15-03", _t2_f15_03),
    ("T2-F15-04", _t2_f15_04),
    ("T2-F15-05", _t2_f15_05),
    ("T2-F16-01", _t2_f16_01),
    ("T2-F16-02", _t2_f16_02),
    ("T2-F16-03", _t2_f16_03),
    ("T2-F16-04", _t2_f16_04),
    ("T2-F16-05", _t2_f16_05),
    ("T2-F17-01", _t2_f17_01),
    ("T2-F17-02", _t2_f17_02),
    ("T2-F17-03", _t2_f17_03),
    ("T2-F17-04", _t2_f17_04),
    ("T2-F17-05", _t2_f17_05),
]


@pytest.mark.hardening
@pytest.mark.parametrize(
    ("case_id", "runner"),
    TIER2_CASES,
    ids=[case[0] for case in TIER2_CASES],
)
def test_tier2_boundary_and_errors(
    case_id: str,
    runner: Callable[[IsolatedE2EEnv, Any], None],
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """Execute Tier-2 boundary, negative, and error test case across Features #1-#17."""
    _ = case_id
    runner(e2e_env, api_client_factory)
