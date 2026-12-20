"""Read-only state probe for the adaptive Web-TTY tutorial recording driver."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from opendv.models import OpenDVError
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_telemetry import list_project_runs


def _summarize_run(run: object | None) -> dict[str, object] | None:
    if run is None:
        return None
    return {
        "run_id": getattr(run, "run_id", None),
        "status": getattr(run, "status", None),
        "phase": getattr(run, "phase", None),
        "last_seq": getattr(run, "last_seq", 0),
        "hold_reason": getattr(run, "hold_reason", None),
        "certification_status": getattr(run, "certification_status", None),
    }


def probe(cwd: pathlib.Path, project_id: str) -> dict[str, object]:
    proj_dir = cwd / ".opendv" / "projects" / project_id
    if not proj_dir.exists():
        return {
            "project_exists": False,
            "active_ontology_rev_id": None,
            "ontology_committed": False,
            "active_glossary_sha": None,
            "glossary_draft_status": None,
            "glossary_draft_sha": None,
            "latest_step4": None,
            "latest_step6": None,
            "active_vault_ir_rev_id": None,
            "duckdb_migrated": False,
        }

    svc = OpenDVService(cwd)
    try:
        proj = svc.get_project(project_id)
        glossary = svc.get_ontology_glossary(project_id)
        runs4 = list_project_runs(
            svc.runtime_store, project_id, step="step4", project_service=svc.project_service
        )
        runs6 = list_project_runs(
            svc.runtime_store, project_id, step="step6", project_service=svc.project_service
        )
        ont_rev = proj.active_ontology_rev_id
        committed = bool(ont_rev) and not str(ont_rev).startswith("rev-ont-v0.0.0-")
        duckdb_migrated = any(proj_dir.rglob("*.duckdb"))
        return {
            "project_exists": True,
            "active_ontology_rev_id": ont_rev,
            "ontology_committed": committed,
            "active_glossary_sha": glossary.active_sha256,
            "glossary_draft_status": glossary.draft_approval_status,
            "glossary_draft_sha": glossary.draft_sha256,
            "latest_step4": _summarize_run(runs4[0] if runs4 else None),
            "latest_step6": _summarize_run(runs6[0] if runs6 else None),
            "active_vault_ir_rev_id": proj.active_vault_ir_rev_id,
            "duckdb_migrated": duckdb_migrated,
        }
    finally:
        svc.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--project", default="olist_commerce")
    args = parser.parse_args()
    print(json.dumps(probe(pathlib.Path(args.cwd).resolve(), args.project)))


if __name__ == "__main__":
    try:
        main()
    except (OpenDVError, OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc), "project_exists": False}), file=sys.stderr)
        sys.exit(1)
