"""Project, wave, lease, verify, artifact, bundle, and concept-memory facade for OpenDVService."""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opendv.models.conformance import MountedEntityContractSpec, MountEmissionMode
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import CanonicalizationError, sha256_jcs
from opendv.models.project import (
    ActorKind,
    BundleManifest,
    ConceptMemorySpec,
    ImportReadinessReport,
    ProjectSettingsPatchReq,
    ProjectSettingsSnapshot,
    ProjectState,
    ProjectSummary,
    RevisionMetadata,
    validate_project_id,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    ArtifactWriteOp,
    LeaseRecord,
    LeaseReleaseResp,
    ProjectChangeSet,
    ProjectVerifyReport,
    ProjectView,
    WaveDetailResp,
    WaveRecord,
    WaveSealResp,
)
from opendv.models.wire_dtos_discovery import (
    ConceptMemoryUpdate,
    ProjectInitReq,
    StarterPackPreview,
    StarterPackSummary,
    WorkspaceSeedSummary,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._project_glossary import get_latest_pinned_glossary, with_glossary_head
from opendv.service.bundles import (
    BundleMode,
    ConflictPolicy,
    export_project_bundle,
    import_project_bundle,
)
from opendv.service.os_platform import anchor_workspace_path, validate_workspace_containment
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.settings_svc import (
    SettingsService,
    _validate_snapshot_governance,
    merge_project_settings_patch,
)
from opendv.service.workflows._conformance_mount_svc import (
    diff_mounted_contracts as _diff_mounted_contracts,
)
from opendv.service.workflows._conformance_mount_svc import (
    list_mounted_contracts as _list_mounted_contracts,
)
from opendv.service.workflows._conformance_mount_svc import (
    mount_conformance_contract as _mount_conformance_contract,
)
from opendv.service.workflows._conformance_mount_svc import (
    upgrade_mounted_contract as _upgrade_mounted_contract,
)
from opendv.service.workflows._project_seeds import (
    discover_workspace_seeds,
    resolve_initial_ontology,
)
from opendv.sources.starter_packs import list_starter_packs, preview_starter_pack

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _clean_project_id(project_id: str) -> str:
    try:
        return validate_project_id(project_id)
    except ValueError as exc:
        raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc


def project_view_to_state(
    view: ProjectView,
    *,
    runtime_store: RuntimeCoordinationStore | None = None,
) -> ProjectState:
    """Project an immutable Layer-2 ProjectView into a Layer-1 ProjectState DTO."""
    has_active_lease = (
        any(
            lease.lease_kind == "active_job_lease"
            for lease in runtime_store.list_active_leases(project_id=view.project_id)
        )
        if runtime_store is not None
        else False
    )
    return ProjectState(
        project_id=view.project_id,
        domain_namespace=view.domain_namespace,
        settings_snapshot=view.settings_snapshot,
        open_wave_id=view.open_wave_id,
        latest_sealed_wave_id=view.latest_sealed_wave_id,
        active_vault_ir_rev_id=view.active_vault_ir_rev_id,
        active_ontology_rev_id=view.active_ontology_rev_id,
        source_count=len(view.sources),
        table_count=sum(src.table_count for src in view.sources),
        has_active_lease=has_active_lease,
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


class _ProjectFacadeMixin:
    """Mixin supplying Step-1, Wave, Lease, Verify, Artifact, and close() methods."""

    workspace_root: Path
    opendv_home: Path
    settings_store: SettingsStore
    settings: SettingsService
    secret_store: KeyringSecretStore
    project_service: ProjectService
    runtime_store: RuntimeCoordinationStore

    def list_projects(self) -> list[ProjectSummary]:
        """List non-tombstoned projects in the workspace."""
        return self.project_service.list_projects()

    def get_project(self, project_id: str) -> ProjectState:
        """Fetch full ProjectState for project_id."""
        clean_pid = _clean_project_id(project_id)
        view = self.project_service.get_project_view(clean_pid)
        return with_glossary_head(
            project_view_to_state(view, runtime_store=self.runtime_store),
            get_latest_pinned_glossary(self.project_service, clean_pid),
        )

    def init_project(
        self,
        req: ProjectInitReq,
        *,
        settings_patch: ProjectSettingsPatchReq | None = None,
    ) -> ProjectState:
        """Create a project from Blank, StarterPack, WorkspaceSeed, or YAML/JSON baseline."""
        ws_data = self.settings_store.load_settings().model_dump(mode="python")
        snapshot = ProjectSettingsSnapshot.model_validate(
            {k: ws_data[k] for k in ProjectSettingsSnapshot.model_fields if k in ws_data}
        ).model_copy(update={"domain_mode": req.domain_mode})
        if settings_patch is not None:
            snapshot = merge_project_settings_patch(snapshot, settings_patch)
        else:
            _validate_snapshot_governance(snapshot)
        ont, init_mode = resolve_initial_ontology(req, self.workspace_root)
        raw_ver = ont.ontology_version.strip().lstrip("v")
        if not _SEMVER_RE.fullmatch(raw_ver):
            raise OpenDVError(
                f"Initial ontology_version '{ont.ontology_version}' must be SemVer (x.y.z).",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        normalized_ont = ont.model_copy(update={"ontology_version": raw_ver})
        ont_payload = normalized_ont.model_dump(mode="json")
        ont_sha = sha256_jcs(ont_payload)
        rev_id = f"rev-ont-v{raw_ver}-{ont_sha[:8]}"
        init_op = ArtifactWriteOp(
            revision_id=rev_id,
            kind=ArtifactKind.ONTOLOGY,
            key="default",
            wave_id="wave-1",
            content_sha256=ont_sha,
            payload=ont_payload,
            metadata=RevisionMetadata(actor="human", reason=f"init:{init_mode}"),
        )
        audit_rec = AuditLogRecord(
            event_type="PROJECT_CREATED",
            actor="human",
            step="step1",
            summary=f"Initialized project '{req.project_id}' ({init_mode}).",
            details={
                "init_mode": init_mode,
                "ontology_version": raw_ver,
                "domain_mode": req.domain_mode,
            },
        )
        view = self.project_service.init_project(
            req.project_id,
            req.domain_namespace,
            snapshot,
            initial_artifacts=[init_op],
            audit_records=[audit_rec],
        )
        return project_view_to_state(view, runtime_store=self.runtime_store)

    def delete_project(self, project_id: str, *, allow_corrupt: bool = False) -> None:
        """Delete project safely under locks and remove its PROVING_SALT secret."""
        clean_pid = _clean_project_id(project_id)
        self.project_service.delete_project(clean_pid, allow_corrupt=allow_corrupt)
        self.secret_store.delete_secret(f"PROVING_SALT_{clean_pid}")

    def list_workspace_seeds(
        self, domain_namespace: str | None = None
    ) -> list[WorkspaceSeedSummary]:
        """Discover domain-scoped ontology seed files under workspace_root."""
        return [
            summary
            for summary, _ in discover_workspace_seeds(
                self.workspace_root, domain_namespace=domain_namespace
            )
        ]

    def list_starter_packs(self) -> list[StarterPackSummary]:
        """Return metadata summaries for all built-in starter packs."""
        return list_starter_packs()

    def preview_starter_pack(self, pack_id: str) -> StarterPackPreview:
        """Return full GraphAOntology preview for pack_id."""
        return preview_starter_pack(pack_id)

    def export_bundle(
        self,
        project_id: str,
        *,
        mode: BundleMode = "core_project_state",
        output_path: Path | str | None = None,
    ) -> tuple[Path, BundleManifest]:
        """Export project_id into a portable .opendv.zip archive."""
        clean_pid = _clean_project_id(project_id)
        if output_path is None:
            suffix = "full_demo" if mode == "full_demo" else "core"
            target_path = self.opendv_home / "exports" / f"{clean_pid}.{suffix}.opendv.zip"
        else:
            target_path = Path(output_path)
        return export_project_bundle(
            self.project_service,
            self.runtime_store,
            clean_pid,
            target_path,
            mode=mode,
        )

    def resolve_bundle_path(self, bundle_path: Path | str) -> Path | str:
        """Anchor relative bundle_path to workspace_root while preserving empty/UNC/drive checks."""
        return anchor_workspace_path(bundle_path, self.workspace_root)

    def import_bundle(
        self,
        bundle_path: Path | str,
        *,
        conflict: ConflictPolicy = "fail",
        trust_workspace: bool = False,
        enforce_workspace_containment: bool = True,
        is_remote_request: bool = False,
        allowed_roots: Sequence[Path | str] | None = None,
    ) -> ImportReadinessReport:
        """Verify and import an .opendv.zip archive via ProjectService."""
        anchored_bundle = self.resolve_bundle_path(bundle_path)
        if enforce_workspace_containment:
            effective_roots = (
                list(allowed_roots)
                if allowed_roots is not None
                else [self.workspace_root, self.opendv_home]
            )
            resolved_bundle = validate_workspace_containment(
                anchored_bundle,
                allowed_roots=effective_roots,
                is_remote_request=is_remote_request,
            )
        else:
            resolved_bundle = Path(anchored_bundle)
        report = import_project_bundle(
            self.project_service,
            self.runtime_store,
            resolved_bundle,
            secret_store=self.secret_store,
            projects_root=self.opendv_home / "projects",
            conflict=conflict,
            trust_workspace=trust_workspace,
        )
        if trust_workspace and self.workspace_root.is_dir():
            self.settings.trust_workspace_path(self.workspace_root)
        return report

    def get_concept_memory(self, project_id: str) -> list[ConceptMemorySpec]:
        """List persisted user concept-memory pin/mute preferences."""
        clean_pid = _clean_project_id(project_id)
        specs: list[ConceptMemorySpec] = []
        cursor: str | None = None
        while True:
            page = self.project_service.list_artifacts(
                clean_pid,
                kind=ArtifactKind.CONCEPT_MEMORY,
                is_active_only=True,
                cursor=cursor,
                limit=200,
                include_payload=True,
            )
            for item in page.items:
                if item.payload is not None:
                    specs.append(ConceptMemorySpec.model_validate(item.payload))
            if page.next_cursor is None:
                return specs
            cursor = page.next_cursor

    def upsert_concept_memory(
        self, project_id: str, req: ConceptMemoryUpdate
    ) -> ConceptMemorySpec:
        """Persist or update a ConceptMemorySpec preference atomically."""
        clean_pid = _clean_project_id(project_id)
        spec = ConceptMemorySpec(
            term=req.term.strip(),
            state=req.state,
            concept_uri=req.concept_uri,
            observed_nonconformity_score=req.observed_nonconformity_score,
            predicted_probability_at_label=req.predicted_probability_at_label,
            calibration_domain_key=req.calibration_domain_key,
        )
        term_hash = sha256_jcs({"term": spec.term.lower()})[:8]
        rev_key = f"MEM-{term_hash}"
        rev_id = f"rev-mem-{term_hash}-{uuid.uuid4().hex[:8]}"
        payload = spec.model_dump(mode="json")

        with self.project_service.project_lock(clean_pid):
            view = self.project_service.get_project_view(clean_pid)
            prior_rev_id: str | None = None
            try:
                prior = self.project_service.get_artifact(
                    clean_pid,
                    kind=ArtifactKind.CONCEPT_MEMORY,
                    key=rev_key,
                    include_payload=False,
                )
                prior_rev_id = prior.revision_id
            except OpenDVError as exc:
                if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                    raise
            op = ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.CONCEPT_MEMORY,
                key=rev_key,
                parent_rev_id=prior_rev_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=RevisionMetadata(actor="human", reason=f"concept_memory:{spec.state}"),
            )
            self.project_service.commit_changeset(
                ProjectChangeSet(
                    project_id=clean_pid,
                    required_lease_epoch=view.lease_fence_epoch,
                    artifact_writes=[op],
                    expected_revisions={f"{ArtifactKind.CONCEPT_MEMORY}:{rev_key}": prior_rev_id},
                )
            )
        return spec

    def list_waves(self, project_id: str) -> list[WaveRecord]:
        """List all WaveRecord entries for project_id."""
        return self.project_service.list_waves(project_id)

    def get_wave_detail(self, project_id: str, wave_id: str) -> WaveDetailResp:
        """Return WaveRecord and pinned revisions for wave_id."""
        return self.project_service.get_wave_detail(project_id, wave_id)

    def seal_wave(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        actor: ActorKind = "human",
    ) -> WaveSealResp:
        """Verify CERTIFIED status & undrifted InputProvenance and seal wave."""
        return self.project_service.seal_wave(project_id, wave_id=wave_id, actor=actor)

    def list_leases(self, project_id: str) -> list[LeaseRecord]:
        """List active leases for project_id directly from RuntimeCoordinationStore."""
        return self.project_service.list_leases(project_id)

    def force_release_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        reason: str = "",
        actor: ActorKind = "human",
    ) -> LeaseReleaseResp:
        """Force-release a lease, bump epoch if job lease, and record audit log."""
        return self.project_service.force_release_lease(
            project_id, lease_key=lease_key, actor=actor, reason=reason
        )

    def verify_project(self, project_id: str) -> ProjectVerifyReport:
        """Verify SQLite integrity, JCS digests, attachments, and wave invariants."""
        return self.project_service.verify_project(project_id)

    def list_artifacts(
        self,
        project_id: str,
        *,
        kind: ArtifactKind | None = None,
        wave_id: str | None = None,
        is_active_only: bool = False,
        cursor: str | None = None,
        limit: int = 50,
        include_payload: bool = False,
    ) -> ArtifactPage:
        """Query cursor-paginated ArtifactEnvelope rows."""
        return self.project_service.list_artifacts(
            project_id,
            kind=kind,
            wave_id=wave_id,
            is_active_only=is_active_only,
            cursor=cursor,
            limit=limit,
            include_payload=include_payload,
        )

    def get_artifact(
        self,
        project_id: str,
        *,
        revision_id: str | None = None,
        kind: ArtifactKind | None = None,
        key: str | None = None,
    ) -> ArtifactEnvelope:
        """Fetch an ArtifactEnvelope by revision_id or active (kind, key)."""
        return self.project_service.get_artifact(
            project_id, revision_id=revision_id, kind=kind, key=key
        )

    def put_artifact(
        self,
        project_id: str,
        *,
        kind: ArtifactKind,
        key: str,
        payload: dict[str, Any],
        wave_id: str | None = None,
        actor: ActorKind = "human",
        reason: str = "",
    ) -> ArtifactEnvelope:
        """Commit a JSON artifact revision (steward_full raw artifact write)."""
        clean_pid = _clean_project_id(project_id)
        if not key.strip():
            raise OpenDVError(
                "Artifact key must not be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        try:
            parsed_kind = ArtifactKind(str(kind))
        except ValueError as exc:
            raise OpenDVError(
                f"Unknown artifact kind '{kind}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"artifact_kind": str(kind)},
            ) from exc
        policy = ARTIFACT_KIND_POLICIES[parsed_kind]
        if policy.is_binary:
            raise OpenDVError(
                f"Binary artifact kind '{parsed_kind}' cannot be written via put_artifact.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"artifact_kind": str(parsed_kind)},
            )
        try:
            content_sha = sha256_jcs(payload)
        except CanonicalizationError as exc:
            raise OpenDVError(
                f"Artifact payload is not JCS-canonicalizable: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

        rev_id = f"art-{uuid.uuid4().hex[:12]}"
        with self.project_service.project_lock(clean_pid):
            view = self.project_service.get_project_view(clean_pid)
            eff_wave_id = (
                wave_id
                if wave_id is not None
                else (view.open_wave_id if policy.sealed_wave_policy == "freeze" else None)
            )
            prior_rev_id: str | None = None
            expected_revisions: dict[str, str | None] = {}
            if policy.mutability != "append_only":
                try:
                    prior = self.project_service.get_artifact(
                        clean_pid, kind=parsed_kind, key=key, include_payload=False
                    )
                    prior_rev_id = prior.revision_id
                except OpenDVError as exc:
                    if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                        raise
                expected_revisions[f"{parsed_kind}:{key}"] = prior_rev_id
            op = ArtifactWriteOp(
                revision_id=rev_id,
                kind=parsed_kind,
                key=key,
                wave_id=eff_wave_id,
                parent_rev_id=prior_rev_id,
                content_sha256=content_sha,
                payload=payload,
                metadata=RevisionMetadata(actor=actor, reason=reason or "artifact_put"),
                deactivate_prior_active=policy.mutability != "append_only",
            )
            self.project_service.commit_changeset(
                ProjectChangeSet(
                    project_id=clean_pid,
                    required_lease_epoch=view.lease_fence_epoch,
                    artifact_writes=[op],
                    expected_revisions=expected_revisions,
                )
            )
        return self.project_service.get_artifact(clean_pid, revision_id=rev_id)

    def mount_conformance_contract(
        self,
        project_id: str,
        *,
        role: MountEmissionMode,
        contract_file: Path | str | None = None,
        from_bundle: Path | str | None = None,
        entity_name: str | None = None,
        wave_id: str | None = None,
        is_remote_request: bool = False,
    ) -> list[MountedEntityContractSpec]:
        """Copy-on-pin a PublishedDomainContract JSON or .opendv.zip into project.sqlite."""
        return _mount_conformance_contract(
            self.project_service,
            _clean_project_id(project_id),
            role=role,
            contract_file=contract_file,
            from_bundle=from_bundle,
            entity_name=entity_name,
            wave_id=wave_id,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def list_mounted_contracts(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        registry_path: Path | str | None = None,
        is_remote_request: bool = False,
    ) -> list[dict[str, Any]]:
        """List mounted contracts with UPSTREAM_WAVE_AVAILABLE advisories."""
        return _list_mounted_contracts(
            self.project_service,
            _clean_project_id(project_id),
            wave_id=wave_id,
            registry_path=registry_path,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def diff_mounted_contracts(
        self,
        project_id: str,
        *,
        contract_file: Path | str | None = None,
        from_bundle: Path | str | None = None,
        registry_path: Path | str | None = None,
        entity_name: str | None = None,
        wave_id: str | None = None,
        is_remote_request: bool = False,
    ) -> list[dict[str, Any]]:
        """Diff mounted contracts against a contract file, bundle, registry, or snapshot."""
        return _diff_mounted_contracts(
            self.project_service,
            _clean_project_id(project_id),
            contract_file=contract_file,
            from_bundle=from_bundle,
            registry_path=registry_path,
            entity_name=entity_name,
            wave_id=wave_id,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def upgrade_mounted_contract(
        self,
        project_id: str,
        *,
        entity_name: str | None = None,
        contract_file: Path | str | None = None,
        from_bundle: Path | str | None = None,
        registry_path: Path | str | None = None,
        wave_id: str | None = None,
        is_remote_request: bool = False,
    ) -> list[MountedEntityContractSpec]:
        """Upgrade pinned mounted contracts while enforcing epoch monotonicity."""
        return _upgrade_mounted_contract(
            self.project_service,
            _clean_project_id(project_id),
            entity_name=entity_name,
            contract_file=contract_file,
            from_bundle=from_bundle,
            registry_path=registry_path,
            wave_id=wave_id,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def close(self) -> None:
        """Close underlying ProjectService stores."""
        self.project_service.close()


__all__ = ["_ProjectFacadeMixin", "project_view_to_state"]
