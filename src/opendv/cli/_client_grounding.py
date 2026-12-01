"""Thin client transport helpers for `ontology ground`, `fibo-sync`, and `glossary`."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Final, Protocol, cast
from urllib.parse import quote

from pydantic import TypeAdapter

from opendv.models import (
    ErrorCode,
    FiboSyncReq,
    FiboSyncResp,
    GlossaryApproveReq,
    GlossaryApproveResp,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
    GroundingResponse,
    OntologyGroundReq,
    OpenDVError,
    RunStateResp,
)
from opendv.models.grounding_ext import (
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
)

if TYPE_CHECKING:
    import httpx

    from opendv.service import OpenDVService

_MIN_GROUNDING_TIMEOUT_SECONDS: Final[float] = 900.0
_UNSET: Final[object] = object()
_DRAFT_OR_PATCH_ADAPTER: TypeAdapter[GlossaryDraftBundle | GlossaryPatchProposal] = TypeAdapter(
    GlossaryDraftBundle | GlossaryPatchProposal
)


def _run_awaitable(awaitable: Awaitable[GroundingResponse]) -> GroundingResponse:
    async def _resolve() -> GroundingResponse:
        return await awaitable

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_resolve())
    ctx = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(ctx.run, asyncio.run, _resolve()).result()


class GroundingClientPort(Protocol):
    """Minimal transport port satisfied by CliClient / CliWorkflowMixin."""

    @property
    def is_remote(self) -> bool:
        """Whether the CLI targets a remote HTTP API server."""
        ...

    def service(self) -> OpenDVService:
        """Return the in-process OpenDVService."""
        ...

    def _http(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Execute an HTTP request against the remote API server."""
        ...

    def get_ontology_run(self, project_id: str, run_id: str) -> RunStateResp:
        """Fetch Step 4 run state."""
        ...

    def _finalize_run(
        self,
        pid: str,
        state: RunStateResp,
        *,
        wait: bool,
        poll_fn: Callable[[str, str], RunStateResp],
        timeout_seconds: float = 600.0,
    ) -> RunStateResp:
        """Poll an active run until terminal/hold state."""
        ...


def _glossary_route(project_id: str, action: str) -> str:
    return f"/api/v1/projects/{quote(project_id, safe='')}/ontology/glossary/{action}"


def execute_ground_ontology(
    client: GroundingClientPort,
    req: OntologyGroundReq,
) -> GroundingResponse:
    """Execute `opendv ontology ground` via HTTP POST or in-process OpenDVService."""
    if client.is_remote:
        prev_timeout = getattr(client, "timeout_seconds", None)
        bumped = (
            isinstance(prev_timeout, (int, float))
            and float(prev_timeout) < _MIN_GROUNDING_TIMEOUT_SECONDS
        )
        if bumped:
            cast(Any, client).timeout_seconds = _MIN_GROUNDING_TIMEOUT_SECONDS
        try:
            payload = client._http(
                "POST",
                "/api/v1/ontology/ground",
                json_body=req.model_dump(mode="json"),
            ).json()
        finally:
            if bumped:
                cast(Any, client).timeout_seconds = prev_timeout
        return GroundingResponse.model_validate(payload)
    if req.project_id is None and getattr(client, "_service", _UNSET) is None:
        from opendv.service.workflows.grounding_stateless import ground_ontology_stateless

        return _run_awaitable(
            ground_ontology_stateless(
                req,
                workspace_root=getattr(client, "workspace_root", None),
                state_dir=getattr(client, "state_dir", None),
            )
        )
    res = client.service().ground_ontology(req)
    if inspect.isawaitable(res):
        return _run_awaitable(res)
    return res


def execute_fibo_sync(
    client: GroundingClientPort,
    req: FiboSyncReq,
) -> FiboSyncResp:
    """Execute local-only `opendv ontology fibo-sync` (rejects remote --api-url)."""
    if client.is_remote:
        raise OpenDVError(
            "`opendv ontology fibo-sync` is local-only and does not support "
            "--api-url / OPENDV_API_URL.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return client.service().run_fibo_sync(req)


def execute_bootstrap_glossary(
    client: GroundingClientPort,
    project_id: str,
    req: GlossaryBootstrapReq,
) -> GlossaryDraftBundle | GlossaryPatchProposal:
    """Run Phase-A glossary bootstrap via HTTP or in-process OpenDVService."""
    if client.is_remote:
        payload = client._http(
            "POST",
            _glossary_route(project_id, "bootstrap"),
            json_body=req.model_dump(mode="json"),
        ).json()
        return _DRAFT_OR_PATCH_ADAPTER.validate_python(payload)
    return asyncio.run(client.service().bootstrap_glossary(project_id, req))


def execute_approve_glossary(
    client: GroundingClientPort,
    project_id: str,
    req: GlossaryApproveReq,
    *,
    wait: bool = False,
) -> GlossaryApproveResp | dict[str, Any]:
    """Pin staged glossary/patch and optionally await resumed Step-4 Phase B."""
    if client.is_remote:
        payload = client._http(
            "POST",
            _glossary_route(project_id, "approve"),
            json_body=req.model_dump(mode="json"),
            headers={"If-Match": req.expected_draft_sha256},
        ).json()
        resp = GlossaryApproveResp.model_validate(payload)
        if wait and resp.resumed_run_id is not None:
            cur = client.get_ontology_run(project_id, resp.resumed_run_id)
            if (
                cur.status in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT")
                and cur.phase == "glossary_approval"
            ):
                cur = cur.model_copy(update={"status": "RUNNING", "phase": "resuming"})
            run_state = client._finalize_run(
                project_id, cur, wait=True, poll_fn=client.get_ontology_run
            )
            return {
                "pinned_revision": resp.pinned_revision,
                "resumed_run_id": resp.resumed_run_id,
                "run_state": run_state,
            }
        return resp

    resp = client.service().approve_glossary(project_id, req)
    if wait and resp.resumed_run_id is not None:
        initial = asyncio.run(
            client.service().resume_glossary_approved_run(project_id, resp.resumed_run_id)
        )
        run_state = client._finalize_run(
            project_id, initial, wait=True, poll_fn=client.get_ontology_run
        )
        return {
            "pinned_revision": resp.pinned_revision,
            "resumed_run_id": resp.resumed_run_id,
            "run_state": run_state,
        }
    return resp


def execute_reject_glossary(
    client: GroundingClientPort,
    project_id: str,
    req: GlossaryRejectReq,
) -> GlossaryDraftBundle | GlossaryPatchProposal:
    """Reject staged glossary draft/patch with steward feedback."""
    if client.is_remote:
        payload = client._http(
            "POST",
            _glossary_route(project_id, "reject"),
            json_body=req.model_dump(mode="json"),
            headers={"If-Match": req.expected_draft_sha256},
        ).json()
        return _DRAFT_OR_PATCH_ADAPTER.validate_python(payload)
    return client.service().reject_glossary(project_id, req)


def execute_confirm_glossary(
    client: GroundingClientPort,
    project_id: str,
    req: GlossaryConfirmReq,
) -> PinnedGlossaryRevision:
    """Confirm an imported_unverified glossary revision as local_steward_pinned."""
    if client.is_remote:
        payload = client._http(
            "POST",
            _glossary_route(project_id, "confirm"),
            json_body=req.model_dump(mode="json"),
            headers={"If-Match": req.expected_glossary_sha256},
        ).json()
        return PinnedGlossaryRevision.model_validate(payload)
    return client.service().confirm_imported_glossary(project_id, req)


__all__ = [
    "GroundingClientPort",
    "execute_approve_glossary",
    "execute_bootstrap_glossary",
    "execute_confirm_glossary",
    "execute_fibo_sync",
    "execute_ground_ontology",
    "execute_reject_glossary",
]
