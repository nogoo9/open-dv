"""Dual-mode (in-process & HTTP) CLI client mixin for Stage 1 queue and evidence catalog."""

from __future__ import annotations

from typing import Any

from opendv.cli._client_workflows import CliWorkflowMixin, esc_non_blank, proj_route
from opendv.models.wire_dtos_ingestion import (
    CatalogPageResp,
    Stage1JobRecord,
    Stage1QueueSnapshotResp,
)


def _clean_params(raw: dict[str, Any]) -> dict[str, str | int | float | bool | None]:
    return {k: v for k, v in raw.items() if v is not None}


class CliIngestionMixin(CliWorkflowMixin):
    """Client operations for Stage 1 upload/OCR jobs and the harmonized evidence catalog."""

    def list_evidence_catalog(
        self,
        project_id: str,
        *,
        kind: str = "all",
        needs_ocr: bool | None = None,
        source_id: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> CatalogPageResp:
        """List paginated Stage 1 catalog entries across tables and documents."""
        params = _clean_params(
            {
                "kind": kind,
                "needs_ocr": needs_ocr,
                "source_id": source_id,
                "q": q,
                "limit": limit,
                "offset": offset,
            }
        )
        return self._call(
            lambda s: s.list_evidence_catalog(
                project_id,
                kind=kind,
                needs_ocr=needs_ocr,
                source_id=source_id,
                q=q,
                limit=limit,
                offset=offset,
            ),
            CatalogPageResp,
            "GET",
            proj_route(project_id, "/evidence/catalog"),
            params=params,
        )

    def get_stage1_jobs(self, project_id: str) -> Stage1QueueSnapshotResp:
        """Return active and recent terminal Stage 1 jobs for project_id."""
        return self._call(
            lambda s: s.get_stage1_jobs(project_id),
            Stage1QueueSnapshotResp,
            "GET",
            proj_route(project_id, "/stage1/jobs"),
        )

    def retry_stage1_job(self, project_id: str, job_id: str) -> Stage1JobRecord:
        """Retry a failed Stage 1 OCR job."""
        escaped = esc_non_blank(job_id, "job_id")
        return self._call(
            lambda s: s.retry_stage1_job(project_id, job_id),
            Stage1JobRecord,
            "POST",
            proj_route(project_id, f"/stage1/jobs/{escaped}/retry"),
        )

    def delete_stage1_job(self, project_id: str, job_id: str) -> dict[str, Any]:
        """Cancel an active Stage 1 job or dismiss a terminal job."""
        escaped = esc_non_blank(job_id, "job_id")
        if self.is_remote:
            self._http("DELETE", proj_route(project_id, f"/stage1/jobs/{escaped}"))
        else:
            self.service().delete_stage1_job(project_id, job_id)
        return {"deleted": True, "project_id": project_id, "job_id": job_id}


__all__ = ["CliIngestionMixin"]
