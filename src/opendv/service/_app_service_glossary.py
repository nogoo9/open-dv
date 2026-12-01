"""Mixin extracting Step-4 glossary lifecycle methods from OpenDVService for D16 compliance."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opendv.models.grounding_ext import (
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
)
from opendv.models.wire_dtos_discovery import (
    GlossaryApproveReq,
    GlossaryApproveResp,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
    RunStateResp,
)

if TYPE_CHECKING:
    from opendv.service.workflows.discovery_svc import DiscoveryService


class _AppServiceGlossaryMixin:
    """Glossary bootstrap, approval, rejection, confirmation, and Phase-B resume methods."""

    discovery: DiscoveryService

    async def bootstrap_glossary(
        self,
        project_id: str,
        req: GlossaryBootstrapReq | None = None,
    ) -> GlossaryDraftBundle | GlossaryPatchProposal:
        return await self.discovery.bootstrap_glossary(project_id, req)

    def approve_glossary(
        self,
        project_id: str,
        req: GlossaryApproveReq,
    ) -> GlossaryApproveResp:
        pinned_rev, paused_run_id = self.discovery.approve_glossary(project_id, req)
        return GlossaryApproveResp(pinned_revision=pinned_rev, resumed_run_id=paused_run_id)

    def reject_glossary(
        self,
        project_id: str,
        req: GlossaryRejectReq,
    ) -> GlossaryDraftBundle | GlossaryPatchProposal:
        return self.discovery.reject_glossary(project_id, req)

    def confirm_imported_glossary(
        self,
        project_id: str,
        req: GlossaryConfirmReq,
    ) -> PinnedGlossaryRevision:
        return self.discovery.confirm_imported_glossary(project_id, req)

    async def resume_glossary_approved_run(
        self,
        project_id: str,
        run_id: str,
    ) -> RunStateResp:
        return await self.discovery.resume_glossary_approved_run(project_id, run_id)
