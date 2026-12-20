"""UAT-V25-SVC-05 tests for .opendv.zip security guards, cross-OS import/export, and offline V4/Step 7."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import types
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from opendv.models import (
    AuditLogRecord,
    BusinessKeyPart,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    ColumnProfile,
    ConnectorConfigPayload,
    DecimalType,
    DocumentCitationRef,
    DocumentMap,
    ErrorCode,
    ExternalMcpReceipt,
    GraphAOntology,
    IRField,
    LinkParticipantSpec,
    LoadSemanticsSpec,
    OcrPageReceipt,
    OpenDVError,
    PageMapSpec,
    PhysicalLayoutHints,
    ProjectSettingsSnapshot,
    RevisionMetadata,
    SecretPrecedence,
    SeedRecordsSpec,
    SourceBindingSpec,
    SourceProfile,
    SourceSummary,
    TableProfile,
    sha256_jcs,
)
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    SourceMutation,
    WavePinOp,
    WaveRecord,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service.bundles import (
    export_project_bundle,
    import_project_bundle,
)
from opendv.service.bundles import importer as bundle_importer
from opendv.service.bundles._bundle_validate import make_revision_id
from opendv.storage.local_runner import execute_readonly_query, materialize_duckdb_local
from opendv.verifier._v4_unstructured import compute_canonical_text_sha256, verify_v4_unstructured
from opendv.verifier.ports import VerifierContext
from tests.helpers.archive_builder import ArchiveFixtureBuilder


class _LocalSecretStore:
    """Lightweight in-memory secret store double for bundle tests."""

    def __init__(self, secrets: dict[str, str] | None = None) -> None:
        self._secrets = dict(secrets or {})

    def get_secret(
        self,
        key: str,
        *,
        project_precedence: SecretPrecedence | None = None,
        cli_env_first: bool = False,
    ) -> str | None:
        _ = (project_precedence, cli_env_first)
        return self._secrets.get(key)


def _make_bundle_env(opendv_home: Path) -> tuple[ProjectService, SqliteProjectStore, SqliteRuntimeStore]:
    """Instantiate isolated ProjectService + SqliteProjectStore + SqliteRuntimeStore."""
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home)
    svc = ProjectService(proj_store, rt_store, opendv_home=opendv_home, sweep_on_init=False)
    return svc, proj_store, rt_store


def _make_sample_ir(project_id: str, doc_sha: str, quote: str) -> CertifiedVaultIR:
    hints = PhysicalLayoutHints()
    return CertifiedVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[],
        staging_views=[],
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_account",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src_db:accounts",
                        col_name="account_id",
                        source_id="src_db",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="IBOR",
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_account", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=3, name="account_id", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                    IRField(field_id=4, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=5, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                physical_hints=hints,
            )
        ],
        links=[
            CertifiedLinkSpec(
                link_name="lnk_doc_claim",
                link_kind="UNSTRUCTURED_EXTRACTION_LINK",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_account",
                        role_name="account",
                        fk_col_name="hk_account",
                        source_col_names=["account_id"],
                    )
                ],
                load_semantics=LoadSemanticsSpec(
                    source_table_id="src_doc:doc",
                    require_review_status="APPROVED",
                ),
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_doc",
                        table_id="src_doc:doc",
                        col_mappings={"account_id": "account_id"},
                        load_semantics=LoadSemanticsSpec(
                            source_table_id="src_doc:doc",
                            require_review_status="APPROVED",
                        ),
                        doc_citations=[
                            DocumentCitationRef(
                                doc_id="src_doc",
                                page_number=1,
                                verbatim_quote=quote,
                                occurrence=1,
                                char_start=0,
                                char_end=len(quote),
                                content_sha256=doc_sha,
                            )
                        ],
                    )
                ],
                columns=[
                    IRField(field_id=1, name="hk_doc_claim", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="hk_account", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=3, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                physical_hints=hints,
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_doc_claim_prov",
                sat_kind="AI_PROVENANCE_SATELLITE",
                parent_name="lnk_doc_claim",
                source_id="src_doc",
                source_table_id="src_doc:doc",
                attributes=[
                    {"name": "extractor_version", "logical_type": "UTF8_STRING", "nullable": False, "is_pii": False},
                    {"name": "prompt_or_rule_id", "logical_type": "UTF8_STRING", "nullable": False, "is_pii": False},
                    {"name": "confidence_score", "logical_type": DecimalType(precision=5, scale=4), "nullable": False, "is_pii": False},
                    {"name": "review_status", "logical_type": "UTF8_STRING", "nullable": False, "is_pii": False},
                    {"name": "citation_span", "logical_type": "JSON_DOCUMENT", "nullable": False, "is_pii": False},
                    {"name": "source_doc_id", "logical_type": "UTF8_STRING", "nullable": False, "is_pii": False},
                ],
                columns=[
                    IRField(field_id=1, name="hk_doc_claim", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
                    IRField(field_id=3, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
                    IRField(field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                ],
                physical_hints=hints,
            )
        ],
        seed_records=SeedRecordsSpec(),
    )


def _seed_project(project_service: ProjectService, pid: str = "am-ibor-2026") -> tuple[str, str]:
    now = datetime.now(tz=UTC).isoformat()
    quote = "Custody account voting policy"
    doc_sha = compute_canonical_text_sha256(quote)

    db_bytes = b"SQLite format 3\x00dummy"
    db_sha = hashlib.sha256(db_bytes).hexdigest()

    prof_db = SourceProfile(
        source_id="src_db",
        schema_fingerprint="fp1",
        table_count=1,
        tables=[
            TableProfile(
                table_id="src_db:accounts",
                table_name="accounts",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="account_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        null_ratio=0.0,
                        distinct_count_est=10,
                        sample_values=["ACC-1"],
                    )
                ],
            )
        ],
    )
    prof_doc = SourceProfile(source_id="src_doc", schema_fingerprint="fp2", table_count=0, tables=[])
    doc_map = DocumentMap(
        doc_id="src_doc",
        filename="guide.pdf",
        format="pdf",
        page_count=1,
        approved_scan_pages=[1],
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=len(quote),
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=doc_sha,
            )
        ],
    )
    prof_dbx = SourceProfile(source_id="src_dbx", schema_fingerprint="fp3", table_count=0, tables=[])
    ir = _make_sample_ir(pid, doc_sha, quote)
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="asset_management")
    mcp_rec = ExternalMcpReceipt(
        receipt_id="mcp-r1",
        server_id="ext_doc",
        tool_name="read_clause",
        doc_id="src_doc",
        page_number=1,
        args_sha256="a" * 64,
        content_sha256="b" * 64,
        masked_excerpt="Clean excerpt",
    )
    ocr_rec = OcrPageReceipt(
        receipt_id="ocr-r1",
        doc_id="src_doc",
        page_number=1,
        ocr_text_masked=quote,
        content_sha256=doc_sha,
        ocr_box_count=3,
    )
    audit_rec = AuditLogRecord(event_type="INIT", actor="human", step="step1", summary="Created")

    sys_meta = RevisionMetadata(actor="system", reason="seed")
    sources = [
        SourceMutation(
            action="upsert",
            source_id="src_db",
            kind="sqlite",
            uri_or_filename="ibor.sqlite",
            binary_sha256=db_sha,
            connector_config=ConnectorConfigPayload(
                adapter_id="sqlite", display_name="SQLite", uri_or_path="ibor.sqlite"
            ).model_dump(mode="json"),
            status="READY_OFFLINE",
            table_count=1,
            page_count=0,
            tables_index=[],
            approved_scan_pages=[],
            attached_at=now,
        ),
        SourceMutation(
            action="upsert",
            source_id="src_doc",
            kind="pdf",
            uri_or_filename="guide.pdf",
            binary_sha256="deadbeef" * 8,
            connector_config=ConnectorConfigPayload(
                adapter_id="pdf", display_name="PDF", uri_or_path="guide.pdf"
            ).model_dump(mode="json"),
            status="READY_OFFLINE",
            table_count=0,
            page_count=1,
            tables_index=[],
            approved_scan_pages=[1],
            attached_at=now,
        ),
        SourceMutation(
            action="upsert",
            source_id="src_dbx",
            kind="databricks_uc",
            uri_or_filename="dbc://host",
            binary_sha256=None,
            connector_config=ConnectorConfigPayload(
                adapter_id="databricks_uc",
                display_name="Databricks",
                uri_or_path="https://dbc.example.com",
                secret_refs=["DATABRICKS_TOKEN"],
            ).model_dump(mode="json"),
            status="READY_OFFLINE",
            table_count=0,
            page_count=0,
            tables_index=[],
            approved_scan_pages=[],
            attached_at=now,
        ),
    ]
    artifacts = [
        ArtifactWriteOp(
            revision_id="att-src_db-seed",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key="src_db",
            wave_id="wave-1",
            content_sha256=db_sha,
            attachment_bytes=db_bytes,
            attachment_filename="ibor.sqlite",
            metadata=sys_meta,
        ),
        ArtifactWriteOp(
            revision_id=make_revision_id("source_profile", "src_db", prof_db),
            kind=ArtifactKind.SOURCE_PROFILE,
            key="src_db",
            wave_id="wave-1",
            content_sha256=sha256_jcs(prof_db),
            payload=prof_db.model_dump(mode="json"),
            metadata=sys_meta,
        ),
        ArtifactWriteOp(
            revision_id=make_revision_id("source_profile", "src_doc", prof_doc),
            kind=ArtifactKind.SOURCE_PROFILE,
            key="src_doc",
            wave_id="wave-1",
            content_sha256=sha256_jcs(prof_doc),
            payload=prof_doc.model_dump(mode="json"),
            metadata=sys_meta,
        ),
        ArtifactWriteOp(
            revision_id=make_revision_id("document_map", "src_doc", doc_map),
            kind=ArtifactKind.DOCUMENT_MAP,
            key="src_doc",
            wave_id="wave-1",
            content_sha256=sha256_jcs(doc_map),
            payload=doc_map.model_dump(mode="json"),
            metadata=sys_meta,
        ),
        ArtifactWriteOp(
            revision_id=make_revision_id("source_profile", "src_dbx", prof_dbx),
            kind=ArtifactKind.SOURCE_PROFILE,
            key="src_dbx",
            wave_id="wave-1",
            content_sha256=sha256_jcs(prof_dbx),
            payload=prof_dbx.model_dump(mode="json"),
            metadata=sys_meta,
        ),
        ArtifactWriteOp(
            revision_id="rev-1",
            kind=ArtifactKind.ONTOLOGY,
            key="v1.0.0",
            wave_id="wave-1",
            content_sha256=sha256_jcs(ont),
            payload=ont.model_dump(mode="json"),
            metadata=RevisionMetadata(actor="human", reason="init"),
        ),
        ArtifactWriteOp(
            revision_id="wave-1",
            kind=ArtifactKind.VAULT_IR,
            key="W001",
            wave_id="wave-1",
            content_sha256=sha256_jcs(ir),
            payload=ir.model_dump(mode="json"),
            metadata=RevisionMetadata(actor="agent", reason="certify"),
        ),
        ArtifactWriteOp(
            revision_id="mcp-r1",
            kind=ArtifactKind.MCP_RECEIPT,
            key="mcp-r1",
            run_id="r1",
            content_sha256=sha256_jcs(mcp_rec),
            payload=mcp_rec.model_dump(mode="json"),
            metadata=sys_meta,
            deactivate_prior_active=False,
        ),
        ArtifactWriteOp(
            revision_id="ocr-r1",
            kind=ArtifactKind.OCR_RECEIPT,
            key="ocr-r1",
            wave_id="wave-1",
            run_id="r1",
            content_sha256=sha256_jcs(ocr_rec),
            payload=ocr_rec.model_dump(mode="json"),
            metadata=sys_meta,
            deactivate_prior_active=False,
        ),
        ArtifactWriteOp(
            revision_id="aud-seed-1",
            kind=ArtifactKind.AUDIT_LOG,
            key="aud-seed-1",
            content_sha256=sha256_jcs(audit_rec),
            payload=audit_rec.model_dump(mode="json"),
            metadata=RevisionMetadata(actor="human", reason="Created"),
            deactivate_prior_active=False,
        ),
    ]
    wave1 = WaveRecord(
        wave_id="wave-1",
        wave_number=1,
        status="OPEN",
        certification_status="CERTIFIED",
        ontology_rev_id="rev-1",
        active_vault_ir_rev_id="wave-1",
        created_at=now,
        updated_at=now,
    )
    pins = [
        WavePinOp(wave_id="wave-1", revision_id="rev-1", role="ontology"),
        WavePinOp(wave_id="wave-1", revision_id="wave-1", role="vault_ir"),
        WavePinOp(wave_id="wave-1", revision_id="att-src_db-seed", role="source_attachment", source_id="src_db"),
    ]
    project_service.replace_project(
        pid,
        "asset_management",
        ProjectSettingsSnapshot(),
        waves=[wave1],
        pins=pins,
        sources=sources,
        artifacts=artifacts,
        allow_new=True,
    )
    return doc_sha, quote


@pytest.mark.parametrize(
    ("attack_name", "expected_code"),
    [
        ("zip_slip", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("backslash", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("unc", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("drive_prefix", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("leading_slash", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("ads", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("control_char", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("symlink", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("reparse_linux_sys", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("reparse_win_sys", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("device_node", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("reserved_name", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("trailing_dot_space", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("short_name_8_3", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("nfc_casefold", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("entry_overflow", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("zip_bomb_ratio", ErrorCode.ARCHIVE_SECURITY_VIOLATION),
        ("size_overflow_250mb", ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED),
        ("hash_tamper", ErrorCode.BUNDLE_HASH_MISMATCH),
    ],
)
def test_malicious_archives_fail_with_zero_extracted_files(
    tmp_path: Path, attack_name: str, expected_code: ErrorCode
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    opendv_home = tmp_path / "ws"
    projects_root = opendv_home / "projects"
    projects_root.mkdir(parents=True)
    svc, _, rt_store = _make_bundle_env(opendv_home)
    secrets = _LocalSecretStore()

    if attack_name == "zip_slip":
        zpath = builder.build_custom_zipinfo_attack("slip.zip", member_name="../evil.txt")
    elif attack_name == "backslash":
        zpath = builder.build_custom_zipinfo_attack("bs.zip", member_name="sub\\evil.txt")
    elif attack_name == "unc":
        zpath = builder.build_custom_zipinfo_attack("unc.zip", member_name="//srv/share/x.txt")
    elif attack_name == "drive_prefix":
        zpath = builder.build_custom_zipinfo_attack("drv.zip", member_name="C:evil.txt")
    elif attack_name == "leading_slash":
        zpath = builder.build_custom_zipinfo_attack("abs.zip", member_name="/etc/passwd")
    elif attack_name == "ads":
        zpath = builder.build_custom_zipinfo_attack("ads.zip", member_name="a.txt:Zone.Identifier")
    elif attack_name == "control_char":
        zpath = builder.build_custom_zipinfo_attack("ctrl.zip", member_name="bad\x07.txt")
    elif attack_name == "symlink":
        zpath = builder.build_symlink_attack()
    elif attack_name == "reparse_linux_sys":
        zpath = builder.build_reparse_attack("rep_linux.zip", create_system=3)
    elif attack_name == "reparse_win_sys":
        zpath = builder.build_reparse_attack("rep_win.zip", create_system=0)
    elif attack_name == "device_node":
        zpath = builder.build_device_node_attack()
    elif attack_name == "reserved_name":
        zpath = builder.build_custom_zipinfo_attack("res.zip", member_name="sources/con.txt")
    elif attack_name == "trailing_dot_space":
        zpath = builder.build_custom_zipinfo_attack("trail.zip", member_name="sources/bad. ")
    elif attack_name == "short_name_8_3":
        zpath = builder.build_custom_zipinfo_attack("short.zip", member_name="sources/PROGRA~1.txt")
    elif attack_name == "nfc_casefold":
        zpath = builder.build_nfc_casefold_collision()
    elif attack_name == "entry_overflow":
        zpath = builder.build_entry_count_overflow()
    elif attack_name == "zip_bomb_ratio":
        zpath = builder.build_zip_bomb_ratio()
    elif attack_name == "size_overflow_250mb":
        zpath = builder.build_size_overflow_250mb()
    else:
        zpath = builder.build_hash_tamper()

    with pytest.raises(OpenDVError) as exc_info:
        import_project_bundle(svc, rt_store, zpath, secret_store=secrets, projects_root=projects_root)

    assert exc_info.value.error_code == expected_code
    assert list(projects_root.iterdir()) == []
    assert svc.list_projects() == []


def test_core_bundle_roundtrip_offline_v4_and_step7_zero_row(tmp_path: Path) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)

    out_zip = tmp_path / "exports" / "am-ibor-2026.core.opendv.zip"
    _, manifest = export_project_bundle(
        src_svc,
        src_rt,
        "am-ibor-2026",
        out_zip,
        mode="core_project_state",
    )
    assert out_zip.stat().st_size < 50_000
    assert "artifacts/external_mcp_receipts.jsonl" in manifest.entries
    assert "artifacts/ocr_receipts.jsonl" in manifest.entries
    assert "artifacts/audit.jsonl" in manifest.entries
    assert "artifacts/source_profiles.json" in manifest.entries
    assert "artifacts/ontology.json" in manifest.entries
    assert "artifacts/vault_ir.json" in manifest.entries
    assert "waves.json" in manifest.entries
    assert "sources.json" in manifest.entries
    assert all(not name.endswith((".sqlite", ".duckdb")) for name in manifest.entries)

    dst_home = tmp_path / "dst_ws"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_secrets = _LocalSecretStore(secrets={})  # Missing DATABRICKS_TOKEN
    dst_projects_root = dst_home / "projects"
    report = import_project_bundle(
        dst_svc, dst_rt, out_zip, secret_store=dst_secrets, projects_root=dst_projects_root
    )

    assert report.project_id == "am-ibor-2026"
    assert report.resolved_conflict == "none"
    assert set(report.readiness_flags) == {
        "READY_OFFLINE",
        "NEEDS_LOCAL_SECRET_BINDING",
        "METADATA_ONLY_BINARY_ABSENT",
    }
    assert report.missing_secret_refs == ["DATABRICKS_TOKEN"]
    assert "src_db" in report.missing_source_ids
    assert "mcp-r1" in report.unverified_receipt_ids
    assert "producer-asserted" in report.audit_claim_notice

    # Step 6 V4 stored-digest verification succeeds offline when metadata_only_binary_absent=True
    ir_env = dst_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.VAULT_IR, key="W001")
    imported_ir = CertifiedVaultIR.model_validate(ir_env.payload)
    dm_env = dst_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.DOCUMENT_MAP, key="src_doc")
    dm = DocumentMap.model_validate(dm_env.payload)
    v4_diags = verify_v4_unstructured(
        imported_ir,
        VerifierContext(
            ontology=GraphAOntology(ontology_version="1.0.0", domain_namespace="asset_management"),
            document_maps=[dm],
            metadata_only_binary_absent=True,
        ),
    )
    assert v4_diags == []

    # Step 7 zero-row DDL succeeds with metadata_only=True, while metadata_only=False fails absent binary
    step7_dir = dst_rt.runtime_project_dir("am-ibor-2026") / "targets" / "duckdb_local"
    mig_resp = materialize_duckdb_local(imported_ir, step7_dir, metadata_only=True)
    assert mig_resp.verified is True
    assert mig_resp.rows_loaded == 0
    assert (step7_dir / "am-ibor-2026.duckdb").is_file()

    from opendv.storage.local_runner import SourceAttachment

    with pytest.raises(OpenDVError) as exc_absent:
        materialize_duckdb_local(
            imported_ir,
            step7_dir,
            attachments=[
                SourceAttachment(
                    source_id="src_db",
                    kind="sqlite",
                    path=dst_projects_root / "am-ibor-2026" / "sources" / "src_db" / "ibor.sqlite",
                )
            ],
            metadata_only=False,
        )
    assert exc_absent.value.error_code == ErrorCode.SOURCE_BINARY_ABSENT


def test_full_demo_zip_stored_conflict_fail_rename_replace(tmp_path: Path) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "ws1")
    _seed_project(src_svc)

    ir_env = src_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.VAULT_IR, key="W001")
    wave_ir = CertifiedVaultIR.model_validate(ir_env.payload)
    duck_dir = src_rt.runtime_project_dir("am-ibor-2026") / "targets" / "duckdb_local"
    materialize_duckdb_local(wave_ir, duck_dir, metadata_only=True)

    full_zip = tmp_path / "am-ibor-2026.full_demo.opendv.zip"
    export_project_bundle(
        src_svc,
        src_rt,
        "am-ibor-2026",
        full_zip,
        mode="full_demo",
    )
    with zipfile.ZipFile(full_zip, "r") as zf:
        db_info = zf.getinfo("targets/duckdb_local/am-ibor-2026.duckdb")
        assert db_info.compress_type == zipfile.ZIP_STORED

    dst_home = tmp_path / "ws2"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    dst_root = dst_home / "projects"

    rep1 = import_project_bundle(
        dst_svc, dst_rt, full_zip, secret_store=dst_secrets, projects_root=dst_root
    )
    assert rep1.project_id == "am-ibor-2026"
    assert rep1.missing_secret_refs == []

    # conflict=fail raises PROJECT_ID_CONFLICT
    with pytest.raises(OpenDVError) as exc_conf:
        import_project_bundle(
            dst_svc,
            dst_rt,
            full_zip,
            secret_store=dst_secrets,
            projects_root=dst_root,
            conflict="fail",
        )
    assert exc_conf.value.error_code == ErrorCode.PROJECT_ID_CONFLICT

    # conflict=rename renames project_id, .duckdb filename, and CertifiedVaultIR.project_id
    rep_ren = import_project_bundle(
        dst_svc,
        dst_rt,
        full_zip,
        secret_store=dst_secrets,
        projects_root=dst_root,
        conflict="rename",
    )
    assert rep_ren.project_id == "am-ibor-2026-copy"
    assert rep_ren.resolved_conflict == "renamed"
    renamed_db = dst_rt.runtime_project_dir("am-ibor-2026-copy") / "targets" / "duckdb_local" / "am-ibor-2026-copy.duckdb"
    assert renamed_db.is_file()
    q_res = execute_readonly_query(renamed_db, "SELECT COUNT(*) AS cnt FROM raw_vault.hub_account")
    assert q_res.row_count == 1
    renamed_ir = CertifiedVaultIR.model_validate(
        dst_svc.get_artifact("am-ibor-2026-copy", kind=ArtifactKind.VAULT_IR, key="W001").payload
    )
    assert renamed_ir.project_id == "am-ibor-2026-copy"

    # conflict=replace checks active_job_lease -> PROJECT_JOB_ACTIVE
    lease = dst_svc.claim_job_lease(
        "am-ibor-2026",
        lease_kind="active_job_lease",
        holder_run_id="run-busy",
        ttl_seconds=120,
    )
    with pytest.raises(OpenDVError) as exc_active:
        import_project_bundle(
            dst_svc,
            dst_rt,
            full_zip,
            secret_store=dst_secrets,
            projects_root=dst_root,
            conflict="replace",
        )
    assert exc_active.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    dst_svc.release_job_lease("am-ibor-2026", lease_key=lease.lease_key, holder_run_id="run-busy")
    rep_rep = import_project_bundle(
        dst_svc,
        dst_rt,
        full_zip,
        secret_store=dst_secrets,
        projects_root=dst_root,
        conflict="replace",
    )
    assert rep_rep.resolved_conflict == "replaced"


@pytest.mark.parametrize(
    "nul_member_name",
    [
        "sources/bad\x00.txt",
        "sources/bad\x00../../evil.txt",
    ],
)
def test_nul_byte_orig_filename_smuggling_rejected_with_zero_files(
    tmp_path: Path, nul_member_name: str
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    entries = builder._base_core_entries()
    payload = b"smuggled\n"
    manifest_entries: dict[str, Any] = {}
    zpath = tmp_path / "fixtures" / "nul_smuggle.opendv.zip"

    from opendv.models.json_hasher import dumps_jcs_bytes
    from opendv.models.project import BundleEntryDigest, BundleManifest

    with zipfile.ZipFile(zpath, "w") as zf:
        for name, raw in sorted(entries.items()):
            zf.writestr(name, raw, compress_type=zipfile.ZIP_DEFLATED)
            manifest_entries[name] = BundleEntryDigest(
                sha256=hashlib.sha256(raw).hexdigest(),
                uncompressed_bytes=len(raw),
            )
        # Embed raw NUL in ZipInfo.filename so ZipFile("r") truncates filename to "sources/bad"
        # while retaining full orig_filename=nul_member_name
        nul_info = zipfile.ZipInfo("sources/bad")
        nul_info.filename = nul_member_name
        zf.writestr(nul_info, payload, compress_type=zipfile.ZIP_STORED)
        manifest_entries["sources/bad"] = BundleEntryDigest(
            sha256=hashlib.sha256(payload).hexdigest(),
            uncompressed_bytes=len(payload),
        )
        manifest = BundleManifest(
            bundle_version="2.0",
            mode="core_project_state",
            project_id="am-ibor-2026",
            created_at=datetime.now(tz=UTC).isoformat(),
            source_os="posix",
            entries=manifest_entries,
        )
        zf.writestr(
            "manifest.json",
            dumps_jcs_bytes(manifest.model_dump(mode="json")) + b"\n",
            compress_type=zipfile.ZIP_DEFLATED,
        )

    ws_home = tmp_path / "ws_nul"
    projects_root = ws_home / "projects"
    projects_root.mkdir(parents=True)
    svc, _, rt_store = _make_bundle_env(ws_home)
    secrets = _LocalSecretStore()

    with pytest.raises(OpenDVError) as exc_nul:
        import_project_bundle(svc, rt_store, zpath, secret_store=secrets, projects_root=projects_root)
    assert exc_nul.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(projects_root.iterdir()) == []
    assert svc.list_projects() == []


def test_malformed_revision_prevalidation_and_rollback_leave_zero_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    bad_entries = builder._base_core_entries(
        extra_entries={
            "artifacts/ontology.json": json.dumps(
                [{"key": "v1.0.0", "payload": {"bad": 1}}]
            ).encode("utf-8"),
            "sources/src1/data.bin": b"binary-data",
        }
    )
    bad_zip = builder.build_valid_bundle("bad_rev.opendv.zip", entries=bad_entries)

    # Fresh workspace: fails closed with ARCHIVE_SECURITY_VIOLATION and 0 extracted files
    fresh_home = tmp_path / "fresh_ws"
    fresh_root = fresh_home / "projects"
    svc, _, rt_store = _make_bundle_env(fresh_home)
    secrets = _LocalSecretStore()
    with pytest.raises(OpenDVError) as exc_bad:
        import_project_bundle(svc, rt_store, bad_zip, secret_store=secrets, projects_root=fresh_root)
    assert exc_bad.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert not fresh_root.exists() or list(fresh_root.iterdir()) == []
    assert svc.list_projects() == []

    # Existing project with conflict="replace": must NOT delete existing project on invalid revision
    svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    existing_dir = fresh_root / "am-ibor-2026" / "sources" / "keep"
    existing_dir.mkdir(parents=True, exist_ok=True)
    sentinel_file = existing_dir / "keep.txt"
    sentinel_file.write_text("do-not-delete", encoding="utf-8")

    with pytest.raises(OpenDVError) as exc_rep_bad:
        import_project_bundle(
            svc, rt_store, bad_zip, secret_store=secrets, projects_root=fresh_root, conflict="replace"
        )
    assert exc_rep_bad.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert svc.get_project_view("am-ibor-2026").project_id == "am-ibor-2026"
    assert sentinel_file.read_text(encoding="utf-8") == "do-not-delete"

    # Persistence failure rollback leaves zero orphan project or directory
    good_src_svc, _, good_src_rt = _make_bundle_env(tmp_path / "good_ws")
    _seed_project(good_src_svc)
    good_zip = tmp_path / "good_full.opendv.zip"
    export_project_bundle(
        good_src_svc, good_src_rt, "am-ibor-2026", good_zip, mode="full_demo"
    )

    rollback_home = tmp_path / "rollback_ws"
    rollback_root = rollback_home / "projects"
    fail_svc, _, fail_rt = _make_bundle_env(rollback_home)

    orig_connect = sqlite3.connect

    def _fail_staging_connect(db_arg: object, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        db_str = str(db_arg)
        if ".staging-" in db_str and db_str.endswith("project.sqlite"):
            raise RuntimeError("injected DB write failure")
        return orig_connect(db_arg, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("sqlite3.connect", _fail_staging_connect)
    with pytest.raises(RuntimeError, match="injected DB write failure"):
        import_project_bundle(
            fail_svc, fail_rt, good_zip, secret_store=secrets, projects_root=rollback_root
        )
    assert fail_svc.list_projects() == []
    assert not (rollback_root / "am-ibor-2026").exists()


def test_canonical_duckdb_rename_on_conflict_rename_ignores_legacy_demo_db(
    tmp_path: Path,
) -> None:
    from opendv.models.project import TargetManifest

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "ws_demo")
    _seed_project(src_svc)
    duck_dir = src_rt.runtime_project_dir("am-ibor-2026") / "targets" / "duckdb_local"
    duck_dir.mkdir(parents=True, exist_ok=True)
    proj_db = duck_dir / "am-ibor-2026.duckdb"
    proj_db.write_bytes(b"duckdb-canonical-bytes")
    tm = TargetManifest(
        target_id="duckdb_local",
        last_compiled_wave=1,
        verification_tier="RUNTIME_VERIFIED",
        certification_status="CERTIFIED",
        generated_files=["am-ibor-2026.duckdb"],
    )
    (duck_dir / "target_manifest.json").write_text(tm.model_dump_json(indent=2), encoding="utf-8")

    bundle_zip = tmp_path / "canonical.full_demo.opendv.zip"
    _, manifest = export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", bundle_zip, mode="full_demo"
    )
    assert "targets/duckdb_local/am-ibor-2026.duckdb" in manifest.entries

    dst_home = tmp_path / "dst_demo"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    dst_secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    dst_root = dst_home / "projects"
    report = import_project_bundle(
        dst_svc, dst_rt, bundle_zip, secret_store=dst_secrets, projects_root=dst_root, conflict="rename"
    )
    assert report.project_id == "am-ibor-2026-copy"
    renamed_duck_dir = dst_rt.runtime_project_dir("am-ibor-2026-copy") / "targets" / "duckdb_local"
    assert (renamed_duck_dir / "am-ibor-2026-copy.duckdb").is_file()
    assert not (renamed_duck_dir / "am-ibor-2026.duckdb").exists()
    updated_tm = TargetManifest.model_validate_json(
        (renamed_duck_dir / "target_manifest.json").read_text(encoding="utf-8")
    )
    assert "am-ibor-2026-copy.duckdb" in updated_tm.generated_files


@pytest.mark.parametrize(
    ("entry_name", "entry_payload"),
    [
        ("source_digests.json", b'["not-a-dict"]\n'),
        ("source_digests.json", b'{"src_db": ["not-a-dict"]}\n'),
        ("source_digests.json", b'{"src_db": {"approved_scan_pages": 123}}\n'),
        ("source_digests.json", b'{"src_db": {"approved_scan_pages": [true]}}\n'),
        ("source_digests.json", b'{"src_db": {"binary_sha256": 123}}\n'),
        ("artifacts/source_profiles.json", b"null\n"),
        ("artifacts/source_profiles.json", b"123\n"),
        ("artifacts/document_maps.json", b"null\n"),
        ("artifacts/document_maps.json", b"123\n"),
        ("artifacts/ontology.json", b"null\n"),
        ("artifacts/ontology.json", b"123\n"),
    ],
)
def test_malformed_source_digests_and_list_entries_preserve_existing_on_replace(
    tmp_path: Path, entry_name: str, entry_payload: bytes
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    src = SourceSummary(
        source_id="src_db",
        kind="sqlite",
        uri_or_filename="ibor.sqlite",
        status="READY_OFFLINE",
        table_count=1,
        attached_at=datetime.now(tz=UTC).isoformat(),
    )
    bad_entries = builder._base_core_entries(
        sources=[src],
        extra_entries={
            entry_name: entry_payload,
            "sources/src_db/ibor.sqlite": b"SQLite format 3\x00dummy",
        },
    )
    bad_zip = builder.build_valid_bundle("malformed_meta.opendv.zip", entries=bad_entries)

    ws_home = tmp_path / "ws_malformed"
    projects_root = ws_home / "projects"
    svc, _, rt_store = _make_bundle_env(ws_home)
    svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    existing_dir = projects_root / "am-ibor-2026" / "sources" / "keep"
    existing_dir.mkdir(parents=True, exist_ok=True)
    sentinel_file = existing_dir / "keep.txt"
    sentinel_file.write_text("do-not-delete", encoding="utf-8")
    secrets = _LocalSecretStore()

    with pytest.raises(OpenDVError) as exc_info:
        import_project_bundle(
            svc, rt_store, bad_zip, secret_store=secrets, projects_root=projects_root, conflict="replace"
        )
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert svc.get_project_view("am-ibor-2026").project_id == "am-ibor-2026"
    assert sentinel_file.read_text(encoding="utf-8") == "do-not-delete"
    assert [p.name for p in projects_root.iterdir()] == ["am-ibor-2026"]


def test_conflict_replace_mid_db_failure_restores_disk_sentinel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    good_zip = tmp_path / "good_replace.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", good_zip, mode="full_demo"
    )

    dst_home = tmp_path / "dst_ws"
    projects_root = dst_home / "projects"
    fail_svc, _, fail_rt = _make_bundle_env(dst_home)
    fail_svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    existing_dir = projects_root / "am-ibor-2026" / "sources" / "keep"
    existing_dir.mkdir(parents=True, exist_ok=True)
    sentinel_file = existing_dir / "keep.txt"
    sentinel_file.write_text("do-not-delete", encoding="utf-8")

    orig_connect = sqlite3.connect

    def _boom_connect(db_arg: object, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        db_str = str(db_arg)
        if ".staging-" in db_str and db_str.endswith("project.sqlite"):
            raise RuntimeError("injected DB write failure on replace")
        return orig_connect(db_arg, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("sqlite3.connect", _boom_connect)

    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    with pytest.raises(RuntimeError, match="injected DB write failure on replace"):
        import_project_bundle(
            fail_svc, fail_rt, good_zip, secret_store=secrets, projects_root=projects_root, conflict="replace"
        )

    assert sentinel_file.is_file()
    assert sentinel_file.read_text(encoding="utf-8") == "do-not-delete"
    assert not (projects_root / "am-ibor-2026" / "sources" / "src_db").exists()
    assert [p.name for p in projects_root.iterdir()] == ["am-ibor-2026"]
    assert fail_svc.get_project_view("am-ibor-2026").project_id == "am-ibor-2026"


def _create_dir_link(link_path: Path, target_path: Path) -> None:
    """Create a directory symlink (POSIX) or unprivileged NTFS junction (Windows)."""
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(target_path, link_path, target_is_directory=True)


def _remove_dir_link(link_path: Path) -> None:
    if not os.path.lexists(link_path):
        return
    if sys.platform == "win32" and not link_path.is_symlink():
        os.rmdir(link_path)
    else:
        link_path.unlink()


@pytest.mark.parametrize(
    ("bundle_mode", "conflict", "broken_link"),
    [
        ("core_project_state", "fail", False),
        ("core_project_state", "fail", True),
        ("full_demo", "fail", False),
        ("full_demo", "fail", True),
        ("core_project_state", "replace", True),
        ("full_demo", "replace", True),
    ],
)
def test_preexisting_live_and_broken_dir_links_rejected_across_conflicts_and_modes(
    tmp_path: Path,
    bundle_mode: Literal["core_project_state", "full_demo"],
    conflict: Literal["fail", "replace"],
    broken_link: bool,
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    bundle_zip = tmp_path / f"link_probe_{bundle_mode}.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", bundle_zip, mode=bundle_mode
    )

    outside_dir = tmp_path / "outside_target"
    outside_dir.mkdir(parents=True, exist_ok=True)
    outside_sentinel = outside_dir / "outside.txt"
    outside_sentinel.write_text("outside", encoding="utf-8")

    dst_home = tmp_path / "dst_ws"
    projects_root = dst_home / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)
    target_link = projects_root / "am-ibor-2026"
    _create_dir_link(target_link, outside_dir)
    if broken_link:
        shutil.rmtree(outside_dir)
        assert not target_link.exists()
        assert os.path.lexists(target_link)

    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})

    try:
        with pytest.raises(OpenDVError) as exc_link:
            import_project_bundle(
                dst_svc, dst_rt, bundle_zip, secret_store=secrets, projects_root=projects_root, conflict=conflict
            )
        assert exc_link.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        if not broken_link:
            assert outside_sentinel.read_text(encoding="utf-8") == "outside"
        assert dst_svc.list_projects() == []
        assert [p.name for p in projects_root.iterdir()] == ["am-ibor-2026"]
    finally:
        _remove_dir_link(target_link)


@pytest.mark.parametrize(
    ("jsonl_name", "jsonl_payload"),
    [
        ("artifacts/audit.jsonl", b"123\n"),
        ("artifacts/audit.jsonl", b"null\n"),
        ("artifacts/audit.jsonl", b"[]\n"),
        ("artifacts/audit.jsonl", b'"str"\n'),
        ("artifacts/external_mcp_receipts.jsonl", b"123\n"),
        ("artifacts/external_mcp_receipts.jsonl", b"null\n"),
        ("artifacts/external_mcp_receipts.jsonl", b"[]\n"),
        ("artifacts/ocr_receipts.jsonl", b"123\n"),
    ],
)
def test_non_dict_jsonl_lines_rejected_with_archive_security_violation(
    tmp_path: Path, jsonl_name: str, jsonl_payload: bytes
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    bad_entries = builder._base_core_entries(extra_entries={jsonl_name: jsonl_payload})
    bad_zip = builder.build_valid_bundle("bad_jsonl.opendv.zip", entries=bad_entries)

    ws_home = tmp_path / "ws_jsonl"
    projects_root = ws_home / "projects"
    svc, _, rt_store = _make_bundle_env(ws_home)
    svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    existing_dir = projects_root / "am-ibor-2026" / "sources" / "keep"
    existing_dir.mkdir(parents=True, exist_ok=True)
    sentinel = existing_dir / "keep.txt"
    sentinel.write_text("do-not-delete", encoding="utf-8")
    secrets = _LocalSecretStore()

    with pytest.raises(OpenDVError) as exc_jsonl:
        import_project_bundle(
            svc, rt_store, bad_zip, secret_store=secrets, projects_root=projects_root, conflict="replace"
        )
    assert exc_jsonl.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert sentinel.read_text(encoding="utf-8") == "do-not-delete"
    assert [p.name for p in projects_root.iterdir()] == ["am-ibor-2026"]


@pytest.mark.parametrize("bundle_mode", ["core_project_state", "full_demo"])
def test_preexisting_live_backup_dir_junction_rejected_without_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundle_mode: Literal["core_project_state", "full_demo"],
) -> None:
    import opendv.project.stores.sqlite as sqlite_mod

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    bundle_zip = tmp_path / f"backup_link_{bundle_mode}.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", bundle_zip, mode=bundle_mode
    )

    outside_dir = tmp_path / "outside_backup_target"
    outside_dir.mkdir(parents=True, exist_ok=True)
    outside_sentinel = outside_dir / "outside.txt"
    outside_sentinel.write_text("outside", encoding="utf-8")

    dst_home = tmp_path / "dst_ws"
    projects_root = dst_home / "projects"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    existing_dir = projects_root / "am-ibor-2026" / "sources" / "keep"
    existing_dir.mkdir(parents=True, exist_ok=True)
    sentinel = existing_dir / "keep.txt"
    sentinel.write_text("do-not-delete", encoding="utf-8")

    backup_link = projects_root / ".backup-replace-deadbeefcafe"
    _create_dir_link(backup_link, outside_dir)

    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})

    uuids = iter(
        [
            uuid.UUID("00000000-0000-4000-8000-000000000000"),
            uuid.UUID("11111111-1111-4000-8000-000000000000"),
            uuid.UUID("deadbeef-cafe-4000-8000-000000000000"),
        ]
    )
    monkeypatch.setattr(sqlite_mod.uuid, "uuid4", lambda: next(uuids))

    try:
        with pytest.raises(OpenDVError) as exc_backup:
            import_project_bundle(
                dst_svc, dst_rt, bundle_zip, secret_store=secrets, projects_root=projects_root, conflict="replace"
            )
        assert exc_backup.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert sentinel.read_text(encoding="utf-8") == "do-not-delete"
        assert outside_sentinel.read_text(encoding="utf-8") == "outside"
        assert dst_svc.get_project_view("am-ibor-2026").project_id == "am-ibor-2026"
        assert sorted(p.name for p in projects_root.iterdir()) == [
            ".backup-replace-deadbeefcafe",
            "am-ibor-2026",
        ]
    finally:
        _remove_dir_link(backup_link)


@pytest.mark.parametrize("bundle_mode", ["core_project_state", "full_demo"])
def test_nonexistent_projects_root_under_link_fails_without_creating_dir(
    tmp_path: Path,
    bundle_mode: Literal["core_project_state", "full_demo"],
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    bundle_zip = tmp_path / f"mkdir_link_{bundle_mode}.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", bundle_zip, mode=bundle_mode
    )

    outside_dir = tmp_path / "outside_mkdir"
    outside_dir.mkdir(parents=True, exist_ok=True)
    ws_link = tmp_path / "ws_link"
    _create_dir_link(ws_link, outside_dir)
    projects_root = ws_link / "projects"

    dst_svc, _, dst_rt = _make_bundle_env(ws_link)
    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})

    try:
        with pytest.raises(OpenDVError) as exc_info:
            import_project_bundle(
                dst_svc, dst_rt, bundle_zip, secret_store=secrets, projects_root=projects_root
            )
        assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert not (outside_dir / "projects").exists()
        assert dst_svc.list_projects() == []
    finally:
        _remove_dir_link(ws_link)


@pytest.mark.parametrize(
    ("bundle_mode", "conflict"),
    [
        ("core_project_state", "fail"),
        ("full_demo", "fail"),
        ("core_project_state", "replace"),
        ("full_demo", "replace"),
    ],
)
def test_target_project_dir_preexisting_regular_file_rejected(
    tmp_path: Path,
    bundle_mode: Literal["core_project_state", "full_demo"],
    conflict: Literal["fail", "replace"],
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    bundle_zip = tmp_path / f"file_target_{bundle_mode}.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", bundle_zip, mode=bundle_mode
    )

    dst_home = tmp_path / "dst_ws"
    projects_root = dst_home / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)
    target_file = projects_root / "am-ibor-2026"
    target_file.write_text("keep-file", encoding="utf-8")

    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})

    with pytest.raises(OpenDVError) as exc_info:
        import_project_bundle(
            dst_svc, dst_rt, bundle_zip, secret_store=secrets, projects_root=projects_root, conflict=conflict
        )
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert target_file.read_text(encoding="utf-8") == "keep-file"
    assert [p.name for p in projects_root.iterdir()] == ["am-ibor-2026"]


@pytest.mark.parametrize(
    "bad_member",
    [
        "sources/src1/bad<name>.txt",
        "sources/src1/bad>name.txt",
        'sources/src1/bad"name.txt',
        "sources/src1/bad|name.txt",
        "sources/src1/bad?name.txt",
        "sources/src1/bad*name.txt",
    ],
)
def test_windows_illegal_filename_chars_rejected_with_zero_extracted_files(
    tmp_path: Path, bad_member: str
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    zpath = builder.build_custom_zipinfo_attack("win_bad_char.opendv.zip", member_name=bad_member)
    ws_home = tmp_path / "ws_win_bad"
    projects_root = ws_home / "projects"
    projects_root.mkdir(parents=True)
    svc, _, rt_store = _make_bundle_env(ws_home)
    secrets = _LocalSecretStore()

    with pytest.raises(OpenDVError) as exc_info:
        import_project_bundle(svc, rt_store, zpath, secret_store=secrets, projects_root=projects_root)
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(projects_root.iterdir()) == []
    assert svc.list_projects() == []


def test_single_handle_o_nofollow_and_post_open_swap_immunity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    bundle_zip = tmp_path / "single_handle.full_demo.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", bundle_zip, mode="full_demo"
    )

    open_calls: list[Path] = []
    zip_init_files: list[Any] = []
    orig_os_open = os.open
    orig_zip_init = zipfile.ZipFile.__init__
    norm_bundle = os.path.normcase(os.path.abspath(str(bundle_zip)))

    def _spy_os_open(path: Any, flags: int, mode: int = 0o777, *args: Any, **kwargs: Any) -> int:
        if os.path.normcase(os.path.abspath(os.fspath(path))) == norm_bundle:
            open_calls.append(Path(path))
        return orig_os_open(path, flags, mode, *args, **kwargs)

    def _spy_zip_init(self: zipfile.ZipFile, file: Any, *args: Any, **kwargs: Any) -> None:
        zip_init_files.append(file)
        orig_zip_init(self, file, *args, **kwargs)

    monkeypatch.setattr(os, "open", _spy_os_open)
    monkeypatch.setattr("zipfile.ZipFile.__init__", _spy_zip_init)

    dst_home = tmp_path / "dst_ws"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    dst_root = dst_home / "projects"
    rep = import_project_bundle(
        dst_svc, dst_rt, bundle_zip, secret_store=dst_secrets, projects_root=dst_root
    )
    assert rep.project_id == "am-ibor-2026"
    assert len(open_calls) == 1
    assert len(zip_init_files) == 1
    assert not isinstance(zip_init_files[0], (str, os.PathLike))


def test_os_open_eloop_maps_to_archive_security_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import opendv.models._security_guards as sg

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    zpath = builder.build_valid_bundle("eloop.opendv.zip")
    orig_os_open = sg.os.open
    eloop_err = getattr(errno, "ELOOP", 40)

    def _mock_os_open(path: str, flags: int, mode: int = 0o777) -> int:
        if os.path.normcase(path) == os.path.normcase(os.path.abspath(str(zpath))):
            raise OSError(eloop_err, "Too many levels of symbolic links")
        return orig_os_open(path, flags, mode)

    monkeypatch.setattr(sg.os, "open", _mock_os_open)

    ws_home = tmp_path / "ws_eloop"
    projects_root = ws_home / "projects"
    projects_root.mkdir(parents=True)
    svc, _, rt_store = _make_bundle_env(ws_home)
    secrets = _LocalSecretStore()

    with pytest.raises(OpenDVError) as exc_info:
        import_project_bundle(svc, rt_store, zpath, secret_store=secrets, projects_root=projects_root)
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(projects_root.iterdir()) == []


def test_explicit_stop_roots_allows_symlinked_outer_root_rejects_inner_and_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opendv.service.bundles import inspect_and_verify_archive, safe_extract_binary_entries

    real_parent = tmp_path / "real_parent"
    real_ws = real_parent / "ws"
    real_ws.mkdir(parents=True)
    alias_parent = tmp_path / "alias_parent"
    _create_dir_link(alias_parent, real_parent)
    ws_alias = alias_parent / "ws"

    try:
        builder = ArchiveFixtureBuilder(real_ws / "bundles")
        zpath_real = builder.build_valid_bundle(
            "rooted.opendv.zip",
            entries=builder._base_core_entries(extra_entries={"sources/s1/a.bin": b"abc"}),
        )
        zpath_alias = ws_alias / "bundles" / "rooted.opendv.zip"
        verified = inspect_and_verify_archive(zpath_alias, stop_roots=[ws_alias])
        assert "sources/s1/a.bin" in verified.binary_entries

        staging_alias = ws_alias / "staging_ok"
        staging_alias.mkdir()
        extracted = safe_extract_binary_entries(
            zpath_alias, verified.binary_entries, staging_alias, stop_roots=[ws_alias]
        )
        assert len(extracted) == 1
        assert extracted[0].read_bytes() == b"abc"

        # Inner symlink inside stop_root must still fail 422
        outside_dir = tmp_path / "outside_inner"
        outside_dir.mkdir()
        inner_link = real_ws / "inner_link"
        _create_dir_link(inner_link, outside_dir)
        try:
            inner_builder = ArchiveFixtureBuilder(outside_dir)
            inner_builder.build_valid_bundle("inner.opendv.zip")
            with pytest.raises(OpenDVError) as exc_inner:
                inspect_and_verify_archive(
                    ws_alias / "inner_link" / "inner.opendv.zip", stop_roots=[ws_alias]
                )
            assert exc_inner.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        finally:
            _remove_dir_link(inner_link)

        # Leaf symlink at archive itself must fail even with stop_roots
        orig_lstat = Path.lstat
        norm_leaf = os.path.normcase(os.path.abspath(str(zpath_alias)))

        def _leaf_lstat(self: Path, *args: Any, **kwargs: Any) -> Any:
            st = orig_lstat(self, *args, **kwargs)
            if os.path.normcase(os.path.abspath(str(self))) == norm_leaf:
                return types.SimpleNamespace(
                    st_mode=stat.S_IFLNK | 0o777,
                    st_file_attributes=0,
                    st_size=st.st_size,
                )
            return st

        monkeypatch.setattr(Path, "lstat", _leaf_lstat)
        with pytest.raises(OpenDVError) as exc_leaf:
            inspect_and_verify_archive(zpath_alias, stop_roots=[ws_alias])
        assert exc_leaf.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    finally:
        _remove_dir_link(alias_parent)


def test_manifest_first_single_zipinfo_streaming_and_missing_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opendv.service.bundles import inspect_and_verify_archive
    from opendv.service.bundles.zip_guard import MAX_MANIFEST_BYTES

    # 1. Missing manifest.json -> 422 without reading other members
    no_manifest = tmp_path / "no_manifest.opendv.zip"
    with zipfile.ZipFile(no_manifest, "w") as zf:
        zf.writestr("project.json", b"{}\n")
    opened: list[str] = []
    orig_open = zipfile.ZipFile.open

    def _spy_open(self: zipfile.ZipFile, name: Any, mode: str = "r", pwd: Any = None) -> Any:
        opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else str(name))
        return orig_open(self, name, mode, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "open", _spy_open)
    with pytest.raises(OpenDVError) as exc_missing:
        inspect_and_verify_archive(no_manifest)
    assert exc_missing.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert opened == []

    # 2. Oversized manifest.json (> 4 MB) fails 413 before opening any other member
    big_manifest = tmp_path / "big_manifest.opendv.zip"
    with zipfile.ZipFile(big_manifest, "w") as zf:
        zf.writestr("project.json", b"{}\n", compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(
            "manifest.json",
            b'{"pad":"' + (b"x" * (MAX_MANIFEST_BYTES + 1024)) + b'"}',
            compress_type=zipfile.ZIP_STORED,
        )
    opened.clear()
    with pytest.raises(OpenDVError) as exc_big_m:
        inspect_and_verify_archive(big_manifest)
    assert exc_big_m.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED
    assert opened == ["manifest.json"]

    # 3. Manifest ratio bomb (> 100:1 above 1 MB) fails 422 before opening any other member
    bomb_manifest = tmp_path / "bomb_manifest.opendv.zip"
    with zipfile.ZipFile(bomb_manifest, "w") as zf:
        zf.writestr("project.json", b"{}\n", compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(
            "manifest.json",
            b'{"pad":"' + (b"a" * (2 * 1024 * 1024)) + b'"}',
            compress_type=zipfile.ZIP_DEFLATED,
        )
    opened.clear()
    with pytest.raises(OpenDVError) as exc_bomb_m:
        inspect_and_verify_archive(bomb_manifest)
    assert exc_bomb_m.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert opened == ["manifest.json"]

    # 4. Case-variant Manifest.json (no lowercase manifest.json) rejected 422
    case_manifest = tmp_path / "case_manifest.opendv.zip"
    with zipfile.ZipFile(case_manifest, "w") as zf:
        zf.writestr("Manifest.json", b"{}\n")
    with pytest.raises(OpenDVError) as exc_case:
        inspect_and_verify_archive(case_manifest)
    assert exc_case.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "forbidden_member",
    [
        ".runtime/runtime.sqlite",
        "sub/.runtime/x.json",
        ".trash-abc/project.json",
        ".backup-replace-xyz/a.json",
        "runtime.sqlite",
        "runtime.sqlite-wal",
    ],
)
def test_extended_forbidden_prefixes_rejected_with_zero_extracted_files(
    tmp_path: Path, forbidden_member: str
) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    zpath = builder.build_custom_zipinfo_attack(
        "forbidden_prefix.opendv.zip", member_name=forbidden_member, payload=b"{}\n"
    )
    ws_home = tmp_path / "ws_ext_prefix"
    projects_root = ws_home / "projects"
    projects_root.mkdir(parents=True)
    svc, _, rt_store = _make_bundle_env(ws_home)
    secrets = _LocalSecretStore()

    with pytest.raises(OpenDVError) as exc_info:
        import_project_bundle(svc, rt_store, zpath, secret_store=secrets, projects_root=projects_root)
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(projects_root.iterdir()) == []


def test_entry_count_boundary_500_vs_501(tmp_path: Path) -> None:
    from opendv.service.bundles import inspect_and_verify_archive

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    base = builder._base_core_entries()
    needed_for_500 = 499 - len(base)  # +1 for manifest.json => 500
    entries_500 = {**base, **{f"extra/f_{i:04d}.bin": b"x" for i in range(needed_for_500)}}
    ok_zip = builder.build_valid_bundle("exact_500.opendv.zip", entries=entries_500)
    verified = inspect_and_verify_archive(ok_zip)
    assert len(verified.manifest.entries) == 499

    entries_501 = {**entries_500, "extra/f_overflow.bin": b"x"}
    bad_zip = builder.build_valid_bundle("over_501.opendv.zip", entries=entries_501)
    with pytest.raises(OpenDVError) as exc_info:
        inspect_and_verify_archive(bad_zip)
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_target_manifest_binary_exemption_and_validation(tmp_path: Path) -> None:
    from opendv.models.project import TargetManifest
    from opendv.service.bundles import inspect_and_verify_archive
    from opendv.service.bundles.zip_guard import MAX_JSON_OBJECT_BYTES, TARGET_MANIFEST_ENTRY

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    valid_tm = TargetManifest(
        target_id="duckdb_local",
        last_compiled_wave=1,
        verification_tier="RUNTIME_VERIFIED",
        certification_status="CERTIFIED",
        generated_files=["am-ibor-2026.duckdb"],
    )
    ok_entries = builder._base_core_entries(
        extra_entries={
            TARGET_MANIFEST_ENTRY: (valid_tm.model_dump_json() + "\n").encode("utf-8"),
            "targets/duckdb_local/am-ibor-2026.duckdb": b"duck",
        }
    )
    ok_zip = builder.build_valid_bundle("tm_ok.opendv.zip", mode="full_demo", entries=ok_entries)
    verified = inspect_and_verify_archive(ok_zip)
    assert TARGET_MANIFEST_ENTRY in verified.json_entry_names
    assert TARGET_MANIFEST_ENTRY not in verified.binary_entries
    assert "targets/duckdb_local/am-ibor-2026.duckdb" in verified.binary_entries

    ws_home = tmp_path / "ws_tm"
    projects_root = ws_home / "projects"
    projects_root.mkdir(parents=True)
    svc, _, rt_store = _make_bundle_env(ws_home)
    secrets = _LocalSecretStore()

    # Invalid TargetManifest schema -> 422 with zero extracted files
    bad_schema_zip = builder.build_valid_bundle(
        "tm_bad_schema.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(
            extra_entries={TARGET_MANIFEST_ENTRY: b'{"unexpected": true}\n'}
        ),
    )
    with pytest.raises(OpenDVError) as exc_schema:
        import_project_bundle(svc, rt_store, bad_schema_zip, secret_store=secrets, projects_root=projects_root)
    assert exc_schema.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(projects_root.iterdir()) == []

    # Depth 65 target_manifest.json -> 422
    deep_tm = ("[" * 65) + "1" + ("]" * 65)
    bad_depth_zip = builder.build_valid_bundle(
        "tm_depth65.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(
            extra_entries={TARGET_MANIFEST_ENTRY: deep_tm.encode("utf-8")}
        ),
    )
    with pytest.raises(OpenDVError) as exc_depth:
        import_project_bundle(svc, rt_store, bad_depth_zip, secret_store=secrets, projects_root=projects_root)
    assert exc_depth.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(projects_root.iterdir()) == []

    # > 16 MB target_manifest.json -> 413
    oversize_tm = b'{"pad":"' + (b"a" * MAX_JSON_OBJECT_BYTES) + b'"}'
    big_tm_zip = builder.build_valid_bundle(
        "tm_over16mb.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(
            extra_entries={TARGET_MANIFEST_ENTRY: oversize_tm}
        ),
    )
    with pytest.raises(OpenDVError) as exc_big:
        import_project_bundle(svc, rt_store, big_tm_zip, secret_store=secrets, projects_root=projects_root)
    assert exc_big.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED
    assert list(projects_root.iterdir()) == []


def test_json_depth_lexer_escapes_recursion_and_size_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import opendv.service.bundles._streaming_jsonl as sj
    import opendv.service.bundles.zip_guard as zg
    from opendv.service.bundles import inspect_and_verify_archive

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")

    # 1. String with > 64 '{'/'[' and escaped quotes/backslashes passes
    tricky_str = ('{"k": "' + ("{" * 70) + r'\"' + ("[" * 70) + r'\\' + r'\"' + '"}').encode(
        "utf-8"
    )
    tricky_zip = builder.build_valid_bundle(
        "tricky_strings.opendv.zip",
        entries=builder._base_core_entries(extra_entries={"extra/strings.json": tricky_str}),
    )
    assert "extra/strings.json" in inspect_and_verify_archive(tricky_zip).json_entry_names

    # 2. Structural depth 64 passes; depth 65 fails WITHOUT calling json.loads
    depth64 = (("[" * 64) + "0" + ("]" * 64)).encode("utf-8")
    d64_zip = builder.build_valid_bundle(
        "depth64.opendv.zip",
        entries=builder._base_core_entries(extra_entries={"extra/d64.json": depth64}),
    )
    assert "extra/d64.json" in inspect_and_verify_archive(d64_zip).json_entry_names

    depth65 = (("[" * 65) + "0" + ("]" * 65)).encode("utf-8")
    d65_zip = builder.build_valid_bundle(
        "depth65.opendv.zip",
        entries=builder._base_core_entries(extra_entries={"extra/d65.json": depth65}),
    )
    loads_calls: list[str] = []
    orig_loads = json.loads

    def _spy_loads(s: str, *args: Any, **kwargs: Any) -> Any:
        loads_calls.append(s)
        return orig_loads(s, *args, **kwargs)

    monkeypatch.setattr(json, "loads", _spy_loads)
    with pytest.raises(OpenDVError) as exc_d65:
        inspect_and_verify_archive(d65_zip)
    assert exc_d65.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert not any(c.startswith("[" * 65) for c in loads_calls)

    # 3. Depth 65 in .jsonl line -> 422
    d65_jsonl = b'{"x":' + (b"[" * 64) + b"1" + (b"]" * 64) + b"}\n"
    d65_jsonl_zip = builder.build_valid_bundle(
        "depth65_jsonl.opendv.zip",
        entries=builder._base_core_entries(extra_entries={"audit.jsonl": d65_jsonl}),
    )
    with pytest.raises(OpenDVError) as exc_jsonl_d65:
        inspect_and_verify_archive(d65_jsonl_zip)
    assert exc_jsonl_d65.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 4. RecursionError in json.loads -> 422 ARCHIVE_SECURITY_VIOLATION
    def _rec_loads(s: str, *args: Any, **kwargs: Any) -> Any:
        if '"trigger_rec"' in s:
            raise RecursionError("max recursion depth exceeded")
        return orig_loads(s, *args, **kwargs)

    monkeypatch.setattr(json, "loads", _rec_loads)
    rec_zip = builder.build_valid_bundle(
        "rec.opendv.zip",
        entries=builder._base_core_entries(extra_entries={"extra/rec.json": b'{"trigger_rec":1}'}),
    )
    with pytest.raises(OpenDVError) as exc_rec:
        inspect_and_verify_archive(rec_zip)
    assert exc_rec.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    monkeypatch.setattr(json, "loads", orig_loads)

    # 5. > 16 MB single .json -> 413; > 16 MB single .jsonl line -> 413; 20 MB multi-line .jsonl passes
    from opendv.models.json_hasher import dumps_jcs_bytes
    from opendv.models.project import BundleEntryDigest, BundleManifest

    def _stored_valid_zip(fname: str, extra: dict[str, bytes]) -> Path:
        all_entries = builder._base_core_entries(extra_entries=extra)
        m_entries: dict[str, BundleEntryDigest] = {}
        dest = tmp_path / "fixtures" / fname
        with zipfile.ZipFile(dest, "w") as zf:
            for name, raw in sorted(all_entries.items()):
                zf.writestr(name, raw, compress_type=zipfile.ZIP_STORED)
                m_entries[name] = BundleEntryDigest(
                    sha256=hashlib.sha256(raw).hexdigest(),
                    uncompressed_bytes=len(raw),
                )
            manifest = BundleManifest(
                bundle_version="2.0",
                mode="core_project_state",
                project_id="am-ibor-2026",
                created_at=datetime.now(tz=UTC).isoformat(),
                source_os="posix",
                entries=m_entries,
            )
            zf.writestr(
                "manifest.json",
                dumps_jcs_bytes(manifest.model_dump(mode="json")) + b"\n",
                compress_type=zipfile.ZIP_DEFLATED,
            )
        return dest

    over_16mb = b'{"s":"' + (b"a" * zg.MAX_JSON_OBJECT_BYTES) + b'"}'
    big_json_zip = _stored_valid_zip("big_json.opendv.zip", {"extra/big.json": over_16mb})
    with pytest.raises(OpenDVError) as exc_16:
        inspect_and_verify_archive(big_json_zip)
    assert exc_16.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    big_line_zip = _stored_valid_zip(
        "big_jsonl_line.opendv.zip", {"audit.jsonl": over_16mb + b"\n"}
    )
    with pytest.raises(OpenDVError) as exc_16_line:
        inspect_and_verify_archive(big_line_zip)
    assert exc_16_line.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    ten_mb_line = b'{"s":"' + (b"b" * (10 * 1024 * 1024)) + b'"}\n'
    ok_20mb_jsonl_zip = _stored_valid_zip(
        "ok_20mb_jsonl.opendv.zip", {"extra/lines.jsonl": ten_mb_line + ten_mb_line}
    )
    assert "extra/lines.jsonl" in inspect_and_verify_archive(ok_20mb_jsonl_zip).json_entry_names

    # 6. > 32 MB cumulative decoded JSON (< 250 MB total) -> 413
    twelve_mb = b'{"s":"' + (b"c" * (12 * 1024 * 1024)) + b'"}'
    over_32mb_zip = _stored_valid_zip(
        "over_32mb_json.opendv.zip",
        {
            "extra/j1.json": twelve_mb,
            "extra/j2.json": twelve_mb,
            "extra/j3.json": twelve_mb,
        },
    )
    with pytest.raises(OpenDVError) as exc_32:
        inspect_and_verify_archive(over_32mb_zip)
    assert exc_32.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED


def test_cross_os_posix_and_windows_reparse_mocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat as stat_mod
    import opendv.models._security_guards as sg
    from opendv.service.bundles import inspect_and_verify_archive

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    zpath = builder.build_valid_bundle("cross_os.opendv.zip")

    # 1. Mock Windows reparse point attribute (0x0400) via lstat
    orig_lstat = Path.lstat

    class _FakeWinReparseStat:
        st_mode = stat_mod.S_IFREG | 0o600
        st_file_attributes = sg.WIN_REPARSE_ATTR

    monkeypatch.setattr(
        Path,
        "lstat",
        lambda self: _FakeWinReparseStat()
        if os.path.normcase(str(self)) == os.path.normcase(str(zpath))
        else orig_lstat(self),
    )
    with pytest.raises(OpenDVError) as exc_win:
        inspect_and_verify_archive(zpath)
    assert exc_win.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    monkeypatch.setattr(Path, "lstat", orig_lstat)

    # 2. Mock POSIX S_ISLNK on ancestor directory
    class _FakePosixSymlinkStat:
        st_mode = stat_mod.S_IFLNK | 0o777

    monkeypatch.setattr(
        Path,
        "lstat",
        lambda self: _FakePosixSymlinkStat()
        if os.path.normcase(str(self)) == os.path.normcase(str(zpath.parent))
        else orig_lstat(self),
    )
    with pytest.raises(OpenDVError) as exc_posix:
        inspect_and_verify_archive(zpath)
    assert exc_posix.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    monkeypatch.setattr(Path, "lstat", orig_lstat)

    # 3. FIFO and socket ZipInfo entries rejected 422
    for mode_bits, tag in ((stat_mod.S_IFIFO, "fifo"), (stat_mod.S_IFSOCK, "sock")):
        bad_zip = builder.build_custom_zipinfo_attack(
            f"{tag}.opendv.zip",
            member_name=f"sources/s1/{tag}",
            payload=b"",
            external_attr=(mode_bits | 0o600) << 16,
            create_system=3,
        )
        with pytest.raises(OpenDVError) as exc_spec:
            inspect_and_verify_archive(bad_zip)
        assert exc_spec.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "tm_entry_name",
    [
        "targets/duckdb_local/TARGET_MANIFEST.JSON",
        "Targets/DuckDB_Local/Target_Manifest.Json",
    ],
)
def test_target_manifest_case_variants_enforced_and_staged_canonically(
    tmp_path: Path, tm_entry_name: str
) -> None:
    from opendv.models.project import TargetManifest
    from opendv.service.bundles import inspect_and_verify_archive

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    projects_root = tmp_path / "projects"
    projects_root.mkdir()

    # 1. Depth 70 JSON in uppercase/mixed-case target_manifest -> 422 & 0 extracted files
    deep_tm = (("[" * 70) + "1" + ("]" * 70)).encode("utf-8")
    deep_zip = builder.build_valid_bundle(
        "tm_case_depth70.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(
            extra_entries={
                tm_entry_name: deep_tm,
                "targets/duckdb_local/am-ibor-2026.duckdb": b"duck",
            }
        ),
    )

    # 2. Invalid TargetManifest schema -> 422 & 0 extracted files
    bad_schema_zip = builder.build_valid_bundle(
        "tm_case_bad_schema.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(
            extra_entries={
                tm_entry_name: b'{"unexpected": true}\n',
                "targets/duckdb_local/am-ibor-2026.duckdb": b"duck",
            }
        ),
    )

    for zpath in (deep_zip, bad_schema_zip):
        fail_home = tmp_path / f"fail_tm_{zpath.stem}"
        fail_root = fail_home / "projects"
        fail_svc, _, fail_rt = _make_bundle_env(fail_home)
        secrets = _LocalSecretStore()
        with pytest.raises(OpenDVError) as exc_fail:
            import_project_bundle(
                fail_svc, fail_rt, zpath, secret_store=secrets, projects_root=fail_root, conflict="fail"
            )
        assert exc_fail.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert not fail_root.exists() or list(fail_root.iterdir()) == []

        ren_home = tmp_path / f"ren_tm_{zpath.stem}"
        ren_root = ren_home / "projects"
        rename_svc, _, rename_rt = _make_bundle_env(ren_home)
        rename_svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
        with pytest.raises(OpenDVError) as exc_rename:
            import_project_bundle(
                rename_svc, rename_rt, zpath, secret_store=secrets, projects_root=ren_root, conflict="rename"
            )
        assert exc_rename.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert [p.name for p in ren_root.iterdir()] == ["am-ibor-2026"]

    # 3. Valid mixed-case TargetManifest -> exempt from binary_entries & staged canonically in .runtime/
    valid_tm = TargetManifest(
        target_id="duckdb_local",
        last_compiled_wave=1,
        verification_tier="RUNTIME_VERIFIED",
        certification_status="CERTIFIED",
        generated_files=["am-ibor-2026.duckdb"],
    )
    ok_zip = builder.build_valid_bundle(
        "tm_case_valid.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(
            extra_entries={
                tm_entry_name: (valid_tm.model_dump_json() + "\n").encode("utf-8"),
                "targets/duckdb_local/am-ibor-2026.duckdb": b"duck",
            }
        ),
    )
    verified = inspect_and_verify_archive(ok_zip)
    assert tm_entry_name in verified.json_entry_names
    assert tm_entry_name not in verified.binary_entries

    ok_home = tmp_path / "ok_tm_home"
    ok_root = ok_home / "projects"
    svc_fail, _, rt_fail = _make_bundle_env(ok_home)
    rep_fail = import_project_bundle(
        svc_fail, rt_fail, ok_zip, secret_store=_LocalSecretStore(), projects_root=ok_root, conflict="fail"
    )
    duck_dir_fail = rt_fail.runtime_project_dir(rep_fail.project_id) / "targets" / "duckdb_local"
    assert [p.name for p in sorted(duck_dir_fail.iterdir())] == [
        "am-ibor-2026.duckdb",
        "target_manifest.json",
    ]

    rep_rename = import_project_bundle(
        svc_fail,
        rt_fail,
        ok_zip,
        secret_store=_LocalSecretStore(),
        projects_root=ok_root,
        conflict="rename",
    )
    assert rep_rename.project_id == "am-ibor-2026-copy"
    tm_renamed_path = (
        rt_fail.runtime_project_dir(rep_rename.project_id) / "targets" / "duckdb_local" / "target_manifest.json"
    )
    assert tm_renamed_path.is_file()
    staged_tm = TargetManifest.model_validate_json(tm_renamed_path.read_text(encoding="utf-8"))
    assert staged_tm.generated_files == ["am-ibor-2026-copy.duckdb"]


@pytest.mark.parametrize(
    "tm_entry_name",
    [
        "targets/duckdb_local/target_manifest.json",
        "targets/duckdb_local/TARGET_MANIFEST.JSON",
    ],
)
def test_target_manifest_null_rejected_by_inspect_and_verify_archive(
    tmp_path: Path, tm_entry_name: str
) -> None:
    from opendv.service.bundles import inspect_and_verify_archive
    from opendv.service.bundles.zip_guard import check_json_nesting_depth

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    null_zip = builder.build_valid_bundle(
        "tm_null.opendv.zip",
        mode="full_demo",
        entries=builder._base_core_entries(extra_entries={tm_entry_name: b"null\n"}),
    )
    with pytest.raises(OpenDVError) as exc_info:
        inspect_and_verify_archive(null_zip)
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Verify re.DOTALL handles backslash+newline outside string cleanly
    with pytest.raises(OpenDVError) as exc_esc:
        check_json_nesting_depth("\\\n{}", label="dotall-test")
    assert exc_esc.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_uppercase_json_and_jsonl_envelope_validation_in_bundle_validate() -> None:
    from opendv.models.json_hasher import dumps_jcs_bytes
    from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind
    from opendv.service.bundles._bundle_validate import prevalidate_bundle_entries

    payload = {"notes": "ok"}
    valid_env = ArtifactEnvelope(
        revision_id="rev-art-1",
        kind=ArtifactKind.AUDIT_LOG,
        key="k1",
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(actor="human", reason="test"),
        created_at=datetime.now(tz=UTC).isoformat(),
        is_active=False,
    )
    valid_bytes = dumps_jcs_bytes(valid_env.model_dump(mode="json")) + b"\n"

    valid_bytes_2 = dumps_jcs_bytes(
        valid_env.model_copy(update={"revision_id": "rev-art-2"}).model_dump(mode="json")
    ) + b"\n"

    # Valid uppercase .JSON and .JSONL artifact envelopes pass
    res = prevalidate_bundle_entries(
        {
            "artifacts/ART_01.JSON": valid_bytes,
            "artifacts/ART_02.JSONL": valid_bytes_2,
        },
        "am-ibor-2026",
        "am-ibor-2026",
    )
    assert len(res.artifact_envelopes) == 2

    # Tampered JCS digest in uppercase .JSON and .JSONL -> 422 BUNDLE_HASH_MISMATCH
    bad_env = valid_env.model_copy(update={"content_sha256": "0" * 64})
    bad_bytes = dumps_jcs_bytes(bad_env.model_dump(mode="json")) + b"\n"
    for entry_name in ("artifacts/ART_01.JSON", "artifacts/ART_02.JSONL"):
        with pytest.raises(OpenDVError) as exc_hash:
            prevalidate_bundle_entries({entry_name: bad_bytes}, "am-ibor-2026", "am-ibor-2026")
        assert exc_hash.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH

    # Invalid ArtifactEnvelope schema in uppercase .JSON and .JSONL -> 422 ARCHIVE_SECURITY_VIOLATION
    for entry_name in ("artifacts/ART_01.JSON", "artifacts/ART_02.JSONL"):
        with pytest.raises(OpenDVError) as exc_schema:
            prevalidate_bundle_entries(
                {entry_name: b'{"unexpected": 1}\n'}, "am-ibor-2026", "am-ibor-2026"
            )
        assert exc_schema.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Unknown uppercase top-level legacy paths are ignored while invalid artifacts fail closed
    res_ignored = prevalidate_bundle_entries(
        {"versions/V1.JSON": b"{}", "waves/W1.JSON": b"{}"}, "am-ibor-2026", "am-ibor-2026"
    )
    assert res_ignored.artifact_envelopes == []


def test_oversized_json_numbers_fail_closed_with_security_violation(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from opendv.api import create_app
    from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind
    from opendv.service.app_service import OpenDVService
    from opendv.service.bundles.zip_guard import parse_json_bounded

    for payload in (
        b'{"x": ' + (b"9" * 400) + b"}",
        b'{"x": -' + (b"9" * 400) + b"}",
        b'{"x": ' + (b"9" * 5000) + b"}",
        b'{"x": 1e400}',
        b'{"x": -1e400}',
        b'{"x": NaN}',
        b'{"x": Infinity}',
        b'{"x": -Infinity}',
    ):
        with pytest.raises(OpenDVError) as exc_parse:
            parse_json_bounded(payload, label="fuzz.json")
        assert exc_parse.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    inf_env = ArtifactEnvelope(
        revision_id="rev-inf-1",
        kind=ArtifactKind.AUDIT_LOG,
        key="k-inf",
        content_sha256="0" * 64,
        payload={"x": 1},
        metadata=RevisionMetadata(actor="human", reason="test"),
        created_at=datetime.now(tz=UTC).isoformat(),
        is_active=False,
    )
    inf_env_bytes = (
        inf_env.model_dump_json()
        .replace('"payload":{"x":1}', '"payload":{"x":1e400}')
        .replace('"payload": {"x": 1}', '"payload": {"x": 1e400}')
        .encode("utf-8")
    )
    assert b"1e400" in inf_env_bytes

    bin_inf_env = ArtifactEnvelope(
        revision_id="rev-bin-inf-1",
        kind=ArtifactKind.SOURCE_ATTACHMENT,
        key="src_sqlite",
        content_sha256="0" * 64,
        payload={"x": 1},
        attachment_ref="sources/src_sqlite/rev-bin-inf-1/data.csv",
        metadata=RevisionMetadata(actor="human", reason="test"),
        created_at=datetime.now(tz=UTC).isoformat(),
        is_active=False,
    )
    bin_inf_bytes = (
        bin_inf_env.model_dump_json()
        .replace('"payload":{"x":1}', '"payload":{"x":1e400}')
        .replace('"payload": {"x": 1}', '"payload": {"x": 1e400}')
        .encode("utf-8")
    )
    assert b"1e400" in bin_inf_bytes

    audit_inf_rec = AuditLogRecord(
        event_type="TEST_INF",
        actor="human",
        step="step4",
        summary="Test inf float rejection",
        details={"x": 1},
    )
    audit_inf_bytes = (
        (
            audit_inf_rec.model_dump_json()
            .replace('"details":{"x":1}', '"details":{"x":1e400}')
            .replace('"details": {"x": 1}', '"details": {"x": 1e400}')
            + "\n"
        )
        .encode("utf-8")
    )
    assert b"1e400" in audit_inf_bytes

    cases: list[tuple[str, dict[str, bytes]]] = [
        ("400_nines", {"artifacts/concept_memory.json": b'{"x": ' + (b"9" * 400) + b"}\n"}),
        ("5000_nines", {"artifacts/concept_memory.json": b'{"x": ' + (b"9" * 5000) + b"}\n"}),
        ("inf_1e400", {"artifacts/concept_memory.json": inf_env_bytes}),
        ("bin_art_1e400", {"artifacts/source_attachment.json": bin_inf_bytes}),
        ("audit_1e400", {"audit.jsonl": audit_inf_bytes}),
    ]
    for tag, extra in cases:
        entries = builder._base_core_entries(extra_entries=extra)
        zpath = builder.build_valid_bundle(f"bad_{tag}.opendv.zip", entries=entries)
        ws_home = tmp_path / f"ws_{tag}"
        projects_root = ws_home / "projects"
        projects_root.mkdir(parents=True)
        svc, _, rt_store = _make_bundle_env(ws_home)
        with pytest.raises(OpenDVError) as exc_imp:
            import_project_bundle(
                svc, rt_store, zpath, secret_store=_LocalSecretStore(), projects_root=projects_root
            )
        assert exc_imp.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert list(projects_root.iterdir()) == []

        if tag in ("bin_art_1e400", "audit_1e400"):
            api_ws = tmp_path / f"api_ws_{tag}"
            api_ws.mkdir(parents=True, exist_ok=True)
            api_zpath = api_ws / zpath.name
            shutil.copy2(zpath, api_zpath)
            api_svc = OpenDVService(api_ws, state_dir=tmp_path / f"api_state_{tag}")
            try:
                with TestClient(create_app(api_svc), raise_server_exceptions=False) as client:
                    resp = client.post(
                        "/api/v1/projects/import", json={"bundle_path": str(api_zpath)}
                    )
                    assert resp.status_code == 422, resp.text
                    assert resp.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION.value
            finally:
                api_svc.close()
