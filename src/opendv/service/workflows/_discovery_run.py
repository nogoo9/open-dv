"""Step 4 coordinator discovery run wiring JobMcpBroker, ExternalMcpGateway, and harnesses."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, cast

from opendv.agents import (
    AgentHarnessPort,
    AgentTurnRequest,
    load_agent_pack_with_config,
)
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord
from opendv.models.policy import STEP4_DEFAULT_BUDGET, HarnessBudget
from opendv.models.project import DiscoveryMode, WorkspaceSettings
from opendv.models.project_spi import ProjectView
from opendv.models.wire_dtos_discovery import (
    HoldAnswersReq,
    OntologyConstructReq,
    RunControlReq,
    RunStateResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import get_latest_pinned_glossary
from opendv.service._mcp_grounding_helpers import load_project_grounding_inputs
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_run_ctx import (
    build_source_and_doc_context,
    build_workspace_seed_concepts,
    compute_profiles_fp,
    format_step4_prompt,
)
from opendv.service.workflows._discovery_run_phases import (
    run_phase_a_bootstrap_hold,
    run_phase_b_grounding_snapshot,
    should_trigger_phase_a,
)
from opendv.service.workflows._discovery_run_post import (
    Step4CoordinatorOutput,
    apply_run_control,
    build_hold_resume_payload,
    filter_unanswered_questions,
    finalize_phase_b_uncertified_draft,
    initialize_step4_broker,
    merge_steward_answers,
    parse_step4_coordinator_output,
    stage_coordinator_proposed_ops,
)
from opendv.service.workflows._discovery_wave_ops import (
    load_active_ontology_from_service,
    open_and_commit_governed_wave,
)
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
    acquire_project_job_lease,
    await_cancellable_preflight,
    check_run_preflight_not_cancelled,
    coalesce_prior_state_budget,
    coalesce_snapshot_budget,
    compute_job_lease_ttl,
    defer_run_preflight,
    finalize_discovery_turn_records,
    load_latest_run_state,
    record_run_state,
    release_lease_and_mark_run_failed,
    release_project_job_lease,
    resolve_harness,
    signal_run_preflight_ready,
    stage1_lease_guard,
)

__all__ = [
    "DiscoveryRunHelper",
    "Step4CoordinatorOutput",
]

if TYPE_CHECKING:
    from opendv.service.mcp_broker import JobMcpBroker
    from opendv.service.parsing_svc import ParsingService

class DiscoveryRunHelper:
    """Async Step 4 ontology construction, Steward Hold resume, and run control."""

    def __init__(
        self,
        *,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        settings_store: SettingsStore,
        secret_store: KeyringSecretStore,
        matcher: FiboPackQueryAdapter,
        workspace_root: Path,
        injected_harness: AgentHarnessPort | None = None,
        readiness_service: HarnessReadinessService | None = None,
        parsing_service: ParsingService | None = None,
        stage1_queue: object | None = None,
    ) -> None:
        self._project = project_service
        self._runtime = runtime_store
        self._settings = settings_store
        self._secrets = secret_store
        self._matcher = matcher
        self._workspace_root = workspace_root
        self._injected_harness = injected_harness
        self._readiness_service = readiness_service
        self._parsing = parsing_service
        self._stage1_queue = stage1_queue

    async def start_construction(
        self,
        project_id: str,
        req: OntologyConstructReq,
        *,
        run_id: str | None = None,
        wave_id: str | None = None,
    ) -> RunStateResp:
        """Execute an asynchronous Step 4 ontology discovery coordinator turn."""
        eff_run_id = run_id or f"run4-{uuid.uuid4().hex[:10]}"
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        return await self._execute_turn(
            project_id=project_id,
            run_id=eff_run_id,
            discovery_mode=req.discovery_mode,
            hint=req.hint,
            checkpoint=None,
            answers=None,
            attempt=1,
            requested_wave_id=req_wave_id,
        )

    async def answer_hold(
        self,
        project_id: str,
        run_id: str,
        req: HoldAnswersReq,
    ) -> RunStateResp:
        """Resume a Step 4 HOLD_CHECKPOINTED run with Steward clarification answers."""
        defer_run_preflight()
        prior = await await_cancellable_preflight(
            asyncio.to_thread(load_latest_run_state, self._runtime, project_id, run_id)
        )
        if prior.status != "HOLD_CHECKPOINTED":
            raise OpenDVError(
                f"Run '{run_id}' is in status '{prior.status}', not HOLD_CHECKPOINTED.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=run_id,
            )
        ckpt_store = ServiceRunCheckpointStore(
            self._runtime, project_id, project_service=self._project
        )
        ckpt = await await_cancellable_preflight(
            asyncio.to_thread(ckpt_store.load_checkpoint, run_id)
        )
        if ckpt is None:
            raise OpenDVError(
                f"No Hold checkpoint record found for run '{run_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                run_id=run_id,
            )
        if (
            ckpt.phase == "glossary_approval"
            or ckpt.resume_payload.get("phase") == "glossary_approval"
        ):
            raise OpenDVError(
                "Glossary approval holds must be resolved via glossary --action approve|reject.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                run_id=run_id,
            )
        merged_answers = merge_steward_answers(ckpt.resume_payload, req.answers)
        raw_mode = ckpt.resume_payload.get("discovery_mode")
        mode: DiscoveryMode | None = (
            cast(DiscoveryMode, raw_mode)
            if raw_mode in ("incremental_new", "incremental_reverify", "full_rebuild")
            else None
        )
        next_ckpt = ckpt.model_copy(
            update={
                "resume_payload": build_hold_resume_payload(
                    ckpt.resume_payload, mode or "incremental_new", merged_answers
                )
            }
        )
        return await self._execute_turn(
            project_id=project_id,
            run_id=run_id,
            discovery_mode=mode,
            hint=None,
            checkpoint=next_ckpt,
            answers=merged_answers,
            attempt=prior.attempt + 1,
            prior_state=prior,
        )

    async def resume_glossary_approved_run(
        self,
        project_id: str,
        run_id: str,
    ) -> RunStateResp:
        """Resume a paused Step-4 run into Phase B after steward glossary approval."""
        prior = load_latest_run_state(self._runtime, project_id, run_id)
        if prior.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
            raise OpenDVError(
                f"Run '{run_id}' is in status '{prior.status}', cannot resume Phase B.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=run_id,
            )
        pin = get_latest_pinned_glossary(self._project, project_id)
        if pin is None or pin.provenance == "imported_unverified":
            raise OpenDVError(
                "Phase-B resume requires a locally confirmed PinnedGlossaryRevision.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                run_id=run_id,
            )
        ckpt_store = ServiceRunCheckpointStore(
            self._runtime, project_id, project_service=self._project
        )
        ckpt = ckpt_store.load_checkpoint(run_id)
        raw_mode = ckpt.resume_payload.get("discovery_mode") if ckpt is not None else None
        mode: DiscoveryMode | None = (
            cast(DiscoveryMode, raw_mode)
            if raw_mode in ("incremental_new", "incremental_reverify", "full_rebuild")
            else None
        )
        raw_wave = ckpt.resume_payload.get("wave_id") if ckpt is not None else None
        resumed_wave = raw_wave if isinstance(raw_wave, str) and raw_wave else None
        return await self._execute_turn(
            project_id=project_id,
            run_id=run_id,
            discovery_mode=mode,
            hint=None,
            checkpoint=ckpt,
            answers=None,
            attempt=prior.attempt + 1,
            prior_state=prior,
            requested_wave_id=resumed_wave,
            phase_b=True,
        )

    def control_run(
        self,
        project_id: str,
        run_id: str,
        req: RunControlReq,
    ) -> RunStateResp:
        """Enqueue a mid-run Step 4 control signal and return updated run state."""
        return apply_run_control(self._project, self._runtime, project_id, run_id, req)

    def _prepare_turn_and_claim_lease(
        self,
        *,
        project_id: str,
        run_id: str,
        discovery_mode: DiscoveryMode | None,
        checkpoint: RunCheckpointRecord | None,
        prior_state: RunStateResp | None,
        requested_wave_id: str | None,
        attempt: int = 1,
    ) -> tuple[
        ProjectView,
        str,
        DiscoveryMode,
        HarnessBudget,
        WorkspaceSettings,
        AgentHarnessPort,
        RunStateResp,
        int,
        int,
    ]:
        check_run_preflight_not_cancelled()
        view, eff_wave_id = open_and_commit_governed_wave(
            self._project,
            project_id,
            requested_wave_id=requested_wave_id,
            allow_auto_open=True,
        )

        snap = view.settings_snapshot
        eff_mode: DiscoveryMode = discovery_mode or snap.discovery_mode
        budget = (
            coalesce_prior_state_budget(STEP4_DEFAULT_BUDGET, prior_state)
            if checkpoint is not None and prior_state is not None
            else coalesce_snapshot_budget(STEP4_DEFAULT_BUDGET, snap)
        )
        ws_settings = self._settings.load_settings()
        harness = resolve_harness(
            snap,
            self._secrets,
            injected_harness=self._injected_harness,
            readiness_service=self._readiness_service,
        )
        running_state = RunStateResp(
            run_id=run_id,
            project_id=project_id,
            step="step4",
            status="RUNNING",
            phase="discovery_scouting",
            attempt=attempt,
            budget_turns_used=0,
            budget_tokens_used=0,
            effective_max_turns=budget.max_turns,
            effective_max_tokens=budget.max_tokens,
            effective_timeout_seconds=budget.timeout_seconds,
        )
        check_run_preflight_not_cancelled()
        lease = acquire_project_job_lease(
            self._project,
            project_id,
            run_id,
            ttl_seconds=compute_job_lease_ttl(budget.max_turns, budget.timeout_seconds),
            harness_provider=snap.harness_provider,
            step="step4",
            pre_claim_guard=stage1_lease_guard(self._stage1_queue, project_id),
        )
        try:
            check_run_preflight_not_cancelled()
            pre_sig_count = len(self._runtime.poll_control_signals(project_id, run_id))
            record_run_state(self._runtime, project_id, running_state)
        except Exception:
            with contextlib.suppress(OpenDVError):
                release_project_job_lease(self._project, project_id, run_id)
            raise
        return (
            view,
            eff_wave_id,
            eff_mode,
            budget,
            ws_settings,
            harness,
            running_state,
            pre_sig_count,
            lease.lease_epoch,
        )

    async def _execute_turn(
        self,
        *,
        project_id: str,
        run_id: str,
        discovery_mode: DiscoveryMode | None,
        hint: str | None,
        checkpoint: RunCheckpointRecord | None,
        answers: dict[str, str] | None,
        attempt: int,
        prior_state: RunStateResp | None = None,
        requested_wave_id: str | None = None,
        phase_b: bool = False,
    ) -> RunStateResp:
        eff_answers = (
            merge_steward_answers(checkpoint.resume_payload if checkpoint else None, answers)
            or None
        )
        defer_run_preflight()
        (
            view,
            eff_wave_id,
            eff_mode,
            budget,
            ws_settings,
            harness,
            running_state,
            pre_sig_count,
            lease_epoch,
        ) = await await_cancellable_preflight(
            asyncio.to_thread(
                self._prepare_turn_and_claim_lease,
                project_id=project_id,
                run_id=run_id,
                discovery_mode=discovery_mode,
                checkpoint=checkpoint,
                prior_state=prior_state,
                requested_wave_id=requested_wave_id,
                attempt=attempt,
            ),
            project_service=self._project,
            runtime_store=self._runtime,
            project_id=project_id,
            run_id=run_id,
        )
        snap = view.settings_snapshot
        broker: JobMcpBroker | None = None
        lease_released = False
        try:
            signal_run_preflight_ready()
            _, _, ontology = await asyncio.to_thread(
                load_active_ontology_from_service, self._project, project_id
            )
            profiles, parsed_pages, doc_summaries = await asyncio.to_thread(
                build_source_and_doc_context,
                self._project,
                project_id,
                self._workspace_root,
                parsing_service=self._parsing,
                wave_id=eff_wave_id,
            )
            workspace_seeds = await asyncio.to_thread(
                build_workspace_seed_concepts,
                self._project,
                project_id,
                self._workspace_root,
            )
            (
                _p_state,
                _sp,
                table_profiles,
                table_fp_map,
                table_id_map,
                catalog_bundles,
                overlaps,
                _diag,
                _shards,
            ) = await asyncio.to_thread(
                load_project_grounding_inputs,
                self._project,
                project_id,
                runtime_store=self._runtime,
                secret_store=self._secrets,
                wave_id=eff_wave_id,
            )
            fp = compute_profiles_fp(profiles)
            sink = ServiceRunEventSink(
                self._runtime, project_id, defer_terminal_events=True
            )
            ckpt_store = ServiceRunCheckpointStore(
                self._runtime,
                project_id,
                project_service=self._project,
                expected_lease_epoch=lease_epoch,
            )

            if not phase_b and await asyncio.to_thread(
                should_trigger_phase_a,
                self._project,
                project_id,
                snap,
                profiles,
                catalog_bundles,
                overlaps,
                self._matcher,
            ):
                hold_resp = await run_phase_a_bootstrap_hold(
                    project_service=self._project,
                    runtime_store=self._runtime,
                    project_id=project_id,
                    run_id=run_id,
                    view=view,
                    eff_wave_id=eff_wave_id,
                    profiles=profiles,
                    table_profiles=table_profiles,
                    catalog_bundles=catalog_bundles,
                    overlaps=overlaps,
                    harness=harness,
                    budget=budget,
                    eff_mode=eff_mode,
                    fp=fp,
                    sink=sink,
                    ckpt_store=ckpt_store,
                    running_state=running_state,
                    expected_lease_epoch=lease_epoch,
                )
                lease_released = True
                return hold_resp

            eff_phase_b, ref_source, broker = await initialize_step4_broker(
                project_service=self._project,
                runtime_store=self._runtime,
                project_id=project_id,
                run_id=run_id,
                matcher=self._matcher,
                secret_store=self._secrets,
                settings_store=self._settings,
                budget=budget,
                sink=sink,
                workspace_seeds=workspace_seeds,
                parsed_pages=parsed_pages,
                parsing_service=self._parsing,
                ontology_rev_id=view.active_ontology_rev_id,
                sources_fingerprint=fp,
                discovery_mode=eff_mode,
                steward_answers=eff_answers,
                wave_id=eff_wave_id,
                expected_lease_epoch=lease_epoch,
                phase_b=phase_b,
            )
            post_pin_digest: str | None = None
            ref_pack_id: str | None = None
            ref_pack_sha: str | None = None
            if eff_phase_b:
                try:
                    post_pin_digest, ref_pack_id, ref_pack_sha = (
                        await run_phase_b_grounding_snapshot(
                            project_service=self._project,
                            project_id=project_id,
                            run_id=run_id,
                            view=view,
                            eff_wave_id=eff_wave_id,
                            ontology=ontology,
                            profiles=profiles,
                            table_profiles=table_profiles,
                            table_fp_map=table_fp_map,
                            table_id_map=table_id_map,
                            catalog_bundles=catalog_bundles,
                            overlaps=overlaps,
                            matcher=self._matcher,
                            harness=harness,
                            budget=budget,
                            eff_mode=eff_mode,
                            answers=eff_answers,
                            checkpoint=checkpoint,
                            sink=sink,
                            ckpt_store=ckpt_store,
                            broker=broker,
                            expected_lease_epoch=lease_epoch,
                        )
                    )
                except OpenDVError as exc:
                    if exc.error_code != ErrorCode.UNCERTIFIED_DRAFT:
                        raise
                    active_broker = broker
                    broker = None
                    lease_released = True
                    return await finalize_phase_b_uncertified_draft(
                        project_service=self._project,
                        runtime_store=self._runtime,
                        project_id=project_id,
                        run_id=run_id,
                        running_state=running_state,
                        sink=sink,
                        broker=active_broker,
                    )
            dispatcher = broker.build_scout_dispatcher(
                harness,
                event_sink=sink,
                model_overrides=snap.model_overrides,
            )
            pack_detail, pack_cfg = await asyncio.to_thread(
                load_agent_pack_with_config,
                "ontology-first-mate",
                workspace_root=self._workspace_root,
                trusted_workspaces=ws_settings.trusted_workspaces,
            )
            prompt = format_step4_prompt(
                project_id=project_id,
                ontology=ontology,
                profiles=profiles,
                doc_summaries=doc_summaries,
                discovery_mode=eff_mode,
                hint=hint,
                answers=eff_answers,
                containment_overlaps=overlaps,
                post_pin_digest=post_pin_digest,
                business_context_hints=snap.business_context_hints,
            )
            turn_req = AgentTurnRequest(
                run_id=run_id,
                agent_id="ontology-first-mate",
                step="step4",
                prompt=prompt,
                system_instructions=pack_detail.markdown_body,
                output_schema=Step4CoordinatorOutput,
                model_tier=pack_cfg.model_tier,
                role_kind="coord",
                role_token=broker.coord_token,
                broker_url=broker.coord_url,
                allowed_tools=list(pack_cfg.allowed_tools),
                budget=budget,
                checkpoint=checkpoint,
                attempt=attempt,
                metadata={
                    "discovery_mode": eff_mode,
                    "model_overrides": dict(snap.model_overrides),
                },
            )
            pre_ckpt_count = len(
                await asyncio.to_thread(
                    self._runtime.list_run_states,
                    project_id,
                    "run_checkpoint",
                    run_id=run_id,
                )
            )
            turn_res = await harness.run_turn(
                turn_req, event_sink=sink, scout_dispatcher=dispatcher
            )

            parsed_out = parse_step4_coordinator_output(turn_res)

            all_signals = await asyncio.to_thread(
                self._runtime.poll_control_signals, project_id, run_id
            )
            new_signals = all_signals[pre_sig_count:]
            paused_by_control = any(sig.action == "pause" for sig in new_signals)

            if (
                parsed_out is not None
                and parsed_out.proposed_ops
                and not broker.hold_coord.hold_requested
                and not paused_by_control
            ):
                await asyncio.to_thread(
                    stage_coordinator_proposed_ops,
                    broker=broker,
                    run_id=run_id,
                    proposed_ops=parsed_out.proposed_ops,
                    reference_pack_id=ref_pack_id,
                    reference_pack_sha256=ref_pack_sha,
                    knowledge_source=ref_source,
                )

            if paused_by_control and not broker.hold_coord.hold_requested:
                broker.hold_coord.hold_requested = True
                await broker.hold_coord.wait_for_drain()
            hold_coord = broker.hold_coord
            hold_requested = hold_coord.hold_requested
            await broker.stop()
            broker = None
            lease_released = hold_coord.lease_released_by_hold

            filtered_questions = [
                q
                for q in filter_unanswered_questions(
                    parsed_out.clarification_questions if parsed_out is not None else (),
                    eff_answers,
                )
                if isinstance(q, ClarificationQuestion)
            ]
            hold_resume_payload: dict[str, str | int | list[str]] = {
                k: v
                for k, v in {
                    **build_hold_resume_payload(
                        checkpoint.resume_payload if checkpoint else None, eff_mode, eff_answers
                    ),
                    "wave_id": eff_wave_id,
                }.items()
                if isinstance(v, (str, int, list))
            }
            final_state, lease_released = await asyncio.to_thread(
                finalize_discovery_turn_records,
                self._project,
                self._runtime,
                project_id=project_id,
                run_id=run_id,
                ontology_rev_id=view.active_ontology_rev_id,
                eff_wave_id=eff_wave_id,
                eff_mode=eff_mode,
                fp=fp,
                running_state=running_state,
                turns_used=turn_res.turns_used,
                total_tokens=turn_res.total_tokens,
                token_count_source=turn_res.token_count_source,
                clarification_questions=filtered_questions,
                lease_released=lease_released,
                hold_seq_watermark=hold_coord.sync_seq(),
                hold_requested=hold_requested,
                paused_by_control=paused_by_control,
                pre_ckpt_count=pre_ckpt_count,
                sink=sink,
                ckpt_store=ckpt_store,
                expected_lease_epoch=lease_epoch,
                resume_payload=hold_resume_payload,
            )
            return final_state
        except Exception as exc:
            if broker is not None:
                await broker.stop()
                broker = None
            lease_released = release_lease_and_mark_run_failed(
                self._project, self._runtime, project_id,
                running_state, exc, lease_released=lease_released,
            )
            raise
        finally:
            if broker is not None:
                await broker.stop()
            if not lease_released:
                with contextlib.suppress(OpenDVError):
                    release_project_job_lease(self._project, project_id, run_id)
