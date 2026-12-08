"""Opaque-box CLI, HTTP/SSE, `.opendv.zip`, Mode-1, and DuckDB Step-7 verification helpers."""

from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import httpx
import uvicorn
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from opendv.api.server import create_app
from opendv.cli.main import app as cli_app
from opendv.service import OpenDVService
from tests.e2e_arbitrary_grounding.conftest import IsolatedE2EEnv


@dataclass(frozen=True)
class CliResult:
    """Normalized opaque-box CLI invocation result."""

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


def invoke_cli_json(
    args: Sequence[str],
    *,
    env: IsolatedE2EEnv,
    api_url: str | None = None,
    use_subprocess: bool = False,
) -> CliResult:
    """Invoke `opendv --json ...` via `CliRunner` or subprocess `python -m opendv.cli`."""
    prefix = ["--api-url", api_url] if api_url else []
    full_args = [*prefix, "--json", *args]
    if use_subprocess:
        proc = subprocess.run(
            [sys.executable, "-m", "opendv.cli", *full_args],
            cwd=str(env.ws),
            env=env.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        stdout = proc.stdout
        stderr = proc.stderr
        exit_code = proc.returncode
    else:
        runner = CliRunner()
        res = runner.invoke(cli_app, full_args, env=env.env)
        stdout = res.stdout
        stderr = getattr(res, "stderr", "") or ""
        exit_code = res.exit_code

    parsed: dict[str, Any] | None = None
    stripped = stdout.strip()
    if stripped:
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            parsed = None
    return CliResult(exit_code=exit_code, stdout=stdout, stderr=stderr, envelope=parsed)


def invoke_cli_plain(
    args: Sequence[str],
    *,
    env: IsolatedE2EEnv,
    api_url: str | None = None,
) -> CliResult:
    """Invoke `opendv` in plain-text mode via `CliRunner`."""
    prefix = ["--api-url", api_url] if api_url else []
    runner = CliRunner()
    res = runner.invoke(cli_app, [*prefix, *args], env=env.env)
    return CliResult(
        exit_code=res.exit_code,
        stdout=res.stdout,
        stderr=getattr(res, "stderr", "") or "",
        envelope=None,
    )


def assert_zero_opendv_disk_writes(work_dir: Path) -> None:
    """Assert Mode-1 stateless execution created zero bytes in `.opendv/` or `project.sqlite`."""
    opendv_dir = work_dir / ".opendv"
    if opendv_dir.exists():
        files = [p for p in opendv_dir.rglob("*") if p.is_file()]
        total_bytes = sum(p.stat().st_size for p in files)
        assert not files and total_bytes == 0, (
            f"Expected 0 bytes written in {opendv_dir}, found {len(files)} files ({total_bytes} bytes)"
        )
    sqlite_files = list(work_dir.glob("project.sqlite*"))
    assert not sqlite_files, f"Unexpected SQLite files in Mode-1 workspace: {sqlite_files}"


def assert_problem_json(
    response: httpx.Response,
    *,
    status: int,
    error_code: str,
) -> dict[str, Any]:
    """Assert RFC 9457 `application/problem+json` response status and error_code."""
    assert response.status_code == status, f"Expected {status}, got {response.status_code}: {response.text}"
    ct = response.headers.get("content-type", "")
    assert "application/problem+json" in ct or "application/json" in ct, ct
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


def ground_profile_via_mode1_rerank(
    prof_path: Path,
    *,
    env: IsolatedE2EEnv,
    out_path: Path,
    glossary: Path | None = None,
    knowledge_source: str = "fibo",
    min_prior_score: float = 0.0,
) -> CliResult:
    """Run Mode-1 `--emit-rerank-packets` -> synthetic `RerankResultBundle` -> `--rerank-results`."""
    pkts_path = out_path.with_name(f"{out_path.stem}_pkts.json")
    res_path = out_path.with_name(f"{out_path.stem}_res.json")
    emit_cmd = [
        "ontology",
        "ground",
        "--profile",
        str(prof_path),
        "--emit-rerank-packets",
        str(pkts_path),
    ]
    if glossary is not None:
        emit_cmd.extend(["--glossary", str(glossary)])
    else:
        emit_cmd.extend(["--knowledge-source", knowledge_source])
    r_emit = invoke_cli_json(emit_cmd, env=env)
    assert r_emit.exit_code == 0 and r_emit.ok, r_emit.stdout

    pkts = json.loads(pkts_path.read_text(encoding="utf-8"))
    batch_results: dict[str, Any] = {}
    for batch in pkts.get("batches", []):
        assignments = []
        for pkt in batch.get("packets", []):
            cands = pkt.get("candidates") or []
            good = bool(cands and float(cands[0].get("prior_score", 0.0)) >= min_prior_score)
            assignments.append(
                {
                    "table_id": pkt.get("table_id"),
                    "signature_id": pkt.get("signature_id"),
                    "column_name": pkt["column_name"],
                    "selected_index": 0 if good else None,
                    "abstain": not good,
                    "confidence": 0.9 if good else 0.0,
                    "rationale": "Mode-1 opaque-box rerank match" if good else "Out of vocabulary",
                }
            )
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
    final_cmd = [
        "ontology",
        "ground",
        "--profile",
        str(prof_path),
        "--rerank-results",
        str(res_path),
        "--out",
        str(out_path),
    ]
    if glossary is not None:
        final_cmd.extend(["--glossary", str(glossary)])
    else:
        final_cmd.extend(["--knowledge-source", knowledge_source])
    return invoke_cli_json(final_cmd, env=env)


def read_sse_events(
    client: TestClient,
    url: str,
) -> list[dict[str, str]]:
    """Consume an SSE endpoint via `TestClient` and parse event frames."""
    frames: list[dict[str, str]] = []
    with client.stream("GET", url) as resp:
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("content-type", "").startswith("text/event-stream")
        cur: dict[str, str] = {}
        for line in resp.iter_lines():
            if line == "":
                if cur:
                    frames.append(cur)
                    cur = {}
                continue
            if line.startswith(":"):
                continue
            key, _, val = line.partition(":")
            cur[key.strip()] = val.lstrip()
        if cur:
            frames.append(cur)
    return frames


def inspect_opendv_zip(bundle_path: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Read `.opendv.zip`, verify manifest SHA-256 digests, and return `(manifest, entries)`."""
    assert bundle_path.is_file(), f"Bundle missing: {bundle_path}"
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names, f"manifest.json missing in {names}"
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


def compute_sha256_text(text: str) -> str:
    """Compute SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_sha256_jcs(payload: Any) -> str:
    """Compute canonical JSON (RFC 8785 subset) SHA-256 hex digest."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def get_active_ontology_rev_id(client: Any, project_id: str) -> str:
    """Read `ProjectState.active_ontology_rev_id` from `GET /api/v1/projects/{project_id}`."""
    resp = client.get(f"/api/v1/projects/{project_id}")
    assert resp.status_code == 200, resp.text
    rev_id = resp.json().get("active_ontology_rev_id")
    assert isinstance(rev_id, str) and rev_id, f"Missing active_ontology_rev_id: {resp.json()}"
    return rev_id


def read_bundle_grounding_receipts(
    client: Any,
    project_id: str,
    out_path: Path,
) -> list[dict[str, Any]]:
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
    if not raw:
        return []
    return [json.loads(line)["payload"] for line in raw.splitlines() if line.strip()]


def fill_commit_accountability_exclusions(
    client: Any,
    project_id: str,
    base_rev: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Populate `confirmed_exclusions` via POST /ontology/accountability so E2E commits pass."""
    acc_resp = client.post(
        f"/api/v1/projects/{project_id}/ontology/accountability",
        json={
            "base_revision_id": base_rev,
            "operations": payload.get("operations"),
            "yaml_text": payload.get("yaml_text"),
        },
    )
    if acc_resp.status_code == 200:
        acc = acc_resp.json()
        if not acc.get("commit_allowed", True):
            confirmed_exclusions: list[dict[str, Any]] = list(
                payload.get("confirmed_exclusions") or []
            )
            seen_excl: set[tuple[str, str, str]] = {
                (e["source_id"], e["table_id"], e["col_name"])
                for e in confirmed_exclusions
            }
            for entry in acc.get("entries", []):
                key = (entry["source_id"], entry["table_id"], entry["col_name"])
                if key in seen_excl:
                    continue
                state = entry.get("state")
                if state == "SUGGESTED_EXCLUSION":
                    seen_excl.add(key)
                    confirmed_exclusions.append(
                        {
                            "source_id": entry["source_id"],
                            "table_id": entry["table_id"],
                            "col_name": entry["col_name"],
                            "category": entry.get("suggested_category")
                            or "technical_surrogate",
                            "rationale": entry.get("suggested_rationale")
                            or "Steward confirmed system exclusion in E2E harness.",
                            "confirmed_by": "human",
                        }
                    )
                elif state in ("UNMAPPED", "NEEDS_CONFIRMATION", "STAGED_UNACCEPTED"):
                    seen_excl.add(key)
                    confirmed_exclusions.append(
                        {
                            "source_id": entry["source_id"],
                            "table_id": entry["table_id"],
                            "col_name": entry["col_name"],
                            "category": "user_excluded",
                            "rationale": "Steward confirmed non-modeled column exclusion in E2E harness.",
                            "confirmed_by": "human",
                        }
                    )
            if confirmed_exclusions:
                payload["confirmed_exclusions"] = confirmed_exclusions
    return payload


def commit_staged_ontology(
    client: Any,
    project_id: str,
    *,
    rationale: str = "Commit staged ontology concepts and proposals.",
    expected_status: int | None = 200,
) -> Any:
    """Commit staged candidates/proposals into `GraphAOntology` (never sending `operations: []`)."""
    base_rev = get_active_ontology_rev_id(client, project_id)
    bundle_resp = client.get(f"/api/v1/projects/{project_id}/ontology")
    assert bundle_resp.status_code == 200, bundle_resp.text
    bundle = bundle_resp.json()
    ont = bundle.get("ontology", {})
    seen_concept_uris = {c["concept_uri"] for c in ont.get("concepts", [])}
    seen_rel_uris = {r["relationship_uri"] for r in ont.get("relationships", [])}
    seen_enum_uris = {e["enum_uri"] for e in ont.get("enumerations", [])}

    pending_props = [
        p for p in bundle.get("ontology_proposals", []) if p.get("status") == "PENDING_STEWARD"
    ]
    committed_prop_ids = [p["proposal_id"] for p in pending_props]

    ops: list[dict[str, Any]] = []
    for prop in pending_props:
        for op in prop.get("delta_ops", []):
            op_type = op.get("op_type")
            if op_type == "AddConcept":
                uri = op.get("concept_uri")
                if not uri or uri in seen_concept_uris:
                    continue
                seen_concept_uris.add(uri)
            elif op_type == "AddRelationship":
                ruri = (op.get("relationship") or {}).get("relationship_uri")
                if not ruri or ruri in seen_rel_uris:
                    continue
                seen_rel_uris.add(ruri)
            elif op_type == "AddEnumeration":
                euri = (op.get("enumeration") or {}).get("enum_uri")
                if not euri or euri in seen_enum_uris:
                    continue
                seen_enum_uris.add(euri)
            ops.append(op)

    payload: dict[str, Any] = {
        "base_revision_id": base_rev,
        "rationale": rationale,
        "committed_proposal_ids": committed_prop_ids,
    }
    if ops:
        payload["operations"] = ops
    else:
        exp = client.get(
            f"/api/v1/projects/{project_id}/ontology/export",
            params={"format": "yaml", "include_staged": "true"},
        )
        assert exp.status_code == 200, exp.text
        parsed_yaml = yaml.safe_load(exp.text) or {}
        non_quarantined = [
            c
            for c in parsed_yaml.get("concepts", [])
            if "staged:quarantined" not in (c.get("governance_tags") or [])
        ]
        if non_quarantined:
            payload["yaml_text"] = exp.text
        else:
            tbl_resp = client.get(f"/api/v1/projects/{project_id}/evidence/tables/index")
            assert tbl_resp.status_code == 200, tbl_resp.text
            tbl_entries = tbl_resp.json()

            # Inspect profile.json from the project bundle (opaque-box public API) to
            # distinguish 0-non-PK-attribute junction tables from entity tables.
            prof_tables_by_id: dict[str, dict[str, Any]] = {}
            overlaps: list[dict[str, Any]] = []
            b_resp = client.get(f"/api/v1/projects/{project_id}/bundle")
            if b_resp.status_code == 200:
                import io

                with zipfile.ZipFile(io.BytesIO(b_resp.content), "r") as zf:
                    if "profile.json" in zf.namelist():
                        prof_list = json.loads(zf.read("profile.json").decode("utf-8"))
                        for p in prof_list:
                            for t in p.get("tables", []):
                                prof_tables_by_id[str(t.get("table_id") or "")] = t
                            overlaps.extend(p.get("pk_containment_overlaps", []))

            edges_by_left: dict[str, list[tuple[list[str], str, list[str]]]] = {}
            for ov in overlaps:
                if ov.get("confidence_tier") == "LOW_SUPPRESSED":
                    continue
                ltid = str(ov.get("left_table_id") or "")
                rtid = str(ov.get("right_table_id") or "")
                lcols = [str(c) for c in (ov.get("left_cols") or ([ov["left_col"]] if ov.get("left_col") else []))]
                rcols = [str(c) for c in (ov.get("right_cols") or ([ov["right_col"]] if ov.get("right_col") else []))]
                if ltid and rtid and ltid != rtid and lcols and rcols:
                    edges_by_left.setdefault(ltid, []).append((lcols, rtid, rcols))

            # Fallback to declared fk_ref on profile columns when overlaps are absent
            if not edges_by_left:
                name_to_tid = {str(t.get("table_name") or ""): tid for tid, t in prof_tables_by_id.items()}
                for tid, ptbl in prof_tables_by_id.items():
                    for col in ptbl.get("columns", []):
                        fk_ref = col.get("fk_ref")
                        if not isinstance(fk_ref, str) or "." not in fk_ref:
                            continue
                        rtbl_part, rcol = fk_ref.rsplit(".", 1)
                        rtid = rtbl_part if rtbl_part in prof_tables_by_id else name_to_tid.get(rtbl_part.split(":", 1)[-1], "")
                        if rtid and rtid != tid:
                            edges_by_left.setdefault(tid, []).append(([str(col["col_name"])], rtid, [rcol]))

            pure_junction_tids: set[str] = set()
            for tid, ptbl in prof_tables_by_id.items():
                cols = list(ptbl.get("columns", []))
                pk_cols = [c["col_name"] for c in cols if c.get("is_pk") or c.get("pk_ord") is not None]
                non_pk_cols = [c["col_name"] for c in cols if not (c.get("is_pk") or c.get("pk_ord") is not None)]
                j_edges = edges_by_left.get(tid, [])
                covered = {c for lcols, _, _ in j_edges for c in lcols}
                targets = {rtid for _, rtid, _ in j_edges}
                if not non_pk_cols and len(pk_cols) >= 2 and len(targets) >= 2 and set(pk_cols) <= covered:
                    pure_junction_tids.add(tid)

            synth_ops: list[dict[str, Any]] = []
            concept_uri_by_tid: dict[str, str] = {}
            for idx, tbl in enumerate(tbl_entries):
                tname = tbl["table_name"]
                tid = tbl["table_id"]
                sid = tbl["source_id"]
                if tid in pure_junction_tids:
                    continue
                slug = "".join(ch if ch.isalnum() else "_" for ch in tname.lower()).strip("_") or f"tbl_{idx}"
                uri = f"urn:e2e:{slug}_{idx}"
                concept_uri_by_tid[tid] = uri
                if uri in seen_concept_uris:
                    continue
                seen_concept_uris.add(uri)
                synth_ops.append(
                    {
                        "op_type": "AddConcept",
                        "concept_uri": uri,
                        "concept_name": tname,
                        "description": f"Steward committed concept for {tname}.",
                        "table_bindings": [{"source_id": sid, "table_id": tid, "col_name": "*"}],
                    }
                )

            # Emit relationship deltas for pure junction tables connecting referenced Hub concepts
            for tid in sorted(pure_junction_tids):
                ptbl = prof_tables_by_id[tid]
                tname = str(ptbl.get("table_name") or tid.split(":", 1)[-1])
                j_edges = edges_by_left.get(tid, [])
                valid_edges = [(lc, rtid, rc) for lc, rtid, rc in j_edges if rtid in concept_uri_by_tid]
                if len(valid_edges) >= 2:
                    src_cols_0, tgt_0, tgt_cols_0 = valid_edges[0]
                    src_cols_1, tgt_1, tgt_cols_1 = valid_edges[1]
                    slug = "".join(ch if ch.isalnum() else "_" for ch in tname.lower()).strip("_") or "junction"
                    ruri = f"urn:e2e:rel:{slug}"
                    if ruri not in seen_rel_uris:
                        seen_rel_uris.add(ruri)
                        synth_ops.append(
                            {
                                "op_type": "AddRelationship",
                                "relationship": {
                                    "relationship_uri": ruri,
                                    "relationship_name": slug,
                                    "source_concept_uri": concept_uri_by_tid[tgt_0],
                                    "target_concept_uri": concept_uri_by_tid[tgt_1],
                                    "cardinality": "MANY_TO_MANY",
                                    "target_link": f"lnk_{slug}",
                                    "grain_semantics": f"One row per {tname} association.",
                                    "description": f"Junction relationship via {tname}.",
                                    "source_table_id": tid,
                                    "source_col_names": src_cols_0,
                                    "target_col_names": tgt_cols_1,
                                },
                            }
                        )
            assert synth_ops, f"No proposals, staged concepts, or tables to commit for {project_id}"
            payload["operations"] = synth_ops
            payload["waive_quarantine"] = True

    if expected_status == 200:
        fill_commit_accountability_exclusions(client, project_id, base_rev, payload)

    resp = client.post(f"/api/v1/projects/{project_id}/ontology/commit", json=payload)
    if expected_status is not None:
        assert resp.status_code == expected_status, resp.text
    return resp


def verify_duckdb_table_has_rows(db_path: Path, table_names: Sequence[str]) -> dict[str, int]:
    """Verify compiled/migrated DuckDB target tables exist and hold `>= 1` row."""
    assert db_path.is_file(), f"DuckDB database not found at {db_path}"
    counts: dict[str, int] = {}
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute(
            "SELECT table_schema, table_name FROM information_schema.tables"
        ).fetchall()
        available_pairs = {(str(r[0]), str(r[1])) for r in rows}
        by_table_name: dict[str, list[str]] = {}
        for sch, tbl in available_pairs:
            by_table_name.setdefault(tbl, []).append(sch)

        for tname in table_names:
            if "." in tname:
                schema, table = tname.split(".", 1)
                assert (schema, table) in available_pairs, (
                    f"Expected DuckDB table '{schema}.{table}' missing; got {sorted(available_pairs)}"
                )
            else:
                resolved_tbl = tname
                matches = by_table_name.get(tname, [])
                if not matches:
                    bronze_candidate = f"bronze_{tname}"
                    matches = by_table_name.get(bronze_candidate, [])
                    if matches:
                        resolved_tbl = bronze_candidate
                    else:
                        raise AssertionError(
                            f"Expected DuckDB table '{tname}' missing; got {sorted(available_pairs)}"
                        )
                assert len(matches) == 1, (
                    f"Ambiguous unqualified DuckDB table '{resolved_tbl}' in schemas {matches}"
                )
                schema, table = matches[0], resolved_tbl

            q_schema = '"' + schema.replace('"', '""') + '"'
            q_table = '"' + table.replace('"', '""') + '"'
            row = con.execute(f"SELECT COUNT(*) FROM {q_schema}.{q_table}").fetchone()
            cnt = int(row[0]) if row else 0
            assert cnt >= 1, f"Table '{schema}.{table}' has 0 rows"
            counts[tname] = cnt
    finally:
        con.close()
    return counts


def free_loopback_port() -> int:
    """Reserve an available ephemeral loopback TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def run_loopback_api_server(service: OpenDVService) -> Iterator[str]:
    """Run a real local `uvicorn` HTTP server bound to `127.0.0.1:<port>`."""
    port = free_loopback_port()
    app = create_app(service=service, workspace_root=service.workspace_root)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                resp = httpx.get(f"{base_url}/api/v1/health", timeout=0.5)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Timed out waiting for loopback uvicorn test server.")
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Read and parse a YAML file into a dict."""
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"Expected YAML mapping in {path}"
    return loaded
