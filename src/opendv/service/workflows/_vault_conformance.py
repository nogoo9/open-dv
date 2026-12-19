"""Wave-scoped conformance pack / mounted contract loaders and anchor-hub table resolution."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from opendv.models.conformance import (
    DomainOwnershipContractSpec,
    EnterpriseConformancePack,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.errors import CONFORMANCE_CONTRACT_VIOLATION, ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.project_spi import ArtifactKind, WaveRecord
from opendv.models.sources import TableProfile
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts


def _merge_unique_by_key(items: Sequence[Any], key_fn: Any, label: str) -> list[Any]:
    merged: dict[tuple[Any, ...], tuple[str, Any]] = {}
    for item in items:
        key = key_fn(item)
        digest = sha256_jcs(item.model_dump(mode="json"))
        prev = merged.get(key)
        if prev is not None and prev[0] != digest:
            raise OpenDVError(
                f"Conflicting active CONFORMANCE_SNAPSHOT {label} entry for {key}.",
                error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                context={"reason": CONFORMANCE_CONTRACT_VIOLATION, "entity_name": str(key[0])},
            )
        merged[key] = (digest, item)
    return [merged[k][1] for k in sorted(merged)]


def _merge_conformance_packs(
    packs: Sequence[EnterpriseConformancePack],
) -> EnterpriseConformancePack | None:
    if not packs:
        return None
    if len(packs) == 1:
        return packs[0]
    hubs: list[EnterpriseHubContractSpec] = _merge_unique_by_key(
        [h for p in packs for h in p.hubs],
        lambda h: (h.hub_name, h.owner_project_id, h.contract_epoch, h.status),
        "hub",
    )
    crosswalks: list[EnterpriseCrosswalkContractSpec] = _merge_unique_by_key(
        [c for p in packs for c in p.crosswalks],
        lambda c: (c.sal_name, c.contract_epoch, c.status),
        "crosswalk",
    )
    domains: list[DomainOwnershipContractSpec] = _merge_unique_by_key(
        [d for p in packs for d in p.domains],
        lambda d: (d.project_id, d.contract_epoch),
        "domain",
    )
    shas = {p.git_commit_sha for p in packs if p.git_commit_sha}
    return EnterpriseConformancePack(
        git_commit_sha=next(iter(shas)) if len(shas) == 1 else None,
        hubs=hubs,
        crosswalks=crosswalks,
        domains=domains,
    )


def load_conformance_and_mounts(
    project_service: ProjectService,
    project_id: str,
    target_wave: WaveRecord | None,
) -> tuple[
    EnterpriseConformancePack | None,
    list[MountedEntityContractSpec],
    list[LogicalPortContractSpec],
]:
    """Load wave-scoped CONFORMANCE_SNAPSHOT and MOUNTED_CONTRACT artifacts + exported ports."""
    packs: list[EnterpriseConformancePack] = []
    mounts: list[MountedEntityContractSpec] = []
    if target_wave is not None and target_wave.status == "SEALED":
        for pin in project_service.list_wave_pins(project_id, target_wave.wave_id):
            if pin.role not in ("conformance_snapshot", "mounted_contract"):
                continue
            env = project_service.get_artifact(
                project_id, revision_id=pin.revision_id, include_payload=True
            )
            if env.payload is None:
                continue
            if pin.role == "conformance_snapshot":
                packs.append(EnterpriseConformancePack.model_validate(env.payload))
            else:
                mounts.append(MountedEntityContractSpec.model_validate(env.payload))
    else:
        snaps = list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.CONFORMANCE_SNAPSHOT,
            is_active_only=True,
            include_payload=True,
        )
        for art in snaps:
            if art.payload is not None:
                packs.append(EnterpriseConformancePack.model_validate(art.payload))
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.MOUNTED_CONTRACT,
            is_active_only=True,
            include_payload=True,
        ):
            if art.payload is not None:
                mounts.append(MountedEntityContractSpec.model_validate(art.payload))
    pack = _merge_conformance_packs(packs)
    port_map: dict[tuple[str, str], LogicalPortContractSpec] = {}
    for mc in mounts:
        for lp in mc.logical_ports:
            port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
        if mc.hub_contract is not None:
            for lp in mc.hub_contract.exported_ports:
                port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
    return pack, mounts, [port_map[k] for k in sorted(port_map)]


def resolve_registry_hub_table_ids(
    conformance_pack: EnterpriseConformancePack | None,
    mounted_contracts: Sequence[MountedEntityContractSpec],
    ontology: GraphAOntology | None,
    all_tables: Sequence[TableProfile],
) -> frozenset[str]:
    """Match Enterprise Hub contracts to physical source table_ids for clustering anchor hubs."""
    if not all_tables or (conformance_pack is None and not mounted_contracts):
        return frozenset()
    uris: set[str] = set()
    names: set[str] = set()
    for hc in (
        *(conformance_pack.hubs if conformance_pack is not None else ()),
        *(mc.hub_contract for mc in mounted_contracts if mc.hub_contract is not None),
    ):
        if hc.status == "SUPERSEDED":
            continue
        if hc.concept_uri:
            uris.add(hc.concept_uri)
        hlow = hc.hub_name.strip().lower()
        names.add(hlow)
        names.add(hlow.removeprefix("hub_"))
    all_tids = {t.table_id for t in all_tables}
    matched: set[str] = set()
    if ontology is not None and uris:
        for concept in ontology.concepts:
            if concept.concept_uri in uris:
                matched.update(
                    tb.table_id for tb in concept.table_bindings if tb.table_id in all_tids
                )
    for tbl in all_tables:
        if tbl.table_name.strip().lower() in names:
            matched.add(tbl.table_id)
    return frozenset(matched)


def load_conformance_for_wave(
    project_service: ProjectService,
    project_id: str,
    waves: Sequence[WaveRecord],
    wave_id: str | None,
) -> tuple[
    EnterpriseConformancePack | None,
    list[MountedEntityContractSpec],
    list[LogicalPortContractSpec],
]:
    """Resolve wave_id against waves and load conformance pack, mounts, and ports."""
    target_wave = next((w for w in waves if w.wave_id == wave_id), None) if wave_id else None
    return load_conformance_and_mounts(project_service, project_id, target_wave)


def load_project_conformance_for_grounding(
    project_service: ProjectService,
    project_id: str,
) -> tuple[
    EnterpriseConformancePack | None,
    list[MountedEntityContractSpec],
    list[LogicalPortContractSpec],
]:
    """Load conformance pack, mounts, and ports for a project's open or latest sealed wave."""
    view = project_service.get_project_view(project_id)
    target_wid = view.open_wave_id or view.latest_sealed_wave_id
    return load_conformance_for_wave(project_service, project_id, view.waves, target_wid)


__all__ = [
    "load_conformance_and_mounts",
    "load_conformance_for_wave",
    "load_project_conformance_for_grounding",
    "resolve_registry_hub_table_ids",
]
