"""Behavioral tests for SQLite Merkle JCS persistence, diffs, GC, legacy fail-closed, and v6 DDL."""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from opendv.models._vault_ir_z1_z3 import PhysicalLayoutHints
from opendv.models.errors import (
    LEGACY_SQLITE_SCHEMA_RESET_REQUIRED,
    PAYLOAD_INLINE_LIMIT_EXCEEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import EvolutionLockSpec, LockedSatelliteSpec
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    RawDescriptionEntry,
    SidecarMatchReport,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.merkle import MerkleArtifactManifest
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    SourceMutation,
    WavePinOp,
    WaveRecord,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import BusinessKeyPart, ColumnTriageEntry
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
from opendv.project.stores._sqlite_ddl import (
    PROJECT_DDL,
    RUNTIME_DDL,
    RUNTIME_USER_VERSION,
    USER_VERSION,
    run_ro_query,
    rw_transaction,
)
from opendv.project.stores._sqlite_merkle import (
    MAX_MERKLE_LEAF_BYTES,
    MAX_MERKLE_MANIFEST_BYTES,
    compute_manifest_self_sha256,
)
from opendv.project.stores._sqlite_queries import read_project_view
from opendv.project.stores.sqlite import SqliteProjectStore


def _meta() -> RevisionMetadata:
    return RevisionMetadata(actor="human", reason="merkle_test")


def _init_project(store: SqliteProjectStore, project_id: str = "proj-merkle") -> None:
    now = datetime.now(tz=UTC).isoformat()
    store.replace_project(
        project_id,
        "finance",
        ProjectSettingsSnapshot(),
        waves=[
            WaveRecord(
                wave_id="wave-1",
                wave_number=1,
                status="OPEN",
                created_at=now,
                updated_at=now,
            )
        ],
        allow_new=True,
    )


def _hub(name: str, col: str) -> CertifiedHubSpec:
    return CertifiedHubSpec(
        hub_name=name,
        key_tier="TIER_3_LOCAL_SCOPED",
        business_keys=[
            BusinessKeyPart(
                table_id="t1",
                col_name=col,
                source_id="src-1",
                key_tier="TIER_3_LOCAL_SCOPED",
                bkcc_value="SRC1",
            )
        ],
        physical_hints=PhysicalLayoutHints(),
    )


def _table(tid: str, col: str) -> TableProfile:
    return TableProfile(
        table_id=tid,
        table_name=tid,
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name=col,
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=10,
            )
        ],
    )


def test_merkle_round_trip_all_five_decomposable_kinds(tmp_path: Path) -> None:
    """All 5 decomposable kinds persist as merkle_v1 manifests and rehydrate losslessly."""
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_project(store)

    # Deliberately unsorted lists and interleaved table entries test order-preserving reassembly
    vault_ir = CertifiedVaultIR(
        project_id="proj-merkle",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[_hub("hub_z", "z_id"), _hub("hub_a", "a_id")],
        column_triage=[
            ColumnTriageEntry(table_id="tbl_b", col_name="c1", disposition="MODELED"),
            ColumnTriageEntry(table_id="tbl_a", col_name="c2", disposition="MODELED"),
            ColumnTriageEntry(table_id="tbl_b", col_name="c3", disposition="MODELED"),
        ],
    ).model_dump(mode="json")

    source_profile = SourceProfile(
        source_id="src-1",
        schema_fingerprint="a" * 64,
        table_count=2,
        tables=[_table("tbl_b", "b_id"), _table("tbl_a", "a_id")],
        pk_containment_overlaps=[
            PkContainmentOverlap(
                left_source_id="src-1",
                left_table_id="tbl_b",
                left_col="a_id",
                right_source_id="src-1",
                right_table_id="tbl_a",
                right_col="a_id",
                overlap_ratio=1.0,
                compared_hashes=5,
            )
        ],
    ).model_dump(mode="json")

    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="finance",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:c1",
                concept_name="Account",
                description="Account concept",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[
                    ConceptTableBinding(source_id="src-1", table_id="tbl_a", col_name="a_id")
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:c2",
                concept_name="EmptyConcept",
                description="No bindings",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[],
            ),
        ],
    ).model_dump(mode="json")

    catalog_desc = CatalogDescriptionBundle(
        bundle_sha256="b" * 64,
        entries=[
            RawDescriptionEntry(
                source_id="src-1",
                table_id="tbl_b",
                column_name="b_id",
                raw_text="Primary key b",
                origin="catalog_comment",
                origin_locator="tbl_b.b_id",
            ),
            RawDescriptionEntry(
                source_id="src-1",
                table_id="tbl_a",
                column_name=None,
                raw_text="Table A description",
                origin="sidecar_md",
                origin_locator="doc.md#1",
            ),
            RawDescriptionEntry(
                source_id="src-1",
                table_id="tbl_b",
                column_name="b_id",
                raw_text="Duplicate locator note",
                origin="catalog_comment",
                origin_locator="tbl_b.b_id",
            ),
        ],
        sidecar_report=SidecarMatchReport(matched_tables=1, matched_columns=1),
    ).model_dump(mode="json")

    evo_lock = EvolutionLockSpec(
        wave_number=1,
        locked_source_columns={"tbl_a": ["a_id"], "tbl_empty": []},
        locked_source_column_types={"tbl_a": {"a_id": "UTF8_STRING"}, "tbl_empty": {}},
        iceberg_high_water_marks={"tbl_a": 12, "sat_only": 7},
        physical_aliases={"hub_a": "h_a_v1"},
        locked_sat_specs={
            "sat_a": LockedSatelliteSpec(
                sat_kind="STANDARD",
                parent_name="hub_a",
                hash_diff_cols=("attr1",),
            )
        },
    ).model_dump(mode="json")

    cases = [
        ("ir-1", ArtifactKind.VAULT_IR, "default", vault_ir),
        ("sp-1", ArtifactKind.SOURCE_PROFILE, "src-1", source_profile),
        ("on-1", ArtifactKind.ONTOLOGY, "default", ontology),
        ("cd-1", ArtifactKind.CATALOG_DESCRIPTIONS, "src-1", catalog_desc),
        ("ev-1", ArtifactKind.EVOLUTION_LOCK, "default", evo_lock),
    ]
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id=rev,
                    kind=kind,
                    key=key,
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(payload),
                    payload=payload,
                    metadata=_meta(),
                )
                for rev, kind, key, payload in cases
            ],
        )
    )

    for rev, kind, _key, original in cases:
        raw_env = store.get_artifact("proj-merkle", revision_id=rev, include_manifest=True)
        assert raw_env.payload is not None
        manifest = MerkleArtifactManifest.model_validate(raw_env.payload)
        assert manifest.envelope_version == "merkle_v1"
        assert manifest.artifact_kind == kind
        # Logical artifacts.content_sha256 MUST stay equal to sha256_jcs(original)
        expected_logical = sha256_jcs(original)
        assert raw_env.content_sha256 == expected_logical
        assert manifest.header["logical_content_sha256"] == expected_logical
        assert manifest.header["manifest_sha256"] == compute_manifest_self_sha256(
            kind, manifest.header, manifest.sorted_leaves
        )
        # Unsorted fixtures use compact integer/RLE _merkle_order (never raw table_id strings)
        if rev == "ir-1":
            order = manifest.header["_merkle_order"]
            assert order["hubs"] == [1, 0]
            assert order["column_triage"] == [[1, 1], [0, 1], [1, 1]]
        elif rev == "cd-1":
            assert manifest.header["_merkle_order"]["entries"] == [[1, 1], [0, 1], [1, 1]]
        elif rev == "on-1":
            assert "_merkle_order" not in manifest.header

        hydrated = store.get_artifact("proj-merkle", revision_id=rev, include_payload=True)
        assert hydrated.content_sha256 == expected_logical
        assert hydrated.payload == original

    # Sorted inputs emit zero _merkle_order overhead
    sorted_ir = CertifiedVaultIR(
        project_id="proj-merkle",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[_hub("hub_a", "a_id"), _hub("hub_z", "z_id")],
    ).model_dump(mode="json")
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-sorted",
                    kind=ArtifactKind.VAULT_IR,
                    key="sorted",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(sorted_ir),
                    payload=sorted_ir,
                    metadata=_meta(),
                )
            ],
        )
    )
    sorted_manifest = store.get_artifact("proj-merkle", revision_id="ir-sorted", include_manifest=True)
    assert sorted_manifest.payload is not None
    assert "_merkle_order" not in sorted_manifest.payload["header"]

    listed = store.list_artifacts("proj-merkle", include_payload=True)
    by_rev = {item.revision_id: item.payload for item in listed.items}
    for rev, _kind, _key, original in cases:
        assert by_rev[rev] == original

    report = store.verify_project_report("proj-merkle", deep_verify=True)
    assert report.ok is True
    assert report.errors == []


def test_merkle_blob_sharing_scoped_slice_and_except_diff(tmp_path: Path) -> None:
    """Unchanged entities reuse entity_blobs (O(delta)), scoped slices omit peers, EXCEPT diffs match."""
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_project(store)

    ir_v1 = CertifiedVaultIR(
        project_id="proj-merkle",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[_hub(f"hub_{i:02d}", f"k_{i:02d}") for i in range(10)],
    ).model_dump(mode="json")
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-v1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_v1),
                    payload=ir_v1,
                    metadata=_meta(),
                )
            ],
        )
    )
    db_path = store.project_db_path("proj-merkle")
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        blobs_v1 = int(conn.execute("SELECT COUNT(*) FROM entity_blobs").fetchone()[0])
    assert blobs_v1 == 10

    # Modify hub_00, remove hub_09, add hub_10 -> 8 shared, only 2 new blobs!
    hubs_v2 = [_hub("hub_00", "k_00_changed")] + [
        _hub(f"hub_{i:02d}", f"k_{i:02d}") for i in range(1, 9)
    ] + [_hub("hub_10", "k_10")]
    ir_v2 = CertifiedVaultIR(
        project_id="proj-merkle",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=hubs_v2,
    ).model_dump(mode="json")
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-v2",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_v2),
                    payload=ir_v2,
                    metadata=_meta(),
                )
            ],
        )
    )
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        blobs_v2 = int(conn.execute("SELECT COUNT(*) FROM entity_blobs").fetchone()[0])
    assert blobs_v2 == 12

    slc = store.hydrate_scoped_slice(
        "proj-merkle", "ir-v2", {"hub": ["hub_00", "hub_05", "hub_missing"]}
    )
    assert set(slc.entities["hub"].keys()) == {"hub_00", "hub_05"}
    raw_v2 = store.get_artifact("proj-merkle", revision_id="ir-v2", include_manifest=True)
    assert raw_v2.payload is not None
    assert slc.manifest_sha256 == raw_v2.payload["header"]["manifest_sha256"]

    diff = store.diff_revisions("proj-merkle", "ir-v1", "ir-v2")
    assert [(k, ek) for k, ek, _, _ in diff["added"]] == [("hub", "hub_10")]
    assert [(k, ek) for k, ek, _, _ in diff["removed"]] == [("hub", "hub_09")]
    assert [(k, ek) for k, ek, _, _ in diff["modified"]] == [("hub", "hub_00")]


def test_merkle_gc_protects_active_pinned_runtime_and_audit(tmp_path: Path) -> None:
    """GC reaps unpinned inactive blobs/revisions while sparing active, pinned, runtime roots, and audit."""
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_project(store)

    def _write_ir(rev: str, hub_name: str, col: str, *, pin: bool = False) -> str:
        payload = CertifiedVaultIR(
            project_id="proj-merkle",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[_hub(hub_name, col)],
        ).model_dump(mode="json")
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-merkle",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rev,
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(payload),
                        payload=payload,
                        metadata=_meta(),
                    )
                ],
                pin_revisions=(
                    [WavePinOp(wave_id="wave-1", revision_id=rev, role="vault_ir")] if pin else []
                ),
            )
        )
        return store.get_artifact("proj-merkle", revision_id=rev, include_payload=False).content_sha256

    _write_ir("ir-gc-drop", "hub_drop", "c_drop")
    rt_manifest_sha = _write_ir("ir-rt-root", "hub_rt", "c_rt")
    _write_ir("ir-pinned", "hub_pin", "c_pin", pin=True)
    _write_ir("ir-active", "hub_act", "c_act")

    # Add an inactive source_profile pointed to by sources.active_profile_rev_id
    prof_payload = SourceProfile(
        source_id="src-gc",
        schema_fingerprint="c" * 64,
        table_count=1,
        tables=[_table("tbl_gc_head", "id")],
    ).model_dump(mode="json")
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src-gc",
                    kind="csv",
                    uri_or_filename="gc.csv",
                    connector_config={"adapter_id": "csv", "display_name": "CSV"},
                    status="READY_OFFLINE",
                    table_count=1,
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="prof-head",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src-gc",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(prof_payload),
                    payload=prof_payload,
                    metadata=_meta(),
                )
            ],
        )
    )
    db_path = store.project_db_path("proj-merkle")
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE artifacts SET is_active = 0 WHERE revision_id = 'prof-head'")
        conn.execute(
            "UPDATE sources SET active_profile_rev_id = 'prof-head' WHERE source_id = 'src-gc'"
        )
        conn.commit()

    # Add an append-only audit log (is_active=0, non-decomposable) and a direct orphan/runtime leaf
    aud = {"event": "keep_me"}
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="aud-keep",
                    kind=ArtifactKind.AUDIT_LOG,
                    key="aud-keep",
                    content_sha256=sha256_jcs(aud),
                    payload=aud,
                    metadata=_meta(),
                )
            ],
        )
    )
    orphan_bytes = b'{"orphan":true}'
    orphan_sha = hashlib.sha256(orphan_bytes).hexdigest()
    rt_leaf_bytes = b'{"rt_leaf":true}'
    rt_leaf_sha = hashlib.sha256(rt_leaf_bytes).hexdigest()
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.executemany(
            "INSERT INTO entity_blobs (entity_sha256, entity_kind, entity_key, jcs_bytes) "
            "VALUES (?, 'hub', ?, ?)",
            [(orphan_sha, "orphan", orphan_bytes), (rt_leaf_sha, "hub", rt_leaf_bytes)],
        )
        # Re-insert ir-pinned under a SEALED wave so GC protects wave_pinned_revisions
        conn.execute(
            "INSERT INTO waves (wave_id, wave_number, status, certification_status, "
            "created_at, updated_at) VALUES ('wave-sealed', 2, 'SEALED', 'CERTIFIED', 't', 't')"
        )
        conn.execute(
            "INSERT INTO wave_pinned_revisions (wave_id, revision_id, role, source_id) "
            "VALUES ('wave-sealed', 'ir-pinned', 'vault_ir', NULL)"
        )
        conn.commit()

    reaped = store.gc_unpinned_blobs(
        "proj-merkle", pinned_extra_sha256s=[rt_manifest_sha, rt_leaf_sha]
    )
    assert reaped == 2  # hub_drop + orphan

    with pytest.raises(OpenDVError) as exc_gone:
        store.get_artifact("proj-merkle", revision_id="ir-gc-drop")
    assert exc_gone.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    assert store.get_artifact("proj-merkle", revision_id="ir-rt-root").payload is not None
    assert store.get_artifact("proj-merkle", revision_id="ir-pinned").payload is not None
    assert store.get_artifact("proj-merkle", revision_id="ir-active").payload is not None
    assert store.get_artifact("proj-merkle", revision_id="prof-head").payload is not None
    assert store.get_artifact("proj-merkle", revision_id="aud-keep").payload == aud
    assert store.verify_project_report("proj-merkle", deep_verify=True).ok is True


def test_merkle_tamper_detection_and_deep_verify(tmp_path: Path) -> None:
    """verify_project_report detects tampered blobs, non-canonical JCS under deep_verify, and lookup/header drift."""
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_project(store)
    ir = CertifiedVaultIR(
        project_id="proj-merkle",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[_hub("hub_a", "a_id")],
    ).model_dump(mode="json")
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-merkle",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir),
                    payload=ir,
                    metadata=_meta(),
                )
            ],
        )
    )
    db_path = store.project_db_path("proj-merkle")

    # 1. Corrupt jcs_bytes without updating SHA -> caught by verify & get_artifact
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        orig_sha, orig_bytes = conn.execute(
            "SELECT entity_sha256, jcs_bytes FROM entity_blobs LIMIT 1"
        ).fetchone()
        conn.execute(
            "UPDATE entity_blobs SET jcs_bytes = ? WHERE entity_sha256 = ?",
            (b'{"tampered":true}', orig_sha),
        )
        conn.commit()
    rep = store.verify_project_report("proj-merkle")
    assert rep.ok is False and any("SHA-256 mismatch" in e for e in rep.errors)
    with pytest.raises(OpenDVError) as exc_corrupt:
        store.get_artifact("proj-merkle", revision_id="ir-1")
    assert exc_corrupt.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (exc_corrupt.value.context or {}).get("reason") == "SQLITE_CORRUPT"

    # 2. Replace with non-canonical whitespace JSON matching a forged SHA -> deep_verify catches it
    non_canon = b"{ " + bytes(orig_bytes)[1:]
    forged_sha = hashlib.sha256(non_canon).hexdigest()
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "UPDATE entity_blobs SET entity_sha256 = ?, jcs_bytes = ? WHERE entity_sha256 = ?",
            (forged_sha, non_canon, orig_sha),
        )
        conn.execute(
            "UPDATE entity_lookup SET entity_sha256 = ? WHERE entity_sha256 = ?",
            (forged_sha, orig_sha),
        )
        row_json = json.loads(
            conn.execute("SELECT payload_json FROM artifacts WHERE revision_id='ir-1'").fetchone()[0]
        )
        row_json["sorted_leaves"]["hub"]["hub_a"] = forged_sha
        row_json["header"]["manifest_sha256"] = compute_manifest_self_sha256(
            ArtifactKind.VAULT_IR, row_json["header"], row_json["sorted_leaves"]
        )
        conn.execute(
            "UPDATE artifacts SET payload_json = ? WHERE revision_id='ir-1'",
            (json.dumps(row_json),),
        )
        conn.commit()
    assert store.verify_project_report("proj-merkle", deep_verify=False).ok is True
    deep_rep = store.verify_project_report("proj-merkle", deep_verify=True)
    assert deep_rep.ok is False
    assert any("not canonical RFC 8785 JCS" in e for e in deep_rep.errors)

    # 3. Tamper manifest header without updating manifest_sha256 -> caught immediately
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        row_json["header"]["wave_number"] = 99
        conn.execute(
            "UPDATE artifacts SET payload_json = ? WHERE revision_id='ir-1'",
            (json.dumps(row_json),),
        )
        conn.commit()
    hdr_rep = store.verify_project_report("proj-merkle")
    assert hdr_rep.ok is False
    assert any("JCS SHA-256 mismatch" in e for e in hdr_rep.errors)

    # 4. Corrupt manifest logical_content_sha256 (even with matching self-digest) -> caught
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        row_json["header"]["wave_number"] = 1
        row_json["header"]["logical_content_sha256"] = "0" * 64
        row_json["header"]["manifest_sha256"] = compute_manifest_self_sha256(
            ArtifactKind.VAULT_IR, row_json["header"], row_json["sorted_leaves"]
        )
        conn.execute(
            "UPDATE artifacts SET payload_json = ? WHERE revision_id='ir-1'",
            (json.dumps(row_json),),
        )
        conn.commit()
    log_rep = store.verify_project_report("proj-merkle")
    assert log_rep.ok is False
    assert any("Logical content_sha256 mismatch" in e for e in log_rep.errors)

    # 5. Corrupt _merkle_order & non-merkle entity_lookup owner -> SQLITE_CORRUPT (never KeyError)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        bad_manifest = dict(row_json)
        bad_manifest["header"] = dict(row_json["header"])
        bad_manifest["header"]["_merkle_order"] = {"hubs": [99]}
        conn.execute(
            "UPDATE artifacts SET payload_json = ? WHERE revision_id='ir-1'",
            (json.dumps(bad_manifest),),
        )
        conn.commit()
    with pytest.raises(OpenDVError) as exc_bad_order:
        store.get_artifact("proj-merkle", revision_id="ir-1")
    assert (exc_bad_order.value.context or {}).get("reason") == "SQLITE_CORRUPT"

    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE artifacts SET payload_json = '{}' WHERE revision_id='ir-1'"
        )
        conn.commit()
    owner_rep = store.verify_project_report("proj-merkle")
    assert owner_rep.ok is False
    assert any("non-merkle revision" in e for e in owner_rep.errors)


def test_legacy_user_version_1_missing_entity_blobs_fails_closed(tmp_path: Path) -> None:
    """Opening a pre-1A USER_VERSION=1 DB missing entity_blobs fails closed on RO and RW paths."""
    db_path = tmp_path / "projects" / "legacy" / "project.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE projects (project_id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE artifacts (revision_id TEXT PRIMARY KEY)")
        conn.execute(f"PRAGMA user_version = {USER_VERSION}")
        conn.commit()

    lock_path = tmp_path / "legacy.lock"
    with pytest.raises(OpenDVError) as exc_ro:
        run_ro_query(db_path, lambda c: c.execute("SELECT 1").fetchone(), stop_roots=(), recovery_lock_path=lock_path)
    assert exc_ro.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (exc_ro.value.context or {}).get("reason") == "legacy_sqlite_schema_reset_required"

    with (
        pytest.raises(OpenDVError) as exc_rw_init,
        rw_transaction(db_path, stop_roots=(), init_ddl=PROJECT_DDL),
    ):
        pass
    assert exc_rw_init.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (exc_rw_init.value.context or {}).get("reason") == "legacy_sqlite_schema_reset_required"

    with (
        pytest.raises(OpenDVError) as exc_rw_open,
        rw_transaction(db_path, stop_roots=(), init_ddl=None),
    ):
        pass
    assert exc_rw_open.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (exc_rw_open.value.context or {}).get("reason") == LEGACY_SQLITE_SCHEMA_RESET_REQUIRED

    # Partial Merkle schema (entity_blobs present without entity_lookup) also fails closed
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE entity_blobs (entity_sha256 TEXT PRIMARY KEY)")
        conn.commit()
    with pytest.raises(OpenDVError) as exc_partial:
        run_ro_query(
            db_path, lambda c: c.execute("SELECT 1").fetchone(), stop_roots=(), recovery_lock_path=lock_path
        )
    assert (exc_partial.value.context or {}).get("reason") == LEGACY_SQLITE_SCHEMA_RESET_REQUIRED


def test_runtime_v4_to_v5_to_v6_sequential_upgrade_and_read_project_view_columns(
    tmp_path: Path,
) -> None:
    """runtime.sqlite v4 -> v5 -> v6 upgrades sequentially without rebuild; read_project_view skips tables_index_json."""
    rt_db = tmp_path / "runtime.sqlite"
    with contextlib.closing(sqlite3.connect(rt_db)) as conn:
        conn.execute(
            "CREATE TABLE run_state_records (project_id TEXT NOT NULL, run_id TEXT NOT NULL, "
            "record_kind TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 0, attempt_id TEXT, "
            "payload_json TEXT NOT NULL, updated_at TEXT NOT NULL, "
            "PRIMARY KEY (project_id, run_id, record_kind, seq))"
        )
        conn.execute(
            "CREATE TRIGGER no_rebuild BEFORE DELETE ON run_state_records "
            "BEGIN SELECT RAISE(ABORT, 'unexpected rebuild'); END"
        )
        conn.execute("PRAGMA user_version = 4")
        conn.commit()

    with rw_transaction(rt_db, stop_roots=(), init_ddl=RUNTIME_DDL) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == RUNTIME_USER_VERSION == 6
        tbls = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"pre_seal_brief_cache", "shard_synthesis_cache"} <= tbls
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_shard_cache_proj_run'"
        ).fetchone() is not None

    # Verify read_project_view omits tables_index_json from SQL projection
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_project(store, "proj-lazy")
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-lazy",
            required_lease_epoch=0,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src-1",
                    kind="csv",
                    uri_or_filename="big.csv",
                    connector_config={"adapter_id": "csv", "display_name": "CSV"},
                    status="READY_OFFLINE",
                    table_count=1,
                    tables_index=[{"table_id": "t1", "huge": "x" * 1000}],
                )
            ],
        )
    )
    executed_sql: list[str] = []
    with contextlib.closing(sqlite3.connect(store.project_db_path("proj-lazy"))) as conn:
        conn.row_factory = sqlite3.Row
        conn.set_trace_callback(executed_sql.append)
        view = read_project_view(conn, "proj-lazy")
    assert len(view.sources) == 1 and view.sources[0].table_count == 1
    src_queries = [q for q in executed_sql if "FROM sources" in q]
    assert src_queries and all("tables_index_json" not in q and "SELECT *" not in q for q in src_queries)


def test_merkle_validation_size_bounds_strict_routing_and_v5_to_v6(tmp_path: Path) -> None:
    """Enforce leaf/manifest bounds, duplicate-key rejection, strict routing, and v5 -> v6 upgrade."""
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_project(store, "proj-bounds")

    # 1. Duplicate hub keys fail loudly with SYNTAX_INVALID_ARGUMENT
    dup_ir = CertifiedVaultIR(
        project_id="proj-bounds",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[_hub("hub_dup", "a"), _hub("hub_dup", "b")],
    ).model_dump(mode="json")
    with pytest.raises(OpenDVError) as exc_dup:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-bounds",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-dup",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(dup_ir),
                        payload=dup_ir,
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_dup.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # 2. Reserved _merkle_order in caller payload fails loudly
    reserved_payload = {"_merkle_order": {}, "hubs": []}
    with pytest.raises(OpenDVError) as exc_res:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-bounds",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-res",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(reserved_payload),
                        payload=reserved_payload,
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_res.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # 3. Leaf blob > 256 KiB rejected with ARCHIVE_SIZE_LIMIT_EXCEEDED
    huge_leaf = {"hubs": [{"hub_name": "hub_big", "blob": "x" * (MAX_MERKLE_LEAF_BYTES + 10)}]}
    with pytest.raises(OpenDVError) as exc_leaf:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-bounds",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-big-leaf",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(huge_leaf),
                        payload=huge_leaf,
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_leaf.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED
    assert (exc_leaf.value.context or {}).get("reason") == PAYLOAD_INLINE_LIMIT_EXCEEDED

    # 4. Manifest > 4 MiB rejected with ARCHIVE_SIZE_LIMIT_EXCEEDED
    huge_manifest = {"project_id": "proj-bounds", "pad": "y" * (MAX_MERKLE_MANIFEST_BYTES + 10)}
    with pytest.raises(OpenDVError) as exc_man:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-bounds",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-big-man",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(huge_manifest),
                        payload=huge_manifest,
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_man.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED
    assert (exc_man.value.context or {}).get("reason") == PAYLOAD_INLINE_LIMIT_EXCEEDED

    # 5. Non-decomposable kind carrying envelope_version="merkle_v1" stays raw (no Merkle routing)
    spoof = {"envelope_version": "merkle_v1", "note": "plain_audit"}
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-bounds",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="aud-spoof",
                    kind=ArtifactKind.AUDIT_LOG,
                    key="aud-spoof",
                    content_sha256=sha256_jcs(spoof),
                    payload=spoof,
                    metadata=_meta(),
                )
            ],
        )
    )
    assert store.get_artifact("proj-bounds", revision_id="aud-spoof").payload == spoof
    assert store.verify_project_report("proj-bounds").ok is True

    # 6. Direct v5 -> v6 runtime upgrade adds shard_synthesis_cache cleanly
    rt_v5 = tmp_path / "runtime_v5.sqlite"
    with contextlib.closing(sqlite3.connect(rt_v5)) as conn:
        conn.execute(
            "CREATE TABLE pre_seal_brief_cache (project_id TEXT NOT NULL, cache_key TEXT NOT NULL, "
            "wave_id TEXT NOT NULL, vault_ir_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, PRIMARY KEY (project_id, cache_key))"
        )
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
    with rw_transaction(rt_v5, stop_roots=(), init_ddl=RUNTIME_DDL) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 6
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shard_synthesis_cache'"
        ).fetchone() is not None
