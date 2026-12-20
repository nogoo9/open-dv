"""Project verification, wave lifecycle, and lease management CLI client mixin."""

from __future__ import annotations

from opendv.cli._client_conformance import CliConformanceMixin
from opendv.cli._client_workflows import esc_non_blank, proj_route
from opendv.models import ErrorCode, OpenDVError, ProjectState
from opendv.models.project_spi import (
    LeaseRecord,
    LeaseReleaseResp,
    ProjectVerifyReport,
    WaveDetailResp,
    WaveRecord,
    WaveSealResp,
)


class CliProjectMixin(CliConformanceMixin):
    """Project verification, wave, and lease operations mixed into `CliClient`."""

    def verify_project(self, project_id: str) -> ProjectVerifyReport:
        """Verify SQLite integrity, wave invariants, JCS digests, and attachments."""
        return self._call(
            lambda s: s.verify_project(project_id),
            ProjectVerifyReport,
            "POST",
            proj_route(project_id, "/verify"),
        )

    def list_waves(self, project_id: str) -> list[WaveRecord]:
        """List waves in ascending wave_number order for a project."""
        return self._call_list(
            lambda s: s.list_waves(project_id),
            WaveRecord,
            "GET",
            proj_route(project_id, "/waves"),
        )

    def get_wave_detail(self, project_id: str, wave_id: str) -> WaveDetailResp:
        """Inspect one wave record and its pinned artifact revisions."""
        return self._call(
            lambda s: s.get_wave_detail(project_id, wave_id),
            WaveDetailResp,
            "GET",
            proj_route(project_id, f"/waves/{esc_non_blank(wave_id, 'wave_id')}"),
        )

    def seal_wave(self, project_id: str, *, wave_id: str | None = None) -> WaveSealResp:
        """Seal an active CERTIFIED OPEN wave cleanly."""
        if wave_id is not None:
            esc_non_blank(wave_id, "wave_id")
        if not self.is_remote:
            return self.service().seal_wave(project_id, wave_id=wave_id, actor="human")
        target_wave = wave_id
        if target_wave is None:
            proj = self._call(
                lambda s: s.get_project(project_id),
                ProjectState,
                "GET",
                proj_route(project_id),
            )
            target_wave = proj.open_wave_id or proj.latest_sealed_wave_id
            if target_wave is None:
                raise OpenDVError(
                    f"Project '{project_id}' has no wave to seal.",
                    error_code=ErrorCode.WAVE_SEALED,
                )
        escaped = esc_non_blank(target_wave, "wave_id")
        return WaveSealResp.model_validate(
            self._http("POST", proj_route(project_id, f"/waves/{escaped}/seal")).json()
        )

    def list_leases(self, project_id: str) -> list[LeaseRecord]:
        """List active runtime leases for a project."""
        return self._call_list(
            lambda s: s.list_leases(project_id),
            LeaseRecord,
            "GET",
            proj_route(project_id, "/leases"),
        )

    def force_release_lease(
        self, project_id: str, *, lease_key: str, reason: str = ""
    ) -> LeaseReleaseResp:
        """Force-release a runtime lease and record an audit entry when healthy."""
        return self._call(
            lambda s: s.force_release_lease(
                project_id, lease_key=lease_key, reason=reason, actor="human"
            ),
            LeaseReleaseResp,
            "DELETE",
            proj_route(project_id, f"/leases/{esc_non_blank(lease_key, 'lease_key')}"),
            params={"reason": reason},
        )


__all__ = ["CliProjectMixin"]
