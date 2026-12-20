"""Synchronous harness resolution, modeling adapters, and bounded lease TTL/claim helpers."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from opendv.agents import (
    AgentHarnessPort,
    AgentTurnRequest,
    SdkHarnessRunner,
    SubprocessHarnessRunner,
    SubprocessStreamFn,
    is_claude_bedrock_env,
    load_agent_pack_with_config,
    resolve_cli_binary,
)
from opendv.agents.pack_loader import load_modeling_guide
from opendv.modeling.ports import (
    LoadedModelingPack,
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingScoutDispatcher,
    ModelingTurnRequest,
    ModelingTurnResult,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.policy import HarnessBudget
from opendv.models.project import (
    HarnessProvider,
    ProjectSettingsSnapshot,
    TrustedWorkspaceSpec,
    WorkspaceSettings,
)
from opendv.models.project_spi import LeaseRecord
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.project.core.service import ProjectService
from opendv.service._remediation import build_remediation
from opendv.service._secret_manifest import SecretSource
from opendv.service.readiness import (
    CredentialSource,
    HarnessReadinessService,
    ReadinessRecordingHarness,
)
from opendv.service.secrets import KeyringSecretStore


def active_job_lease_key(project_id: str) -> str:
    """Return canonical active_job_lease key for a project."""
    return f"active_job_lease:{project_id}"


def duckdb_write_lease_key(project_id: str, target_id: str) -> str:
    """Return canonical single-writer DuckDB lease key."""
    return f"duckdb_write:{project_id}:{target_id}"


def stage1_lease_guard(
    stage1_queue: Any,
    project_id: str,
) -> Callable[[], None] | None:
    """Build a Layer-2 pre_claim_guard rejecting lease claims while Stage 1 jobs run."""
    if stage1_queue is None:
        return None
    return lambda: stage1_queue.assert_no_active_jobs(project_id)


def acquire_project_job_lease(
    project_service: ProjectService,
    project_id: str,
    run_id: str,
    *,
    ttl_seconds: int = 120,
    harness_provider: str | None = None,
    step: str | None = None,
    pre_claim_guard: Callable[[], None] | None = None,
) -> LeaseRecord:
    """Claim active_job_lease:<project_id>, raising PROJECT_JOB_ACTIVE if already held."""
    return project_service.claim_job_lease(
        project_id,
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id=run_id,
        ttl_seconds=ttl_seconds,
        harness_provider=harness_provider,
        step=step,
        pre_claim_guard=pre_claim_guard,
    )


def release_project_job_lease(
    project_service: ProjectService,
    project_id: str,
    run_id: str,
) -> None:
    """Release active_job_lease:<project_id> held by run_id."""
    project_service.release_job_lease(
        project_id,
        lease_key=active_job_lease_key(project_id),
        holder_run_id=run_id,
    )


def compute_job_lease_ttl(max_turns: int | None, timeout_seconds: int | None) -> int:
    """Compute bounded job lease TTL in seconds covering max_turns + V7/V8/scouts."""
    turns = max(1, max_turns or 1)
    per_turn = max(1, timeout_seconds or 300)
    return min(86_400, max(120, (turns + 4) * per_turn + 60))


def coalesce_snapshot_budget(
    base: HarnessBudget, snap: ProjectSettingsSnapshot
) -> HarnessBudget:
    """Override base HarnessBudget fields with any non-None ProjectSettingsSnapshot limits."""
    return HarnessBudget(
        max_turns=snap.max_turns if snap.max_turns is not None else base.max_turns,
        max_tokens=snap.max_tokens if snap.max_tokens is not None else base.max_tokens,
        timeout_seconds=(
            snap.timeout_seconds if snap.timeout_seconds is not None else base.timeout_seconds
        ),
    )


def coalesce_prior_state_budget(
    base: HarnessBudget, prior: RunStateResp | None
) -> HarnessBudget:
    """Coalesce prior RunStateResp effective budget limits onto base HarnessBudget."""
    if prior is None:
        return base
    return HarnessBudget(
        max_turns=prior.effective_max_turns or base.max_turns,
        max_tokens=prior.effective_max_tokens or base.max_tokens,
        timeout_seconds=prior.effective_timeout_seconds or base.timeout_seconds,
    )


def _cred_source(src: SecretSource) -> CredentialSource:
    if src in ("keyring", "user_state_file"):
        return "store"
    if src == "env":
        return "os_env"
    return "none"


def _statuses_or_none(
    readiness_service: HarnessReadinessService | None,
) -> dict[HarnessProvider, str] | None:
    return readiness_service.get_provider_statuses() if readiness_service is not None else None


def resolve_harness(
    settings: WorkspaceSettings | ProjectSettingsSnapshot,
    secret_store: KeyringSecretStore,
    *,
    injected_harness: AgentHarnessPort | None = None,
    model_overrides: Mapping[str, str] | None = None,
    stream_fn: SubprocessStreamFn | None = None,
    readiness_service: HarnessReadinessService | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    find_spec_fn: Callable[[str], object | None] | None = None,
) -> AgentHarnessPort:
    """Resolve AgentHarnessPort synchronously and optionally wrap with ReadinessRecordingHarness."""
    if injected_harness is not None:
        return injected_harness

    base_ovr = getattr(settings, "model_overrides", None)
    merged_ovr: dict[str, str] = dict(base_ovr) if isinstance(base_ovr, Mapping) else {}
    if model_overrides:
        merged_ovr.update(model_overrides)

    parent_env = secret_store.effective_env()
    eff_which = (
        which_fn
        if which_fn is not None
        else (readiness_service.which_fn if readiness_service is not None else None)
    )
    eff_find_spec = (
        find_spec_fn
        if find_spec_fn is not None
        else (
            readiness_service.find_spec_fn
            if readiness_service is not None and readiness_service.find_spec_fn is not None
            else importlib.util.find_spec
        )
    )

    provider = settings.harness_provider
    runner: AgentHarnessPort
    cred_src: CredentialSource

    if provider in ("agy", "claude-cli"):
        try:
            resolved_bin = resolve_cli_binary(provider, env=parent_env, which_fn=eff_which)
        except OpenDVError as exc:
            remediation = exc.remediation or build_remediation(
                ErrorCode.DRIVER_MISSING,
                provider=provider,
                provider_statuses=_statuses_or_none(readiness_service),
                credential_source="none",
            )
            raise OpenDVError(
                exc.detail,
                error_code=exc.error_code,
                remediation=remediation,
            ) from exc

        if provider == "claude-cli":
            if is_claude_bedrock_env(parent_env):
                cli_api_key = None
                cred_src = "os_env"
            else:
                cli_api_key, ant_src = secret_store.get_secret_with_source(
                    "ANTHROPIC_API_KEY",
                    project_precedence=settings.secret_precedence,
                )
                cred_src = _cred_source(ant_src) if cli_api_key is not None else "cli_login"
        else:
            cli_api_key = None
            cred_src = "cli_login"

        runner = SubprocessHarnessRunner(
            provider=provider,
            binary_path=resolved_bin,
            api_key=cli_api_key,
            model_overrides=merged_ovr,
            env=parent_env,
            stream_fn=stream_fn,
            which_fn=eff_which,
        )
    elif provider == "claude":
        if eff_find_spec("anthropic") is None:
            raise OpenDVError(
                "Optional SDK package 'anthropic' for provider 'claude' is not installed.",
                error_code=ErrorCode.DRIVER_MISSING,
                remediation=build_remediation(
                    ErrorCode.DRIVER_MISSING,
                    provider="claude",
                    provider_statuses=_statuses_or_none(readiness_service),
                    credential_source="none",
                ),
            )
        api_key, src = secret_store.get_secret_with_source(
            "ANTHROPIC_API_KEY",
            project_precedence=settings.secret_precedence,
        )
        cred_src = _cred_source(src)
        if not api_key:
            raise OpenDVError(
                "Provider 'claude' requires ANTHROPIC_API_KEY in secret store or environment.",
                error_code=ErrorCode.AGENT_NOT_CONFIGURED,
                remediation=build_remediation(
                    ErrorCode.AGENT_NOT_CONFIGURED,
                    provider="claude",
                    provider_statuses=_statuses_or_none(readiness_service),
                    credential_source=cred_src,
                ),
            )
        runner = SdkHarnessRunner(
            provider="claude",
            api_key=api_key,
            env=parent_env,
            model_overrides=merged_ovr,
        )
    elif provider == "gemini":
        if eff_find_spec("google") is None or eff_find_spec("google.genai") is None:
            raise OpenDVError(
                "Optional SDK package 'google-genai' for provider 'gemini' is not installed.",
                error_code=ErrorCode.DRIVER_MISSING,
                remediation=build_remediation(
                    ErrorCode.DRIVER_MISSING,
                    provider="gemini",
                    provider_statuses=_statuses_or_none(readiness_service),
                    credential_source="none",
                ),
            )
        api_key, src = secret_store.resolve_gemini_api_key_with_source(
            project_precedence=settings.secret_precedence,
        )
        cred_src = _cred_source(src)
        if not api_key:
            raise OpenDVError(
                "Provider 'gemini' requires GEMINI_API_KEY or GOOGLE_API_KEY.",
                error_code=ErrorCode.AGENT_NOT_CONFIGURED,
                remediation=build_remediation(
                    ErrorCode.AGENT_NOT_CONFIGURED,
                    provider="gemini",
                    provider_statuses=_statuses_or_none(readiness_service),
                    credential_source=cred_src,
                ),
            )
        runner = SdkHarnessRunner(
            provider="gemini",
            api_key=api_key,
            env=parent_env,
            model_overrides=merged_ovr,
        )
    else:
        raise OpenDVError(
            f"Unsupported harness provider '{provider}'.",
            error_code=ErrorCode.AGENT_NOT_CONFIGURED,
        )

    if readiness_service is not None:
        return ReadinessRecordingHarness(
            runner,
            readiness_service=readiness_service,
            credential_source=cred_src,
            record_to_disk=readiness_service.should_record_to_disk(
                project_precedence=settings.secret_precedence
            ),
        )
    return runner


def resolve_secondary_critic_harness(
    settings: WorkspaceSettings | ProjectSettingsSnapshot,
    secret_store: KeyringSecretStore,
    *,
    injected_harness: AgentHarnessPort | None = None,
    injected_secondary_harness: AgentHarnessPort | None = None,
    model_overrides: Mapping[str, str] | None = None,
    stream_fn: SubprocessStreamFn | None = None,
    readiness_service: HarnessReadinessService | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    find_spec_fn: Callable[[str], object | None] | None = None,
) -> AgentHarnessPort | None:
    """Resolve optional orthogonal critic harness for V7/V8 cross-provider pairing."""
    mode = settings.modeling_preferences.cross_provider_critics
    if mode == "disabled":
        return None

    def _family(p: HarnessProvider | str) -> str:
        norm = str(p).strip().lower()
        if norm in ("agy", "gemini"):
            return "gemini"
        if norm in ("claude", "claude-cli"):
            return "claude"
        return norm

    primary: HarnessProvider | str = (
        injected_harness.provider_name
        if injected_harness is not None
        else settings.harness_provider
    )

    if injected_secondary_harness is not None:
        if mode == "required" and _family(primary) == _family(
            injected_secondary_harness.provider_name
        ):
            raise OpenDVError(
                "cross_provider_critics='required' requires an orthogonal critic provider family.",
                error_code=ErrorCode.AGENT_NOT_CONFIGURED,
            )
        return injected_secondary_harness

    if injected_harness is not None:
        if mode == "required":
            raise OpenDVError(
                "cross_provider_critics='required' requires a secondary critic harness "
                "when using an injected harness.",
                error_code=ErrorCode.AGENT_NOT_CONFIGURED,
            )
        return None

    pair_candidates: dict[str, tuple[HarnessProvider, ...]] = {
        "gemini": ("claude", "claude-cli"),
        "claude": ("gemini", "agy"),
    }
    candidates = pair_candidates.get(_family(primary), ())
    statuses = _statuses_or_none(readiness_service)
    parent_env = secret_store.effective_env()
    for cand in candidates:
        if statuses is not None and statuses.get(cand) in ("MISSING_PREREQ", "AUTH_FAILED"):
            continue
        if mode == "auto" and cand in ("claude-cli", "agy"):
            verified = statuses is not None and statuses.get(cand) == "VERIFIED"
            if cand == "claude-cli":
                ant_key, ant_src = secret_store.get_secret_with_source(
                    "ANTHROPIC_API_KEY", project_precedence=settings.secret_precedence
                )
                explicit = bool(
                    (ant_key and _cred_source(ant_src) == "os_env")
                    or is_claude_bedrock_env(parent_env)
                    or (parent_env.get("OPENDV_CLAUDE_CLI_BIN") or "").strip()
                )
            else:
                explicit = bool((parent_env.get("OPENDV_AGY_CLI_BIN") or "").strip())
            if not (verified or explicit):
                continue
        # Clear primary-family model overrides when instantiating an orthogonal critic provider.
        cand_settings = settings.model_copy(
            update={"harness_provider": cand, "model_overrides": {}}
        )
        try:
            return resolve_harness(
                cand_settings,
                secret_store,
                model_overrides=None,
                stream_fn=stream_fn,
                readiness_service=readiness_service,
                which_fn=which_fn,
                find_spec_fn=find_spec_fn,
            )
        except OpenDVError:
            continue

    if mode == "required":
        raise OpenDVError(
            "cross_provider_critics='required' but no orthogonal critic provider is available.",
            error_code=ErrorCode.AGENT_NOT_CONFIGURED,
        )
    return None


class ServiceModelingHarnessAdapter(ModelingHarnessPort):
    """Layer-4 adapter bridging AgentHarnessPort to Layer-3 ModelingHarnessPort."""

    def __init__(self, inner: AgentHarnessPort) -> None:
        self._inner = inner

    @property
    def provider_name(self) -> HarnessProvider:
        return self._inner.provider_name

    async def run_turn(
        self,
        request: ModelingTurnRequest | AgentTurnRequest | Any,
        *,
        event_sink: ModelingEventSink | None = None,
        scout_dispatcher: ModelingScoutDispatcher | None = None,
    ) -> ModelingTurnResult:
        if isinstance(request, AgentTurnRequest):
            agent_req = request
        elif isinstance(request, ModelingTurnRequest):
            agent_req = AgentTurnRequest(
                run_id=request.run_id,
                agent_id=request.agent_id,
                step=request.step,
                prompt=request.prompt,
                system_instructions=request.system_instructions,
                output_schema=request.output_schema,
                model_tier=request.model_tier,
                model_override=request.model_override,
                cegar_policy=request.cegar_policy,
                role_kind=request.role_kind,
                role_token=request.role_token,
                broker_url=request.broker_url,
                allowed_tools=list(request.allowed_tools),
                budget=request.budget,
                checkpoint=request.checkpoint,
                attempt=request.attempt,
                cluster_id=request.cluster_id,
                metadata=dict(request.metadata),
            )
        else:
            agent_req = AgentTurnRequest.model_validate(request)

        res = await self._inner.run_turn(
            agent_req,
            event_sink=event_sink,
            scout_dispatcher=scout_dispatcher,
        )
        return ModelingTurnResult.model_validate(res)


def wrap_modeling_harness(
    harness: AgentHarnessPort | ModelingHarnessPort,
) -> ServiceModelingHarnessAdapter:
    """Wrap an AgentHarnessPort in ServiceModelingHarnessAdapter without double-wrapping."""
    if isinstance(harness, ServiceModelingHarnessAdapter):
        return harness
    return ServiceModelingHarnessAdapter(cast(AgentHarnessPort, harness))


class ServiceModelingPackLoader(ModelingPackLoader):
    """Layer-4 ModelingPackLoader delegating SKILL.md and guide loading to opendv.agents."""

    def __init__(
        self,
        *,
        workspace_root: Path | None = None,
        trusted_workspaces: Sequence[TrustedWorkspaceSpec] = (),
    ) -> None:
        self._workspace_root = workspace_root
        self._trusted_workspaces = tuple(trusted_workspaces)

    def load_pack(
        self,
        agent_id: str,
        *,
        workspace_root: Any = None,
        trusted_workspaces: Sequence[Any] = (),
    ) -> LoadedModelingPack:
        ws_root = Path(workspace_root) if workspace_root is not None else self._workspace_root
        trusted = tuple(trusted_workspaces) if trusted_workspaces else self._trusted_workspaces
        detail, cfg = load_agent_pack_with_config(
            agent_id,
            workspace_root=ws_root,
            trusted_workspaces=trusted,
        )
        return LoadedModelingPack(
            agent_id=cfg.agent_id,
            instructions_markdown=detail.markdown_body,
            allowed_tools=list(cfg.allowed_tools),
            model_tier=cfg.model_tier,
        )

    def load_modeling_guide(self) -> str:
        guide_text, _ = load_modeling_guide(
            workspace_root=self._workspace_root,
            trusted_workspaces=self._trusted_workspaces,
        )
        return guide_text


__all__ = [
    "ServiceModelingHarnessAdapter",
    "ServiceModelingPackLoader",
    "acquire_project_job_lease",
    "active_job_lease_key",
    "coalesce_prior_state_budget",
    "coalesce_snapshot_budget",
    "compute_job_lease_ttl",
    "duckdb_write_lease_key",
    "release_project_job_lease",
    "resolve_harness",
    "resolve_secondary_critic_harness",
    "wrap_modeling_harness",
]
