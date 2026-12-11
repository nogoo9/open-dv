"""Mixed-modality Step 4-6 E2E: SQLite + PDF + DOCX + MD + YAML glossary -> Certified Vault."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from opendv.agents.ports import AgentTurnRequest
from opendv.models.diagnostics import AntiPatternJustification, DocumentCitationRef
from opendv.models.grounding import GroundingPolicy, OntologyGroundReq
from opendv.models.ontology import ConceptAttribute, ConceptTableBinding
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import ProjectSettingsPatchReq
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
    PortableLogicalType,
)
from opendv.models.wire_dtos_discovery import (
    OntologyCommitReq,
    OntologyConstructReq,
    OntologyValidateReq,
    ProjectInitReq,
    ScanApprovalReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict, VaultBuildReq
from opendv.service import OpenDVService
from tests.helpers import DeterministicMockHarness, MockTurnScript

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PUBLIC_AM = _REPO_ROOT / "data" / "public_am"
_IRS_DOCX = _REPO_ROOT / "tests" / "parsing" / "fixtures_public" / "irs_soi_21incddocguide.docx"

_E2E_GLOSSARY = """
version: 1
terms:
  stewardship_engagement_case:
    label: StewardshipEngagementCase
    kind: entity
    definition: Formal escalation case opened when an issuer triggers a stewardship breach.
    aliases:
      - Stewardship Engagement Case
  selected_income_tax_items:
    label: Selected Income and Tax Items
    kind: entity
    definition: Documented IRS selected income and tax item variables.
"""


def _ltype(sql_type: str) -> PortableLogicalType:
    up = sql_type.upper()
    if "BOOL" in up:
        return "BOOLEAN"
    if "INT" in up:
        return "INT64"
    if any(tok in up for tok in ("REAL", "DOUBLE", "FLOAT", "DEC")):
        return DecimalType(precision=18, scale=4)
    if "DATE" in up and "TIME" not in up:
        return "DATE32"
    return "UTF8_STRING"


def _build_mixed_draft(
    project_id: str,
    version: str,
    profiles: list[SourceProfile],
) -> DraftVaultIR:
    bk_map = {
        "holdings_13f": ("hub_holding", "holding_id", "SEC_13F"),
        "institutional_filers": ("hub_filer", "filer_cik", "SEC_CIK"),
        "issuers": ("hub_issuer", "cik", "SEC_CIK"),
        "securities": ("hub_security", "ticker", "TICKER"),
        "treasury_rates": ("hub_treasury_series", "series_id", "FRED"),
        "yield_curves": ("hub_yield_curve", "curve_id", "YC"),
    }
    hubs: list[DraftHubSpec] = []
    links: list[DraftLinkSpec] = []
    sats: list[DraftSatelliteSpec] = []
    triage: list[ColumnTriageEntry] = []
    holding_info: tuple[str, str] | None = None
    filer_ok = False

    for prof in profiles:
        for tbl in prof.tables:
            hub_name, bk_col, bkcc = bk_map[tbl.table_name]
            if tbl.table_name == "holdings_13f":
                holding_info = (prof.source_id, tbl.table_id)
            elif tbl.table_name == "institutional_filers":
                filer_ok = True
            hubs.append(
                DraftHubSpec(
                    hub_name=hub_name,
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    business_keys=[
                        BusinessKeyPart(
                            table_id=tbl.table_id,
                            col_name=bk_col,
                            source_id=prof.source_id,
                            key_tier="TIER_1_GLOBAL_STANDARD",
                            bkcc_value=bkcc,
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=prof.source_id,
                            table_id=tbl.table_id,
                            col_mappings={bk_col: bk_col},
                        )
                    ],
                )
            )
            triage.append(
                ColumnTriageEntry(
                    table_id=tbl.table_id,
                    col_name=bk_col,
                    disposition="MODELED",
                    target_ref=hub_name,
                )
            )
            non_bk = [c for c in tbl.columns if c.col_name != bk_col]
            if non_bk:
                is_mas = tbl.table_name in ("treasury_rates", "yield_curves")
                sat_name = f"sat_{tbl.table_name}_core"
                sats.append(
                    DraftSatelliteSpec(
                        sat_name=sat_name,
                        sat_kind="MAS" if is_mas else "STANDARD",
                        parent_name=hub_name,
                        child_dependent_keys=["observation_date"] if is_mas else [],
                        source_bindings=[
                            DraftSourceBinding(
                                source_id=prof.source_id,
                                table_id=tbl.table_id,
                                col_mappings={c.col_name: c.col_name for c in non_bk},
                            )
                        ],
                        attributes=[
                            DraftField(
                                name=c.col_name,
                                logical_type=_ltype(c.sql_type),
                                nullable=c.nullable,
                                is_pii=bool(c.pii_tags),
                            )
                            for c in non_bk
                        ],
                    )
                )
                for c in non_bk:
                    triage.append(
                        ColumnTriageEntry(
                            table_id=tbl.table_id,
                            col_name=c.col_name,
                            disposition="MODELED",
                            target_ref=sat_name,
                        )
                    )

    if holding_info and filer_ok:
        links.append(
            DraftLinkSpec(
                link_name="lnk_holding_filer",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_holding",
                        role_name="holding",
                        fk_col_name="hk_holding",
                        source_col_names=["holding_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_filer",
                        role_name="filer",
                        fk_col_name="hk_filer",
                        source_col_names=["filer_cik"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=holding_info[0],
                        table_id=holding_info[1],
                        col_mappings={"holding_id": "holding_id", "filer_cik": "filer_cik"},
                    )
                ],
            )
        )

    for planned_hub in ("hub_stewardship_engagement_case", "hub_selected_income_tax_items"):
        hubs.append(
            DraftHubSpec(
                hub_name=planned_hub,
                key_tier="TIER_2_ENTERPRISE_SOR",
                is_planned_concept=True,
                business_keys=[],
                source_bindings=[],
            )
        )

    return DraftVaultIR(
        project_id=project_id,
        ontology_version=version,
        wave_number=1,
        hubs=hubs,
        links=links,
        satellites=sats,
        column_triage=triage,
        justifications=[
            AntiPatternJustification(
                waiver_id="WAIV-MIXED",
                rule_id="DV-AP-004",
                entity_name="hub_filer",
                rationale="Institutional Filer CIK is authoritative.",
                actor="agent",
                reviewed_by_v7=True,
            )
        ],
    )


@pytest.mark.slow
@pytest.mark.asyncio
async def test_mixed_sqlite_pdf_docx_md_glossary_to_certified_vault(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    src_dir = ws / "inputs"
    src_dir.mkdir(parents=True, exist_ok=True)
    sqlite_copy = src_dir / "am_sec_treasury_ibor.sqlite"
    pdf_copy = src_dir / "am_custody_and_voting_guide.pdf"
    docx_copy = src_dir / "irs_soi_21incddocguide.docx"
    md_copy = src_dir / "am_stewardship_domain_notes.md"
    shutil.copy2(_PUBLIC_AM / "am_sec_treasury_ibor.sqlite", sqlite_copy)
    shutil.copy2(_PUBLIC_AM / "am_custody_and_voting_guide.pdf", pdf_copy)
    shutil.copy2(_IRS_DOCX, docx_copy)
    shutil.copy2(_PUBLIC_AM / "am_stewardship_domain_notes.md", md_copy)

    holder: dict[str, Any] = {}

    def _selector(req: AgentTurnRequest) -> MockTurnScript:
        svc_ref: OpenDVService = holder["svc"]
        if req.agent_id == "ontology-first-mate":
            sqlite_s = holder["sqlite_sum"]
            md_s = holder["md_sum"]
            return MockTurnScript(
                structured_output={
                    "proposed_ops": [
                        AddConcept(
                            concept_uri="urn:asset_mgmt:StewardshipEngagementCase",
                            concept_name="Stewardship Engagement Case",
                            description="Formal escalation case opened on mandate breach.",
                            key_authority_tier="TIER_2_ENTERPRISE_SOR",
                            source_citations=[
                                DocumentCitationRef(
                                    doc_id=md_s.source_id,
                                    page_number=1,
                                    verbatim_quote="StewardshipEngagementCase",
                                )
                            ],
                        ).model_dump(mode="json"),
                        AddConcept(
                            concept_uri="urn:asset_mgmt:InstitutionalFiler",
                            concept_name="Institutional Filer",
                            description="Registered institutional manager filing Form 13F.",
                            key_authority_tier="TIER_1_GLOBAL_STANDARD",
                            bkcc_default="SEC_CIK",
                            table_bindings=[
                                ConceptTableBinding(
                                    source_id=sqlite_s.source_id,
                                    table_id=f"{sqlite_s.source_id}:institutional_filers",
                                    col_name="filer_cik",
                                )
                            ],
                        ).model_dump(mode="json"),
                    ],
                    "clarification_questions": [],
                    "summary": "Mixed SQLite + document discovery complete.",
                }
            )
        if req.agent_id == "ship-vault":
            profs = [
                SourceProfile.model_validate(
                    svc_ref.project_service.get_artifact(
                        "mixed-e2e", kind=ArtifactKind.SOURCE_PROFILE, key=s.source_id
                    ).payload
                )
                for s in svc_ref.list_sources("mixed-e2e")
            ]
            profs = [p for p in profs if p.tables]
            bundle = svc_ref.get_ontology_bundle("mixed-e2e")
            return MockTurnScript(
                structured_output=_build_mixed_draft(
                    "mixed-e2e", bundle.ontology.ontology_version, profs
                )
            )
        if req.agent_id == "dv-semantic-critic":
            return MockTurnScript(
                structured_output=SemanticCriticVerdict(
                    score=93, findings=["Clean"], accepted_waiver_ids=["WAIV-MIXED"]
                )
            )
        if req.agent_id == "dv-horizon-critic":
            return MockTurnScript(
                structured_output=HorizonCriticVerdict(
                    score=90, classification="REASONABLY_STABLE"
                )
            )
        return MockTurnScript(text_output="{}")

    harness = DeterministicMockHarness(selector=_selector)
    svc = OpenDVService(ws, state_dir=tmp_path / "state", harness=harness)
    holder["svc"] = svc

    proj = svc.init_project(ProjectInitReq(project_id="mixed-e2e", domain_namespace="asset_mgmt"))
    initial_rev = proj.active_ontology_rev_id
    assert initial_rev is not None

    svc.update_project_settings(
        "mixed-e2e",
        ProjectSettingsPatchReq(glossary_yaml=_E2E_GLOSSARY, glossary_label="Mixed E2E Glossary"),
    )

    sqlite_sum = svc.attach_source(
        "mixed-e2e", SourceAttachReq(kind="sqlite", uri_or_filename=str(sqlite_copy))
    )
    pdf_sum = svc.attach_source(
        "mixed-e2e", SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_copy))
    )
    docx_sum = svc.attach_source(
        "mixed-e2e", SourceAttachReq(kind="docx", uri_or_filename=str(docx_copy))
    )
    md_sum = svc.attach_source(
        "mixed-e2e", SourceAttachReq(kind="markdown", uri_or_filename=str(md_copy))
    )
    holder["sqlite_sum"] = sqlite_sum
    holder["md_sum"] = md_sum

    # Ground mixed SQLite + PDF + DOCX + MD with active glossary + FIBO
    gnd_resp = await svc.ground_ontology(
        OntologyGroundReq(
            project_id="mixed-e2e",
            policy=GroundingPolicy(mode="deterministic_only", skip_reason="mixed_e2e"),
        )
    )
    assert len(gnd_resp.tables) == 6
    assert len(gnd_resp.documents) == 3
    by_fn = {d.filename: d for d in gnd_resp.documents}
    assert by_fn[pdf_copy.name].readiness_status == "PARTIAL_SCAN_UNAPPROVED"
    assert by_fn[docx_copy.name].embedded_tables
    assert by_fn[md_copy.name].mentions

    # Approve scanned PDF page 4 before Step 4-6
    svc.approve_scan_pages(
        "mixed-e2e",
        pdf_sum.source_id,
        ScanApprovalReq(page_numbers=[4], rationale="Approve scanned table page for E2E."),
    )

    # Step 4 discovery -> Step 5 commit -> Step 6 certified Vault
    run4 = await svc.start_ontology_construction("mixed-e2e", OntologyConstructReq())
    assert run4.status == "COMPLETED"
    staged_ids = [c.candidate_id for c in svc.get_ontology_bundle("mixed-e2e").staged_candidates]
    assert len(staged_ids) == 2

    prof_arts = svc.project_service.list_artifacts(
        "mixed-e2e", kind=ArtifactKind.SOURCE_PROFILE, include_payload=True
    ).items
    sqlite_prof = next(
        SourceProfile.model_validate(a.payload)
        for a in prof_arts
        if a.payload and a.payload.get("source_id") == sqlite_sum.source_id
    )
    tbl_by_name = {t.table_name: t for t in sqlite_prof.tables}

    def _tbl_attrs(tname: str, bk_col: str) -> list[ConceptAttribute]:
        return [
            ConceptAttribute(
                name=c.col_name,
                logical_type=_ltype(c.sql_type),
                sql_type_hint=c.sql_type,
                nullable=(False if c.col_name == bk_col else c.nullable),
                is_business_key=(c.col_name == bk_col),
                is_pii=bool(c.pii_tags),
            )
            for c in tbl_by_name[tname].columns
        ]

    def _tbl_bindings(tname: str) -> list[ConceptTableBinding]:
        tbl = tbl_by_name[tname]
        return [
            ConceptTableBinding(
                source_id=sqlite_sum.source_id,
                table_id=tbl.table_id,
                col_name=c.col_name,
                attribute_name=c.col_name,
            )
            for c in tbl.columns
        ]

    commit_ops = [
        AddConcept(
            concept_uri="urn:asset_mgmt:InstitutionalFiler",
            concept_name="Institutional Filer",
            description="Registered institutional manager filing Form 13F.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_default="SEC_CIK",
            attributes=_tbl_attrs("institutional_filers", "filer_cik"),
            table_bindings=_tbl_bindings("institutional_filers"),
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:Holding",
            concept_name="Holding",
            description="Form 13F equity holding position.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_default="SEC_13F",
            attributes=_tbl_attrs("holdings_13f", "holding_id"),
            table_bindings=_tbl_bindings("holdings_13f"),
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:Issuer",
            concept_name="Issuer",
            description="Public corporate issuer.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_default="SEC_CIK",
            attributes=_tbl_attrs("issuers", "cik"),
            table_bindings=_tbl_bindings("issuers"),
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:Security",
            concept_name="Security",
            description="Listed tradable security.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_default="TICKER",
            attributes=_tbl_attrs("securities", "ticker"),
            table_bindings=_tbl_bindings("securities"),
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:TreasurySeries",
            concept_name="Treasury Series",
            description="US Treasury benchmark yield series.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_default="FRED",
            attributes=_tbl_attrs("treasury_rates", "series_id"),
            table_bindings=_tbl_bindings("treasury_rates"),
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:YieldCurve",
            concept_name="Yield Curve",
            description="US Treasury par yield curve observations.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_default="YC",
            attributes=_tbl_attrs("yield_curves", "curve_id"),
            table_bindings=_tbl_bindings("yield_curves"),
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:StewardshipEngagementCase",
            concept_name="Stewardship Engagement Case",
            description="Formal escalation case opened on mandate breach.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            source_citations=[
                DocumentCitationRef(
                    doc_id=md_sum.source_id,
                    page_number=1,
                    verbatim_quote="StewardshipEngagementCase",
                )
            ],
        ),
        AddConcept(
            concept_uri="urn:asset_mgmt:SelectedIncomeTaxItems",
            concept_name="Selected Income Tax Items",
            description="Selected IRS income and tax table concept.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            source_citations=[
                DocumentCitationRef(
                    doc_id=docx_sum.source_id,
                    page_number=1,
                    verbatim_quote="Selected Income and Tax Items",
                )
            ],
        ),
    ]
    val = svc.validate_ontology("mixed-e2e", OntologyValidateReq(operations=commit_ops))
    assert val.valid
    rev = svc.commit_ontology(
        "mixed-e2e",
        OntologyCommitReq(
            operations=commit_ops,
            base_revision_id=initial_rev,
            rationale="Commit mixed SQLite and document-grounded concepts.",
            committed_proposal_ids=staged_ids,
        ),
    )
    assert rev.ontology_version == "0.1.0"

    run6 = await svc.build_vault("mixed-e2e", VaultBuildReq(policy="fast"))
    assert run6.status == "COMPLETED"
    assert len(svc.list_vault_attempts("mixed-e2e", run6.run_id)) >= 1
    v_resp = svc.verify_vault("mixed-e2e")
    assert v_resp.passed
    hub_by_name = {h.hub_name: h for h in svc.get_vault_ir("mixed-e2e").hubs}
    assert hub_by_name["hub_filer"].is_planned_concept is False
    assert hub_by_name["hub_stewardship_engagement_case"].is_planned_concept is True
    assert hub_by_name["hub_selected_income_tax_items"].is_planned_concept is True


def test_uat_phase1_non_financial_mode1_cli_and_mode2_enrichment_to_duckdb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT: Non-financial Mode-1 CLI (docs/ground/project/waivers) + Mode-2 DuckDB vault proof."""
    import asyncio
    import json
    import sqlite3
    import yaml
    from typer.testing import CliRunner

    from opendv.cli.main import build_cli_app
    from opendv.models.enrichment import EnrichmentDeltaBatch, EnrichmentProposedOp
    from opendv.models.ontology import ColumnExclusionSpec, OntologyEnumeration
    from opendv.models.ontology_deltas import AddEnumeration
    from opendv.models.project import OntologyWaiverSpec
    from opendv.verifier._v6b_ontology_ap import classify_table_role_hint, waiver_id

    ws = tmp_path / "m1_ws"
    state_dir = tmp_path / "m1_state"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(tmp_path))
    monkeypatch.chdir(ws)

    # 1. Real SQLite DB (entity + lookup_enum + wide_multi_entity tables) + casual-prose MD doc
    db_path = ws / "clinic.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE ref_enc_status (sts_cd TEXT PRIMARY KEY, sts_label TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO ref_enc_status VALUES (?, ?)",
            [("1", "Inpatient"), ("2", "Outpatient")],
        )
        conn.execute(
            "CREATE TABLE encounters (encounter_id TEXT PRIMARY KEY, "
            "patient_ref TEXT NOT NULL, sts_cd TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO encounters VALUES (?, ?, ?)",
            [("ENC-101", "PAT-A1", "1"), ("ENC-102", "PAT-B2", "2")],
        )
        wide_cols = ", ".join(f"obs_{i:02d} TEXT" for i in range(12))
        conn.execute(
            "CREATE TABLE visit_wide (visit_id TEXT PRIMARY KEY, "
            f"encounter_id TEXT, provider_npi TEXT, clinic_code TEXT, {wide_cols})"
        )
        conn.execute(
            "INSERT INTO visit_wide (visit_id, encounter_id, provider_npi, clinic_code, obs_00) "
            "VALUES ('V-1', 'ENC-101', '1234567893', 'CL-01', 'Triage note')"
        )
        conn.commit()

    clause_med = (
        "The Electronic Health Record (EHR) encounter records ICD-10 E11.9 and CPT 99213 "
        "with billing NPI 1234567893 and NDC 0002-7510-01 for primary outpatient follow-up."
    )
    clause_enum = "Encounter status code values: (1) Inpatient admission and (2) Outpatient clinic."
    notes_path = ws / "clinic_notes.md"
    notes_path.write_text(
        "# Clinical Encounter Rules\n\n"
        f"From: Dr. Patel <dr.patel@clinic.org> - {clause_med} "
        "Contact alice@clinic.org for escalation.\n\n"
        f"{clause_enum}\n\n"
        "Legacy audit line has hidden SSN 123\u200b-45-6789 only.\n",
        encoding="utf-8",
    )

    # 2. Mode-1 CLI end-to-end journey (zero .opendv/ or SQLite state written)
    runner = CliRunner()
    app = build_cli_app()
    prof_path = ws / "clinic_profile.json"
    r_prof = runner.invoke(
        app,
        ["--json", "model", "profile", "--source", f"sqlite:{db_path}", "--out", str(prof_path)],
    )
    assert r_prof.exit_code == 0, r_prof.stdout

    ir_path = ws / "clinic_notes_ir.json"
    r_ext = runner.invoke(
        app, ["--json", "parse", "extract", str(notes_path), "--redact", "--out", str(ir_path)]
    )
    assert r_ext.exit_code == 0, r_ext.stdout

    r_sec = runner.invoke(app, ["--json", "ontology", "docs", "sections", "--ir", str(ir_path)])
    assert r_sec.exit_code == 0, r_sec.stdout
    sec_key = json.loads(r_sec.stdout)["data"]["sections"][0]["section_key"]

    r_search = runner.invoke(
        app, ["--json", "ontology", "docs", "search", "--ir", str(ir_path), "--query", "Inpatient"]
    )
    assert r_search.exit_code == 0, r_search.stdout
    hits = json.loads(r_search.stdout)["data"]["hits"]
    assert hits and "Inpatient" in hits[0]["text_sanitized"]
    for h in hits:
        assert "dr.patel@clinic.org" not in h["text_sanitized"]
        assert "alice@clinic.org" not in h["text_sanitized"]
        assert "<MASKED_PII>" not in h["text_sanitized"]
        assert "6789" not in h["text_sanitized"]

    r_read = runner.invoke(
        app, ["--json", "ontology", "docs", "read", "--ir", str(ir_path), "--section", sec_key]
    )
    assert r_read.exit_code == 0, r_read.stdout
    assert "ICD-10 E11.9" in "\n".join(b["text_sanitized"] for b in json.loads(r_read.stdout)["data"]["hits"])

    r_spec = runner.invoke(app, ["--json", "ontology", "spec", "--part", "enrichment"])
    assert r_spec.exit_code == 0, r_spec.stdout
    assert "EnrichmentDeltaBatch" in json.loads(r_spec.stdout)["data"]["schemas"]

    gnd_path = ws / "clinic_ground.json"
    r_gnd = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_path),
            "--query-terms",
            "EHR outpatient",
            "--out",
            str(gnd_path),
        ],
    )
    assert r_gnd.exit_code == 0, r_gnd.stdout
    gnd_data = json.loads(r_gnd.stdout)["data"]
    assert gnd_data["enrichment_packets"]
    assert gnd_data["enrichment_metrics"]["blocks_returned"] >= 1
    assert "dr.patel@clinic.org" not in json.dumps(gnd_data)

    src_prof_id = json.loads(prof_path.read_text(encoding="utf-8"))["profiles"][0]["source_id"]
    keyless_op = AddConcept(
        concept_uri="urn:healthcare:BillingNote",
        concept_name="BillingNote",
        description="Keyless bound clinical note.",
        key_authority_tier="TIER_3_LOCAL_SCOPED",
        attributes=[
            ConceptAttribute(
                name="obs_00",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            )
        ],
        table_bindings=[
            ConceptTableBinding(
                source_id=src_prof_id,
                table_id=f"{src_prof_id}:visit_wide",
                col_name="obs_00",
            )
        ],
    )
    deltas_path = ws / "deltas.json"
    deltas_path.write_text(
        EnrichmentDeltaBatch(ops=[EnrichmentProposedOp(op=keyless_op)]).model_dump_json(),
        encoding="utf-8",
    )
    r_blk = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--grounding",
            str(gnd_path),
            "--doc",
            str(notes_path),
            "--enrichment-deltas",
            str(deltas_path),
            "--steward-control",
            "off",
        ],
    )
    assert r_blk.exit_code == 0, r_blk.stdout
    enr_blk = json.loads(r_blk.stdout)["data"]["enrichment_projection"]
    assert len(enr_blk["blocked_review_deltas"]) == 1

    waiver = OntologyWaiverSpec(
        waiver_id=waiver_id("ONTW", "ONT-AP-003", "BillingNote"),
        rule_id="ONT-AP-003",
        concept_uri="urn:healthcare:BillingNote",
        rationale="UAT approved keyless note waiver.",
    )
    waivers_path = ws / "waivers.yaml"
    waivers_path.write_text(
        yaml.safe_dump({"waivers": [waiver.model_dump(mode="json")]}),
        encoding="utf-8",
    )
    r_ok = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--grounding",
            str(gnd_path),
            "--doc",
            str(notes_path),
            "--enrichment-deltas",
            str(deltas_path),
            "--steward-control",
            "off",
            "--ontology-waivers",
            str(waivers_path),
        ],
    )
    assert r_ok.exit_code == 0, r_ok.stdout
    enr_ok = json.loads(r_ok.stdout)["data"]["enrichment_projection"]
    assert enr_ok["blocked_review_deltas"] == []
    assert len(enr_ok["auto_staged_deltas"]) == 1
    assert not (ws / ".opendv").exists()
    assert not list(state_dir.rglob("*.sqlite"))

    # 3. Mode-2 OpenDVService + Gate-1 roles + Gate-V4 citation + real DuckDB vault proof
    svc_ws = tmp_path / "m2_ws"
    svc_ws.mkdir(parents=True, exist_ok=True)
    hc_db = svc_ws / "clinic.sqlite"
    hc_md = svc_ws / "clinic_notes.md"
    shutil.copy2(db_path, hc_db)
    shutil.copy2(notes_path, hc_md)
    monkeypatch.setenv("OPENDV_HOME", str(svc_ws / ".opendv"))

    def _m2_sel(req: AgentTurnRequest) -> MockTurnScript:
        if req.agent_id == "ship-vault":
            sv_ref: OpenDVService = m2_holder["svc"]
            s_prof = SourceProfile.model_validate(
                sv_ref.project_service.get_artifact(
                    "hc-uat", kind=ArtifactKind.SOURCE_PROFILE, key=m2_holder["sql_sid"]
                ).payload
            )
            enc_t = next(t for t in s_prof.tables if t.table_name == "encounters")
            ont_ver = sv_ref.get_ontology_bundle("hc-uat").ontology.ontology_version
            return MockTurnScript(
                structured_output=DraftVaultIR(
                    project_id="hc-uat",
                    ontology_version=ont_ver,
                    wave_number=1,
                    hubs=[
                        DraftHubSpec(
                            hub_name="hub_encounter",
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            business_keys=[
                                BusinessKeyPart(
                                    table_id=enc_t.table_id,
                                    col_name="encounter_id",
                                    source_id=m2_holder["sql_sid"],
                                    key_tier="TIER_2_ENTERPRISE_SOR",
                                    bkcc_value="HC_EHR",
                                )
                            ],
                            source_bindings=[
                                DraftSourceBinding(
                                    source_id=m2_holder["sql_sid"],
                                    table_id=enc_t.table_id,
                                    col_mappings={"encounter_id": "encounter_id"},
                                )
                            ],
                        ),
                        DraftHubSpec(
                            hub_name="hub_clinical_policy",
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            is_planned_concept=True,
                            business_keys=[],
                            source_bindings=[],
                        ),
                    ],
                    satellites=[
                        DraftSatelliteSpec(
                            sat_name="sat_encounter_core",
                            sat_kind="STANDARD",
                            parent_name="hub_encounter",
                            source_bindings=[
                                DraftSourceBinding(
                                    source_id=m2_holder["sql_sid"],
                                    table_id=enc_t.table_id,
                                    col_mappings={"patient_ref": "patient_ref", "sts_cd": "sts_cd"},
                                )
                            ],
                            attributes=[
                                DraftField(name="patient_ref", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                                DraftField(name="sts_cd", logical_type="UTF8_STRING", nullable=False, is_pii=False),
                            ],
                        )
                    ],
                    column_triage=[
                        ColumnTriageEntry(
                            table_id=enc_t.table_id,
                            col_name="encounter_id",
                            disposition="MODELED",
                            target_ref="hub_encounter",
                        ),
                        *[
                            ColumnTriageEntry(
                                table_id=enc_t.table_id,
                                col_name=cn,
                                disposition="MODELED",
                                target_ref="sat_encounter_core",
                            )
                            for cn in ("patient_ref", "sts_cd")
                        ],
                        *[
                            ColumnTriageEntry(
                                table_id=t.table_id,
                                col_name=c.col_name,
                                disposition="OMITTED_INTENTIONALLY",
                                rationale="Lookup/wide table deferred in Wave-1 UAT.",
                            )
                            for t in s_prof.tables
                            if t.table_name != "encounters"
                            for c in t.columns
                        ],
                    ],
                )
            )
        if req.agent_id == "dv-semantic-critic":
            return MockTurnScript(structured_output=SemanticCriticVerdict(score=94, findings=[]))
        if req.agent_id == "dv-horizon-critic":
            return MockTurnScript(structured_output=HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE"))
        return MockTurnScript(text_output="{}")

    m2_holder: dict[str, Any] = {}
    m2_svc = OpenDVService(svc_ws, state_dir=tmp_path / "m2_state", harness=DeterministicMockHarness(selector=_m2_sel))
    m2_holder["svc"] = m2_svc
    hc_init = m2_svc.init_project(ProjectInitReq(project_id="hc-uat", domain_namespace="healthcare"))
    assert hc_init.active_ontology_rev_id is not None
    sql_sum = m2_svc.attach_source("hc-uat", SourceAttachReq(kind="sqlite", uri_or_filename=str(hc_db)))
    md_hc = m2_svc.attach_source("hc-uat", SourceAttachReq(kind="markdown", uri_or_filename=str(hc_md)))
    m2_holder["sql_sid"] = sql_sum.source_id

    hc_prof = SourceProfile.model_validate(
        m2_svc.project_service.get_artifact(
            "hc-uat", kind=ArtifactKind.SOURCE_PROFILE, key=sql_sum.source_id
        ).payload
    )
    roles_by_tbl = {t.table_name: classify_table_role_hint(t).role for t in hc_prof.tables}
    assert roles_by_tbl == {
        "ref_enc_status": "lookup_enum_table",
        "encounters": "entity_table",
        "visit_wide": "wide_multi_entity_candidate",
    }
    enc_tbl = next(t for t in hc_prof.tables if t.table_name == "encounters")
    ref_tbl = next(t for t in hc_prof.tables if t.table_name == "ref_enc_status")
    wide_tbl = next(t for t in hc_prof.tables if t.table_name == "visit_wide")
    hc_exclusions = [
        ColumnExclusionSpec(
            source_id=sql_sum.source_id,
            table_id=wide_tbl.table_id,
            col_name=c.col_name,
            category="user_excluded",
            rationale="Wide multi-entity table deferred to Wave 2 after Gate-1 review.",
        )
        for c in wide_tbl.columns
    ]
    hc_ops: list[Any] = [
        AddEnumeration(
            enumeration=OntologyEnumeration(
                enum_uri="urn:healthcare:enum:EncounterStatus",
                enumeration_name="EncounterStatus",
                description="Clinical encounter admission/visit setting code.",
                target_reference_table="ref_enc_status",
                codes={"1": "Inpatient", "2": "Outpatient"},
                source_table_bindings=[
                    ConceptTableBinding(
                        source_id=sql_sum.source_id,
                        table_id=ref_tbl.table_id,
                        col_name=c.col_name,
                    )
                    for c in ref_tbl.columns
                ],
                source_citations=[
                    DocumentCitationRef(doc_id=md_hc.source_id, page_number=1, verbatim_quote=clause_enum)
                ],
            )
        ),
        AddConcept(
            concept_uri="urn:healthcare:Encounter",
            concept_name="Encounter",
            description="Clinical patient encounter.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            bkcc_default="HC_EHR",
            attributes=[
                ConceptAttribute(name="encounter_id", logical_type="UTF8_STRING", sql_type_hint="TEXT", nullable=False, is_business_key=True, is_pii=False),
                ConceptAttribute(name="patient_ref", logical_type="UTF8_STRING", sql_type_hint="TEXT", nullable=False, is_business_key=False, is_pii=False),
                ConceptAttribute(name="sts_cd", logical_type="UTF8_STRING", sql_type_hint="TEXT", nullable=False, is_business_key=False, is_pii=False),
            ],
            table_bindings=[
                ConceptTableBinding(source_id=sql_sum.source_id, table_id=enc_tbl.table_id, col_name=c, attribute_name=c)
                for c in ("encounter_id", "patient_ref", "sts_cd")
            ],
        ),
        AddConcept(
            concept_uri="urn:healthcare:ClinicalPolicy",
            concept_name="Clinical Policy",
            description="Outpatient encounter EHR coding rules.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            source_citations=[
                DocumentCitationRef(doc_id=md_hc.source_id, page_number=1, verbatim_quote=clause_enum)
            ],
        ),
    ]
    val_hc = m2_svc.validate_ontology(
        "hc-uat", OntologyValidateReq(operations=hc_ops, confirmed_exclusions=hc_exclusions)
    )
    assert val_hc.valid, val_hc.diagnostics
    m2_svc.commit_ontology(
        "hc-uat",
        OntologyCommitReq(
            operations=hc_ops,
            base_revision_id=hc_init.active_ontology_rev_id,
            rationale="Commit UAT.",
            confirmed_exclusions=hc_exclusions,
        ),
    )

    async def _run_mode2() -> None:
        run_v = await m2_svc.build_vault("hc-uat", VaultBuildReq(policy="fast"))
        assert run_v.status == "COMPLETED"
        assert m2_svc.verify_vault("hc-uat").passed is True

    asyncio.run(_run_mode2())
