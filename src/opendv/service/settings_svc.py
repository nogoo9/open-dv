"""Standalone workspace settings, project snapshot, secret, and MCP registry component."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.modeling.prompts import validate_business_context_hints
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.policy import VALID_V6B_RULE_IDS
from opendv.models.project import (
    ProjectSettingsPatchReq,
    ProjectSettingsSnapshot,
    ProjectState,
    RevisionMetadata,
    TrustedWorkspaceSpec,
    WorkspaceSettings,
    compute_workspace_agents_sha256,
    validate_project_id,
)
from opendv.models.project_spi import ArtifactWriteOp, ProjectChangeSet, ProjectHeadUpdate
from opendv.models.sources import ExternalMcpServerSpec
from opendv.models.wire_dtos_discovery import SecretSummary
from opendv.project.core._leases import canonical_lease_key, lease_to_problem_context
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._project_glossary import (
    build_pinned_glossary_write,
    get_latest_pinned_glossary,
    list_pinned_glossary_envelopes,
    next_pinned_glossary_key,
    with_glossary_head,
)
from opendv.service._remediation import build_remediation
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore


def _validate_workspace_path_input(path: Path | str) -> str:
    raw = os.fspath(path)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise OpenDVError(
            "Workspace path must not contain control characters.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    cleaned = raw.strip()
    if not cleaned:
        raise OpenDVError(
            "Workspace path must not be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if cleaned.replace("\\", "/").startswith("//"):
        raise OpenDVError(
            f"UNC or device workspace paths are forbidden: '{cleaned}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return cleaned


def _normalize_local_workspace_path(path: Path | str) -> str:
    raw = os.fspath(path).strip()
    if raw.replace("\\", "/").startswith("//"):
        return os.path.normcase(raw)
    expanded = os.path.expanduser(raw)
    try:
        return os.path.normcase(os.path.realpath(expanded))
    except OSError:
        return os.path.normcase(expanded)


class SettingsService:
    """Layer-4 component managing workspace/project settings, secrets, MCP, and workspace trust."""

    def __init__(
        self,
        workspace_root: Path | str,
        settings_store: SettingsStore,
        secret_store: KeyringSecretStore,
        project_service: ProjectService | None = None,
        *,
        runtime_store: RuntimeCoordinationStore | None = None,
        on_secret_changed: Callable[[str], None] | None = None,
        on_secret_policy_changed: Callable[[], None] | None = None,
        on_stage1_concurrency_changed: Callable[[int], None] | None = None,
        on_auto_approve_ocr_enabled: Callable[[str], None] | None = None,
    ) -> None:
        self.workspace_root: Path = Path(workspace_root).resolve()
        self.settings_store = settings_store
        self.secret_store = secret_store
        self.project_service = project_service
        self.runtime_store = runtime_store
        self._on_secret_changed = on_secret_changed
        self._on_secret_policy_changed = on_secret_policy_changed
        self._on_stage1_concurrency_changed = on_stage1_concurrency_changed
        self._on_auto_approve_ocr_enabled = on_auto_approve_ocr_enabled

    def get_settings(self) -> WorkspaceSettings:
        """Load non-secret WorkspaceSettings."""
        return self.settings_store.load_settings()

    def update_settings(self, settings: WorkspaceSettings) -> WorkspaceSettings:
        """Persist validated WorkspaceSettings without secret literals."""
        _validate_policy_and_v6b_rules(
            cegar_policy=settings.cegar_policy,
            v7_critic_tier=settings.v7_critic_tier,
            disabled_v6b_blocks=settings.modeling_preferences.disabled_v6b_blocks,
        )
        prior, saved = self.settings_store.update_settings(lambda _prior: settings)
        if (
            prior.secret_precedence != saved.secret_precedence
            or prior.secret_backend != saved.secret_backend
        ) and self._on_secret_policy_changed is not None:
            self._on_secret_policy_changed()
        if (
            prior.stage1_max_concurrency != saved.stage1_max_concurrency
            and self._on_stage1_concurrency_changed is not None
        ):
            self._on_stage1_concurrency_changed(saved.stage1_max_concurrency)
        return saved

    def list_secrets(
        self, keys: Sequence[str] = (), *, include_stored: bool = True
    ) -> list[SecretSummary]:
        """List masked presence summaries for stored/known secret keys."""
        return self.secret_store.list_secret_summaries(keys, include_stored=include_stored)

    def set_secret(self, key: str, value: str) -> SecretSummary:
        """Write a user-global secret to OS keyring or user_state_file."""
        summary = self.secret_store.set_secret(key, value)
        if self._on_secret_changed is not None:
            self._on_secret_changed(summary.key)
        return summary

    def delete_secret(self, key: str) -> None:
        """Remove a secret from user-global storage."""
        self.secret_store.delete_secret(key)
        if self._on_secret_changed is not None:
            self._on_secret_changed(key)

    def list_mcp_servers(self) -> list[ExternalMcpServerSpec]:
        """List registered external MCP servers."""
        return self.settings_store.load_mcp_servers()

    def save_mcp_servers(
        self, servers: Sequence[ExternalMcpServerSpec]
    ) -> list[ExternalMcpServerSpec]:
        """Replace registered external MCP server catalog atomically."""
        self.settings_store.save_mcp_servers(servers)
        return self.settings_store.load_mcp_servers()

    def upsert_mcp_server(self, spec: ExternalMcpServerSpec) -> ExternalMcpServerSpec:
        """Insert or update a single ExternalMcpServerSpec by server_id."""
        existing = [
            s for s in self.settings_store.load_mcp_servers() if s.server_id != spec.server_id
        ]
        existing.append(spec)
        self.settings_store.save_mcp_servers(existing)
        return spec

    def delete_mcp_server(self, server_id: str) -> None:
        """Delete a registered external MCP server by server_id."""
        if not server_id.strip():
            raise OpenDVError(
                "server_id must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        servers = self.settings_store.load_mcp_servers()
        remaining = [s for s in servers if s.server_id != server_id]
        if len(remaining) == len(servers):
            raise OpenDVError(
                f"External MCP server '{server_id}' not found.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        self.settings_store.save_mcp_servers(remaining)

    def trust_workspace_path(self, path: Path | str | None = None) -> WorkspaceSettings:
        """Record the SHA-256 digest of workspace .opendv/agents/*/SKILL.md overrides."""
        cleaned = _validate_workspace_path_input(path if path is not None else self.workspace_root)
        ws = Path(cleaned).expanduser().resolve()
        if not ws.is_dir():
            raise OpenDVError(
                f"Workspace directory '{ws}' does not exist.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        digest = compute_workspace_agents_sha256(ws) or ""
        norm_target = _normalize_local_workspace_path(ws)
        now_iso = datetime.now(tz=UTC).isoformat()

        def _mut(settings: WorkspaceSettings) -> WorkspaceSettings:
            kept = [
                spec
                for spec in settings.trusted_workspaces
                if _normalize_local_workspace_path(spec.workspace_root) != norm_target
            ]
            kept.append(
                TrustedWorkspaceSpec(
                    workspace_root=str(ws),
                    agent_pack_sha256=digest,
                    trusted_at=now_iso,
                )
            )
            return settings.model_copy(update={"trusted_workspaces": kept})

        _, saved = self.settings_store.update_settings(_mut)
        return saved

    def revoke_trusted_workspace(self, path: Path | str) -> WorkspaceSettings:
        """Remove a trusted workspace entry matching exact or normalized local path."""
        cleaned = _validate_workspace_path_input(path)
        norm_target = _normalize_local_workspace_path(cleaned)

        def _mut(settings: WorkspaceSettings) -> WorkspaceSettings:
            kept = [
                spec
                for spec in settings.trusted_workspaces
                if spec.workspace_root != cleaned
                and _normalize_local_workspace_path(spec.workspace_root) != norm_target
            ]
            if len(kept) == len(settings.trusted_workspaces):
                raise OpenDVError(
                    f"Workspace '{cleaned}' is not registered in trusted_workspaces.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            return settings.model_copy(update={"trusted_workspaces": kept})

        _, saved = self.settings_store.update_settings(_mut)
        return saved

    def update_project_settings(
        self,
        project_id: str,
        patch: ProjectSettingsPatchReq | ProjectSettingsSnapshot,
    ) -> ProjectState:
        """Atomically patch or replace ProjectSettingsSnapshot under active-lease guard."""
        prev_auto_approve = False
        if self.project_service is not None:
            prev_auto_approve = self.project_service.get_project_view(
                validate_project_id(project_id)
            ).settings_snapshot.auto_approve_ocr
        updated = apply_project_settings_update(
            self.project_service,
            project_id,
            patch,
            require_no_active_lease=True,
            runtime_store=self.runtime_store,
        )
        if (
            not prev_auto_approve
            and updated.settings_snapshot.auto_approve_ocr
            and self._on_auto_approve_ocr_enabled is not None
        ):
            self._on_auto_approve_ocr_enabled(updated.project_id)
        return updated


def _validate_policy_and_v6b_rules(
    *,
    cegar_policy: str,
    v7_critic_tier: str,
    disabled_v6b_blocks: Sequence[str],
) -> None:
    if cegar_policy == "strict" and v7_critic_tier != "FRONTIER_CRITIC":
        raise OpenDVError(
            "v7_critic_tier must be FRONTIER_CRITIC when cegar_policy is strict.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    invalid_rules = [r for r in disabled_v6b_blocks if r not in VALID_V6B_RULE_IDS]
    if invalid_rules:
        raise OpenDVError(
            f"Invalid disabled_v6b_blocks rule ID(s): {invalid_rules}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if cegar_policy == "strict" and disabled_v6b_blocks:
        raise OpenDVError(
            "disabled_v6b_blocks must be empty under strict CEGAR policy.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )


def _validate_snapshot_governance(snap: ProjectSettingsSnapshot) -> None:
    _validate_policy_and_v6b_rules(
        cegar_policy=snap.cegar_policy,
        v7_critic_tier=snap.v7_critic_tier,
        disabled_v6b_blocks=snap.modeling_preferences.disabled_v6b_blocks,
    )
    try:
        validate_business_context_hints(snap.business_context_hints)
    except OpenDVError as exc:
        raise OpenDVError(
            exc.message,
            error_code=exc.error_code,
            context=exc.context,
            remediation=build_remediation(exc.error_code),
        ) from exc


def merge_project_settings_patch(
    snap: ProjectSettingsSnapshot,
    patch: ProjectSettingsPatchReq | ProjectSettingsSnapshot,
) -> ProjectSettingsSnapshot:
    """Merge a patch or replacement snapshot onto snap and enforce governance checks."""
    if isinstance(patch, ProjectSettingsSnapshot):
        updated: ProjectSettingsSnapshot = patch
    else:
        data: dict[str, Any] = snap.model_dump(mode="python")
        patch_data = patch.model_dump(mode="python", exclude_unset=True)
        if "model_overrides" in patch.model_fields_set:
            ovr_patch = patch_data.pop("model_overrides")
            if ovr_patch is None:
                data["model_overrides"] = {}
            else:
                merged_ovr = dict(data.get("model_overrides") or {})
                for k, v in ovr_patch.items():
                    if v is None:
                        merged_ovr.pop(k, None)
                    else:
                        merged_ovr[k] = v
                data["model_overrides"] = merged_ovr
        data.update(patch_data)
        if (
            data.get("cegar_policy") == "strict"
            and "v7_critic_tier" not in patch.model_fields_set
        ):
            data["v7_critic_tier"] = "FRONTIER_CRITIC"
        try:
            updated = ProjectSettingsSnapshot.model_validate(data)
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid project settings patch: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
    _validate_snapshot_governance(updated)
    return updated


def apply_project_settings_update(
    project_service: ProjectService | None,
    project_id: str,
    patch: ProjectSettingsPatchReq | ProjectSettingsSnapshot,
    *,
    require_no_active_lease: bool = True,
    runtime_store: RuntimeCoordinationStore | None = None,
) -> ProjectState:
    """Atomically patch or replace ProjectSettingsSnapshot with governance checks & audit log."""
    if project_service is None:
        raise OpenDVError(
            "ProjectService is required for project settings updates.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        )
    try:
        clean_pid = validate_project_id(project_id)
    except ValueError as exc:
        raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc
    pending_glossary: tuple[str, str, str | None, int, bool] | None = None
    effective_patch: ProjectSettingsPatchReq | ProjectSettingsSnapshot | None = patch
    if isinstance(patch, ProjectSettingsPatchReq):
        if "glossary_yaml" in patch.model_fields_set:
            if patch.glossary_yaml is not None:
                loaded = load_glossary(glossary_text=patch.glossary_yaml)
                label = (
                    patch.glossary_label.strip()
                    if patch.glossary_label and patch.glossary_label.strip()
                    else None
                )
                pending_glossary = (
                    patch.glossary_yaml,
                    loaded.sha256,
                    label,
                    len(loaded.document.terms),
                    True,
                )
            else:
                pending_glossary = ("", "", None, 0, False)
        snapshot_fields = patch.model_dump(mode="python", exclude_unset=True)
        snapshot_fields.pop("glossary_yaml", None)
        snapshot_fields.pop("glossary_label", None)
        effective_patch = (
            ProjectSettingsPatchReq.model_validate(snapshot_fields) if snapshot_fields else None
        )

    with project_service.project_lock(clean_pid):
        if require_no_active_lease and runtime_store is not None:
            active_key = canonical_lease_key(clean_pid, "active_job_lease", None)
            active_job = next(
                (
                    lease
                    for lease in runtime_store.list_active_leases(project_id=clean_pid)
                    if lease.lease_key == active_key
                ),
                None,
            )
            if active_job is not None:
                raise OpenDVError(
                    f"Project '{clean_pid}' has active lease '{active_job.lease_key}' "
                    f"(holder='{active_job.holder_run_id}').",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                    context=lease_to_problem_context(active_job, reason="lease_active"),
                )
        view = project_service.get_project_view(clean_pid)
        snap = (
            view.settings_snapshot
            if effective_patch is None
            else merge_project_settings_patch(view.settings_snapshot, effective_patch)
        )
        audit_rec = AuditLogRecord(
            event_type="PROJECT_SETTINGS_UPDATED",
            actor="human",
            step="step1",
            summary=f"Updated settings for project '{clean_pid}'.",
            details={
                "cegar_policy": snap.cegar_policy,
                "v7_critic_tier": snap.v7_critic_tier,
                "real_row_proving": snap.real_row_proving,
                "proving_sample_rows": snap.proving_sample_rows,
            },
        )
        glossary_writes: list[ArtifactWriteOp] = []
        if pending_glossary is not None:
            yaml_txt, gloss_sha, gloss_label, term_cnt, is_active = pending_glossary
            envs = list_pinned_glossary_envelopes(project_service, clean_pid)
            next_key, parent_rev_id, parent_sha = next_pinned_glossary_key(envs)
            pin_rev = PinnedGlossaryRevision(
                rev_key=next_key,
                glossary_sha256=gloss_sha,
                parent_sha256=parent_sha,
                approved_by="human",
                approved_at_utc=datetime.now(tz=UTC).isoformat(),
                provenance="local_steward_pinned",
                yaml_text=yaml_txt,
                term_count=term_cnt,
                label=gloss_label,
                active=is_active,
            )
            glossary_writes.append(
                build_pinned_glossary_write(
                    pin_rev,
                    parent_rev_id=parent_rev_id,
                    metadata=RevisionMetadata(
                        actor="human",
                        reason="project_glossary:set" if is_active else "project_glossary:clear",
                        base_revision_id=parent_rev_id,
                    ),
                )
            )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=clean_pid,
                required_lease_epoch=view.lease_fence_epoch,
                project_updates=ProjectHeadUpdate(settings_snapshot=snap),
                artifact_writes=glossary_writes,
            ),
            audit_records=[audit_rec],
        )
        refreshed = project_service.get_project_view(clean_pid)
        glossary_now = get_latest_pinned_glossary(project_service, clean_pid)
    from opendv.service._project_facade import project_view_to_state

    return with_glossary_head(
        project_view_to_state(refreshed, runtime_store=runtime_store), glossary_now
    )


__all__ = [
    "SettingsService",
    "apply_project_settings_update",
    "merge_project_settings_patch",
]
