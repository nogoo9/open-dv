"""M4A unit tests for glossary revisions, .opendv.zip history, domain_mode, and KnowledgeSource rescoring."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryCoverageStats,
    GlossaryDraftBundle,
    PinnedGlossaryRevision,
    RawDescriptionEntry,
)
from opendv.models.json_hasher import dumps_jcs_bytes, sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.ontology_deltas import (
    RemoveSynonym,
    RemoveTableBinding,
    RenameConcept,
    RepinExternalMapping,
)
from opendv.models.project import BundleManifest, RevisionMetadata
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
)
from opendv.models.sources import ColumnProfile, ConnectorConfigPayload, SourceProfile, TableIndexEntry, TableProfile
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service._glossary_store import (
    DRAFT_ARTIFACT_KEY,
    PATCH_ARTIFACT_KEY,
    clear_catalog_descriptions,
    confirm_imported_glossary_rev,
    get_latest_pinned_glossary,
    list_catalog_description_bundles,
    list_pinned_glossaries,
    list_pinned_glossary_envelopes,
    next_pinned_glossary_key,
    save_catalog_descriptions,
    save_pinned_glossary,
    save_staged_glossary_draft,
)
from opendv.service.app_service import OpenDVService
from opendv.service.bundles import export_project_bundle, import_project_bundle
from opendv.service.workflows._discovery_source_ops import commit_source_mutation
from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas
from opendv.service.workflows._ontology_human_ops import (
    apply_human_delta_op,
    reconcile_yaml_ontology,
    rescore_concept,
    rescore_mapping,
)

_SAMPLE_GLOSSARY_YAML = """\
version: 1
terms:
  customer:
    label: Customer
    definition: A commercial buyer entity that places orders.
    aliases: [buyer, client]
    kind: entity
  customer_v2:
    label: Client Account
    definition: Updated canonical client account replacing legacy customer.
    aliases: [client account]
    kind: entity
  product:
    label: Product
    definition: Sellable catalog item in inventory.
    kind: entity
  supplier:
    label: Supplier
    definition: External vendor supplying goods.
    kind: entity
  warehouse:
    label: Warehouse
    definition: Physical fulfillment storage facility.
    kind: entity
  order_total:
    label: Order Total
    definition: Total monetary amount of a sales order.
    aliases: [total_amount]
    kind: quantity_measure
    domain_entity: customer
    expected_type: decimal
"""


def _make_projects_svc(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(ws, state_dir=tmp_path / "opendv_home")


def test_glossary_revision_guards_confirm_and_delete(tmp_path: Path) -> None:
    policy = ARTIFACT_KIND_POLICIES[ArtifactKind.PROJECT_GLOSSARY]
    assert policy.mutability == "mutable"
    assert policy.export_policy == "core_project_state"
    assert ARTIFACT_KIND_POLICIES[ArtifactKind.CATALOG_DESCRIPTIONS].scope == "source"
    assert ARTIFACT_KIND_POLICIES[ArtifactKind.GLOSSARY_DRAFT].export_policy == "never"
    assert ARTIFACT_KIND_POLICIES[ArtifactKind.GLOSSARY_PATCH].export_policy == "never"
    assert DRAFT_ARTIFACT_KEY == "active"
    assert PATCH_ARTIFACT_KEY == "active"

    svc = _make_projects_svc(tmp_path)
    proj = svc.init_project(
        ProjectInitReq(
            project_id="p-gl-rev",
            domain_namespace="retail",
            domain_mode="arbitrary",
        )
    )
    assert proj.settings_snapshot.domain_mode == "arbitrary"

    ps = svc.project_service
    rt = svc.runtime_store
    draft_sha = hashlib.sha256(_SAMPLE_GLOSSARY_YAML.encode("utf-8")).hexdigest()
    draft = GlossaryDraftBundle(
        draft_sha256=draft_sha,
        approval_status="PENDING_STEWARD_APPROVAL",
        source_profile_fingerprints={"s1": "f" * 64},
        draft_glossary_yaml=_SAMPLE_GLOSSARY_YAML,
        coverage_preview=GlossaryCoverageStats(
            total_tables=1,
            total_columns=3,
            anchored_tables_pct=100.0,
            covered_columns_pct=100.0,
            high_conf_fks_wired=0,
            composite_fks_wired=0,
            self_hierarchies_wired=0,
            ap12_tables_detected=0,
        ),
    )

    # If-Match against missing draft fails closed with REVISION_CONFLICT
    with pytest.raises(OpenDVError) as miss_exc:
        save_staged_glossary_draft(
            ps,
            "p-gl-rev",
            draft,
            metadata=RevisionMetadata(actor="agent", reason="draft"),
            expected_draft_sha256="0" * 64,
        )
    assert miss_exc.value.error_code == ErrorCode.REVISION_CONFLICT

    save_staged_glossary_draft(
        ps,
        "p-gl-rev",
        draft,
        metadata=RevisionMetadata(actor="agent", reason="draft"),
    )

    # Matching draft_sha256 updates in-place; mismatched fails with REVISION_CONFLICT
    with pytest.raises(OpenDVError) as bad_match:
        save_staged_glossary_draft(
            ps,
            "p-gl-rev",
            draft,
            metadata=RevisionMetadata(actor="human", reason="edit"),
            expected_draft_sha256="1" * 64,
        )
    assert bad_match.value.error_code == ErrorCode.REVISION_CONFLICT

    save_staged_glossary_draft(
        ps,
        "p-gl-rev",
        draft.model_copy(update={"approval_status": "REJECTED", "rejection_feedback": "fix"}),
        metadata=RevisionMetadata(actor="human", reason="reject"),
        expected_draft_sha256=draft_sha,
    )

    # Active lease blocks guarded save_staged_glossary_draft
    rt.claim_lease(
        "p-gl-rev",
        lease_key="active_job_lease:p-gl-rev",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-1",
        holder_pid=os.getpid(),
        process_start_ts=0,
        host_id="local-test",
        ttl_seconds=30,
    )
    with pytest.raises(OpenDVError) as lease_exc:
        save_staged_glossary_draft(
            ps,
            "p-gl-rev",
            draft,
            metadata=RevisionMetadata(actor="human", reason="edit"),
            require_no_active_lease=True,
        )
    assert lease_exc.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    rt.release_lease("p-gl-rev", lease_key="active_job_lease:p-gl-rev", holder_run_id="run-1")

    # Save and clear mutable catalog_descriptions
    desc_bundle = CatalogDescriptionBundle(
        bundle_sha256=sha256_jcs([{"col": "customer_id"}]),
        entries=[
            RawDescriptionEntry(
                source_id="src1",
                table_id="src1:orders",
                column_name="customer_id",
                raw_text="Buyer identifier",
                origin="catalog_comment",
                origin_locator="orders.customer_id",
            )
        ],
    )
    save_catalog_descriptions(ps, "p-gl-rev", "src1", desc_bundle)
    assert "src1" in list_catalog_description_bundles(ps, "p-gl-rev")
    assert clear_catalog_descriptions(ps, "p-gl-rev", "src1") == 1
    assert list_catalog_description_bundles(ps, "p-gl-rev") == {}

    # Pin v0001 and verify confirm v0002
    next_k, prev_id, prev_sha = next_pinned_glossary_key([])
    assert (next_k, prev_id, prev_sha) == ("v0001", None, None)
    pin1 = PinnedGlossaryRevision(
        rev_key="v0001",
        glossary_sha256=draft_sha,
        parent_sha256=None,
        approved_by="steward",
        approved_at_utc="2026-11-28T00:00:00Z",
        provenance="imported_unverified",
        yaml_text=_SAMPLE_GLOSSARY_YAML,
        term_count=3,
    )
    pin1_rev_id = save_pinned_glossary(
        ps,
        "p-gl-rev",
        pin1,
        parent_rev_id=None,
        metadata=RevisionMetadata(actor="human", reason="pin"),
    )
    envs_after_pin1 = list_pinned_glossary_envelopes(ps, "p-gl-rev")
    assert [e.revision_id for e in envs_after_pin1] == [pin1_rev_id]

    with pytest.raises(OpenDVError) as bad_cfm:
        confirm_imported_glossary_rev(
            ps,
            "p-gl-rev",
            expected_glossary_sha256="9" * 64,
            confirmed_by="steward",
        )
    assert bad_cfm.value.error_code == ErrorCode.REVISION_CONFLICT

    pin2 = confirm_imported_glossary_rev(
        ps,
        "p-gl-rev",
        expected_glossary_sha256=draft_sha,
        confirmed_by="local-steward",
    )
    assert pin2.rev_key == "v0002"
    assert pin2.provenance == "local_steward_pinned"
    assert pin2.parent_sha256 == draft_sha
    assert [p.rev_key for p in list_pinned_glossaries(ps, "p-gl-rev")] == [
        "v0001",
        "v0002",
    ]
    latest = get_latest_pinned_glossary(ps, "p-gl-rev")
    assert latest is not None and latest.rev_key == "v0002"


def test_bundle_roundtrip_pinned_glossaries_descriptions_and_security(tmp_path: Path) -> None:
    svc_exp = _make_projects_svc(tmp_path / "exp")
    svc_exp.init_project(
        ProjectInitReq(project_id="p-bnd", domain_namespace="retail", domain_mode="glossary")
    )
    ps = svc_exp.project_service
    tbl_prof = TableProfile(
        table_id="s1:orders",
        table_name="orders",
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name="cust_id",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                null_ratio=0.0,
                distinct_count_est=10,
            )
        ],
    )
    prof = SourceProfile(
        source_id="s1",
        schema_fingerprint="a" * 64,
        table_count=1,
        tables=[tbl_prof],
    )
    commit_source_mutation(
        ps,
        project_id="p-bnd",
        source_id="s1",
        kind="domain_note",
        uri_or_filename="notes.md",
        binary_sha256=None,
        cfg=ConnectorConfigPayload(
            adapter_id="domain_note", display_name="domain_note", uri_or_path="notes.md"
        ),
        status="READY_OFFLINE",
        profile=prof,
        doc_map=None,
        tables_index=[
            TableIndexEntry(
                source_id="s1",
                table_id="s1:orders",
                table_name="orders",
                col_count=1,
                pii_col_count=0,
                badge="NEW",
                cluster_id="c0",
            )
        ],
        approved_scan_pages=[],
        req_wave_id=None,
        reason="test_bnd_src",
    )
    g_sha = hashlib.sha256(_SAMPLE_GLOSSARY_YAML.encode("utf-8")).hexdigest()
    pin1 = PinnedGlossaryRevision(
        rev_key="v0001",
        glossary_sha256=g_sha,
        parent_sha256=None,
        approved_by="steward",
        approved_at_utc="2026-11-28T00:00:00Z",
        provenance="local_steward_pinned",
        yaml_text=_SAMPLE_GLOSSARY_YAML,
        term_count=3,
    )
    save_pinned_glossary(
        ps,
        "p-bnd",
        pin1,
        parent_rev_id=None,
        metadata=RevisionMetadata(actor="human", reason="pin_v1"),
    )
    save_catalog_descriptions(
        ps,
        "p-bnd",
        "s1",
        CatalogDescriptionBundle(
            bundle_sha256=sha256_jcs([{"table": "orders"}]),
            entries=[
                RawDescriptionEntry(
                    source_id="s1",
                    table_id="s1:orders",
                    column_name="cust_id",
                    raw_text="Customer key",
                    origin="catalog_comment",
                    origin_locator="orders.cust_id",
                )
            ],
        ),
    )
    rcpt = GroundingReceipt(
        receipt_id="grnd_gloss_1",
        target_kind="column",
        table_id="s1:orders",
        source_column="cust_id",
        schema_fingerprint="a" * 64,
        standard_uri="urn:opendv:glossary:customer",
        reference_pack_id="glossary",
        reference_pack_sha256=g_sha,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.9100"),
        provenance="server_verified",
        knowledge_source_kind="pinned_glossary",
    )
    rcpt_payload = rcpt.model_dump(mode="json")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="p-bnd",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rcpt-grnd-1",
                    kind=ArtifactKind.GROUNDING_RECEIPT,
                    key="grnd_gloss_1",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(rcpt_payload),
                    payload=rcpt_payload,
                    metadata=RevisionMetadata(actor="system", reason="test_rcpt"),
                )
            ],
        )
    )

    zip_path = tmp_path / "p-bnd.opendv.zip"
    export_project_bundle(
        svc_exp.project_service, svc_exp.runtime_store, "p-bnd", zip_path, mode="core_project_state"
    )
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "artifacts/project_glossary.json" in names
        assert "artifacts/catalog_descriptions.json" in names

    svc_imp = _make_projects_svc(tmp_path / "imp")
    report = import_project_bundle(
        svc_imp.project_service,
        svc_imp.runtime_store,
        zip_path,
        secret_store=svc_imp.secret_store,
    )
    assert "grnd_gloss_1" in report.unverified_receipt_ids
    imp_proj = svc_imp.get_project("p-bnd")
    assert imp_proj.settings_snapshot.domain_mode == "glossary"
    imp_pins = list_pinned_glossaries(svc_imp.project_service, "p-bnd")
    assert len(imp_pins) == 1 and imp_pins[0].provenance == "imported_unverified"
    assert "s1" in list_catalog_description_bundles(svc_imp.project_service, "p-bnd")

    # Tampered glossary hash or YAML anchor fails closed
    bad_zip = tmp_path / "tampered.opendv.zip"
    anchor_yaml = "version: 1\ntmp: &a\n  x: 1\nterms: {}\n"
    anchor_sha = hashlib.sha256(anchor_yaml.encode("utf-8")).hexdigest()
    with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(bad_zip, "w") as zout:
        raw_pins = json.loads(zin.read("artifacts/project_glossary.json").decode("utf-8"))
        raw_pins[0]["payload"]["yaml_text"] = anchor_yaml
        raw_pins[0]["payload"]["glossary_sha256"] = anchor_sha
        if "content_sha256" in raw_pins[0]:
            raw_pins[0]["content_sha256"] = sha256_jcs(raw_pins[0]["payload"])
        new_pins_bytes = dumps_jcs_bytes(raw_pins) + b"\n"
        manifest = BundleManifest.model_validate_json(zin.read("manifest.json").decode("utf-8"))
        manifest.entries["artifacts/project_glossary.json"] = manifest.entries[
            "artifacts/project_glossary.json"
        ].model_copy(
            update={
                "sha256": hashlib.sha256(new_pins_bytes).hexdigest(),
                "uncompressed_bytes": len(new_pins_bytes),
            }
        )
        for item in zin.infolist():
            if item.filename == "artifacts/project_glossary.json":
                zout.writestr(item.filename, new_pins_bytes)
            elif item.filename == "manifest.json":
                zout.writestr(item.filename, dumps_jcs_bytes(manifest.model_dump(mode="json")) + b"\n")
            else:
                zout.writestr(item.filename, zin.read(item.filename))

    with pytest.raises(OpenDVError) as sec_exc:
        import_project_bundle(
            svc_imp.project_service,
            svc_imp.runtime_store,
            bad_zip,
            secret_store=svc_imp.secret_store,
            conflict="rename",
        )
    assert sec_exc.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_knowledge_source_rescoring_and_human_deltas() -> None:
    g_src = GlossaryKnowledgeSource(glossary_text=_SAMPLE_GLOSSARY_YAML)
    g_sha = g_src.metadata.sha256
    concept = CanonicalBusinessConcept(
        concept_uri="urn:retail:Customer",
        concept_name="Customer",
        description="Customer entity",
        key_authority_tier="TIER_3_LOCAL_SCOPED",
        attributes=[
            ConceptAttribute(
                name="cust_id",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=False,
                is_business_key=True,
                is_pii=False,
            )
        ],
        external_mappings=[
            ExternalMapping(
                standard_uri="urn:opendv:glossary:customer",
                reference_pack_id="glossary",
                reference_pack_sha256="",
                mapping_type="skos:exactMatch",
                confidence=Decimal("0.5000"),
                grounding_receipt_id="rcpt-1",
            )
        ],
        table_bindings=[
            ConceptTableBinding(source_id="s1", table_id="s1:orders", col_name="cust_id")
        ],
    )

    rescored = rescore_concept(concept, g_src, clear_receipts=True)
    assert rescored.external_mappings[0].confidence > Decimal("0.0000")
    assert rescored.external_mappings[0].reference_pack_sha256 == g_sha
    assert rescored.external_mappings[0].grounding_receipt_id is None

    # Absent entry_id zeroes confidence without overwriting reference_pack_sha256
    absent_map = ExternalMapping(
        standard_uri="urn:opendv:glossary:nonexistent",
        reference_pack_id="glossary",
        reference_pack_sha256="custom-sha",
        mapping_type="skos:closeMatch",
        confidence=Decimal("0.8800"),
    )
    absent_rescored = rescore_mapping(concept, absent_map, g_src)
    assert absent_rescored.confidence == Decimal("0.0000")
    assert absent_rescored.reference_pack_sha256 == "custom-sha"

    # OverlayKnowledgeSource + human delta ops + RepinExternalMapping with replaces_uris
    class _RepinAwareGlossary(GlossaryKnowledgeSource):
        def get_item(self, entry_id: str) -> object | None:
            item = super().get_item(entry_id)
            if item is not None and entry_id == "urn:opendv:glossary:customer_v2":
                return item.model_copy(update={"replaces_uris": ["urn:opendv:glossary:customer"]})
            return item

    repin_src = _RepinAwareGlossary(glossary_text=_SAMPLE_GLOSSARY_YAML)
    overlay = OverlayKnowledgeSource(base_source=repin_src)
    base_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="retail",
        concepts=[rescored],
    )
    updated_ont = compile_and_apply_deltas(
        base_ont,
        [
            RenameConcept(
                concept_uri="urn:retail:Customer",
                new_concept_name="Client Account",
                rationale="Human rename",
            ),
            RepinExternalMapping(
                concept_uri="urn:retail:Customer",
                standard_uri="urn:opendv:glossary:customer_v2",
                reference_pack_id="glossary",
                reference_pack_sha256=g_sha,
                mapping_type="skos:exactMatch",
                replaced_standard_uri="urn:opendv:glossary:customer",
                rationale="Repin to customer_v2",
            ),
        ],
        actor="human",
        matcher=overlay,
    )
    upd_c = updated_ont.concepts[0]
    assert upd_c.concept_name == "Client Account"
    assert upd_c.external_mappings[0].standard_uri == "urn:opendv:glossary:customer_v2"
    assert upd_c.external_mappings[0].confidence > Decimal("0.0000")

    # Direct apply_human_delta_op coverage for RemoveSynonym & RemoveTableBinding
    c_dict = {upd_c.concept_uri: upd_c.model_copy(update={"synonyms": ["client"]})}
    apply_human_delta_op(
        RemoveSynonym(concept_uri=upd_c.concept_uri, synonym="client", rationale="prune"),
        concepts=c_dict,
        rels={},
        enums={},
        namespace="retail",
        locks=[],
        locked_hubs=set(),
        locked_links=set(),
        bm25=overlay,
    )
    assert c_dict[upd_c.concept_uri].synonyms == []
    apply_human_delta_op(
        RemoveTableBinding(
            concept_uri=upd_c.concept_uri,
            source_id="s1",
            table_id="s1:orders",
            col_name="cust_id",
            rationale="unbind",
        ),
        concepts=c_dict,
        rels={},
        enums={},
        namespace="retail",
        locks=[],
        locked_hubs=set(),
        locked_links=set(),
        bm25=overlay,
    )
    assert c_dict[upd_c.concept_uri].table_bindings == []

    # reconcile_yaml_ontology rejects imported_unverified receipt bindings
    unverified_rcpt = GroundingReceipt(
        receipt_id="rcpt_unverified",
        target_kind="column",
        table_id="s1:orders",
        source_column="cust_id",
        schema_fingerprint="a" * 64,
        standard_uri="urn:opendv:glossary:customer_v2",
        reference_pack_id="glossary",
        reference_pack_sha256=g_sha,
        mapping_type="skos:exactMatch",
        confidence=upd_c.external_mappings[0].confidence,
        provenance="imported_unverified",
        knowledge_source_kind="pinned_glossary",
    )
    cand_with_unv = base_ont.model_copy(
        update={
            "concepts": [
                upd_c.model_copy(
                    update={
                        "external_mappings": [
                            upd_c.external_mappings[0].model_copy(
                                update={"grounding_receipt_id": "rcpt_unverified"}
                            )
                        ]
                    }
                )
            ]
        }
    )
    prof = SourceProfile(
        source_id="s1",
        schema_fingerprint="a" * 64,
        table_count=1,
        tables=[
            TableProfile(
                table_id="s1:orders",
                table_name="orders",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="cust_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        null_ratio=0.0,
                        distinct_count_est=10,
                    )
                ],
            )
        ],
    )
    with pytest.raises(OpenDVError) as rec_exc:
        reconcile_yaml_ontology(
            base_ont,
            cand_with_unv,
            g_src,
            receipts_by_id={"rcpt_unverified": unverified_rcpt},
            profiles=[prof],
        )
    assert rec_exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
