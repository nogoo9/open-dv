"""Healthcare Clinical (FHIR/OMOP) Graph A & DraftVaultIR builder (Task 3.4-B)."""

from __future__ import annotations

from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import (
    DraftStagingSpec,
    DraftVaultIR,
    LateralUnnestSpec,
    StructuredExtractSpec,
)
from tests.benchmarks._five_domain_fixtures import FiveDomainBenchmarkFixture
from tests.benchmarks._five_domain_vault_common import (
    DEC_18_4,
    auto_triage,
    ca_attr,
    con_spec,
    cq_spec,
    df_field,
    enum_spec,
    hub_spec,
    lnk_spec,
    lp_part,
    rel_spec,
    sat_spec,
    tb_bind,
)


def build_healthcare(
    fix: FiveDomainBenchmarkFixture, profiles: list[SourceProfile], pack_sha: str
) -> tuple[GraphAOntology, DraftVaultIR]:
    """Build Healthcare Graph A + DraftVaultIR with MAS LOINC unnest & role-playing NPI."""
    ns, s1, pid = "urn:opendv:eval:healthcare", "clinical_ehr", fix.reference_pack_id
    t_pat, t_prc, t_cnd = f"{s1}:pat_mstr", f"{s1}:practitioners", f"{s1}:diagnoses"
    t_enc, t_obs, t_ref = f"{s1}:enc_hdr", f"{s1}:obs_fhir_feed", f"{s1}:ref_encounter_status"
    e_stat = f"{ns}/ref_encounter_status"
    concepts = [
        con_spec(ns, "Patient", "TIER_2_ENTERPRISE_SOR",
                 [ca_attr("patient_id", bk=True), ca_attr("mrn"), ca_attr("sex_cd"), ca_attr("pat_full_name", pii=True), ca_attr("pat_ssn", pii=True), ca_attr("pat_dob", "DATE32", pii=True)],
                 [tb_bind(s1, t_pat, c) for c in ("patient_id", "pat_ssn", "pat_dob", "pat_full_name")],
                 bkcc="EHR_MPI", std_uri="http://hl7.org/fhir/Patient", pack_id=pid, pack_sha=pack_sha, gov_tags=["PII_ISOLATION"]),
        con_spec(ns, "Practitioner", "TIER_1_GLOBAL_STANDARD",
                 [ca_attr("npi", bk=True), ca_attr("specialty_cd")],
                 [tb_bind(s1, t_prc, "npi"), tb_bind(s1, t_prc, "specialty_cd")],
                 bkcc="CMS_NPI", std_uri="http://hl7.org/fhir/Practitioner", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "Encounter", "TIER_2_ENTERPRISE_SOR",
                 [ca_attr("encounter_id", bk=True), ca_attr("status_code", enum_uri=e_stat), ca_attr("dosage_mg", DEC_18_4), ca_attr("dose_uom"), ca_attr("applied_dts", "DATE32", temporal="bitemporal_effective")],
                 [tb_bind(s1, t_enc, c) for c in ("encounter_id", "status_code", "applied_dts")],
                 bkcc="EHR_ENC", std_uri="http://hl7.org/fhir/Encounter", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "Condition", "TIER_1_GLOBAL_STANDARD",
                 [ca_attr("icd10_code", bk=True), ca_attr("chapter_cd"), ca_attr("short_desc")],
                 [tb_bind(s1, t_cnd, "icd10_code"), tb_bind(s1, t_cnd, "chapter_cd")],
                 bkcc="WHO_ICD10", std_uri="http://hl7.org/fhir/Condition", pack_id=pid, pack_sha=pack_sha),
        con_spec(ns, "Observation", "TIER_2_ENTERPRISE_SOR",
                 [ca_attr("observation_id", bk=True), ca_attr("effective_dts", "TIMESTAMP_UTC_US", temporal="event_timestamp"), ca_attr("component_seq", "INT64"), ca_attr("loinc_code"), ca_attr("val_num", DEC_18_4), ca_attr("ucum_cd")],
                 [tb_bind(s1, t_obs, "observation_id"), tb_bind(s1, t_obs, "effective_dts")],
                 bkcc="EHR_OBS", std_uri="http://hl7.org/fhir/Observation", pack_id=pid, pack_sha=pack_sha),
    ]
    rels = [
        rel_spec(ns, "lnk_patient_encounter", "Patient", "Encounter", t_enc, ["patient_id", "encounter_id"], ["encounter_id"]),
        rel_spec(ns, "lnk_encounter_practitioner", "Encounter", "Practitioner", t_enc, ["encounter_id", "att_phys_id"], ["npi"]),
        rel_spec(ns, "lnk_encounter_condition", "Encounter", "Condition", t_enc, ["encounter_id", "icd10_code"], ["icd10_code"]),
        rel_spec(ns, "lnk_encounter_observation", "Encounter", "Observation", t_obs, ["encounter_id", "observation_id"], ["observation_id"]),
    ]
    enums = [enum_spec(ns, "ref_encounter_status", {"INP": "Inpatient", "DIS": "Discharged", "AMD": "Amended"}, s1, t_ref, "status_code")]
    cqs = [
        cq_spec(ns, "CQ-HC-01", "Encounters with distinct attending and admitting physicians", "Encounter", ["Encounter", "Practitioner"], ["lnk_encounter_practitioner"], [("Encounter", "encounter_id", "NONE"), ("Practitioner", "npi", "NONE")]),
        cq_spec(ns, "CQ-HC-02", "Unnested LOINC 8480-6 and 8462-4 component readings per observation", "Observation", ["Observation", "Encounter"], ["lnk_encounter_observation"], [("Observation", "observation_id", "NONE"), ("Observation", "loinc_code", "NONE"), ("Observation", "val_num", "NONE")]),
        cq_spec(ns, "CQ-HC-03", "Encounter cohort by ICD-10 diagnosis without HIPAA PII", "Patient", ["Patient", "Encounter", "Condition"], ["lnk_patient_encounter", "lnk_encounter_condition"], [("Condition", "icd10_code", "NONE"), ("Encounter", "encounter_id", "COUNT_DISTINCT")], aggs=["Condition"]),
        cq_spec(ns, "CQ-HC-04", "Encounter status counts joined to ref_encounter_status", "Encounter", ["Encounter"], [], [("Encounter", "status_code", "NONE"), ("Encounter", "encounter_id", "COUNT_DISTINCT")], aggs=["Encounter"]),
    ]
    ont = GraphAOntology(ontology_version="2.0.0", domain_namespace=ns, concepts=concepts, relationships=rels, enumerations=enums, competency_questions=cqs)
    staging = [
        DraftStagingSpec(
            source_id=s1, table_id=t_obs,
            lateral_unnests=[LateralUnnestSpec(source_col="components_json", json_array_path=("component",), unnest_alias="comp_item", ordinality_col="component_seq")],
            structured_extracts=[
                StructuredExtractSpec(target_col="loinc_code", source_ref="comp_item", extract_kind="JSON_PATH", path_segments=("loinc_code",), logical_type="UTF8_STRING"),
                StructuredExtractSpec(target_col="val_num", source_ref="comp_item", extract_kind="JSON_PATH", path_segments=("val_num",), logical_type=DEC_18_4),
                StructuredExtractSpec(target_col="ucum_cd", source_ref="comp_item", extract_kind="JSON_PATH", path_segments=("ucum_cd",), logical_type="UTF8_STRING"),
            ],
        )
    ]
    hubs = [
        hub_spec("hub_patient", f"{ns}/Patient", "TIER_2_ENTERPRISE_SOR", [(s1, t_pat, "patient_id", "EHR_MPI")]),
        hub_spec("hub_practitioner", f"{ns}/Practitioner", "TIER_1_GLOBAL_STANDARD", [(s1, t_prc, "npi", "GLOBAL")]),
        hub_spec("hub_encounter", f"{ns}/Encounter", "TIER_2_ENTERPRISE_SOR", [(s1, t_enc, "encounter_id", "EHR_ENC")]),
        hub_spec("hub_condition", f"{ns}/Condition", "TIER_1_GLOBAL_STANDARD", [(s1, t_cnd, "icd10_code", "GLOBAL")]),
        hub_spec("hub_observation", f"{ns}/Observation", "TIER_2_ENTERPRISE_SOR", [(s1, t_obs, "observation_id", "EHR_OBS")]),
    ]
    links = [
        lnk_spec("lnk_patient_encounter", f"{ns}/lnk_patient_encounter", [lp_part("hub_patient", "patient", "hk_patient", ["patient_id"]), lp_part("hub_encounter", "encounter", "hk_encounter", ["encounter_id"])], s1, t_enc),
        lnk_spec("lnk_encounter_practitioner", f"{ns}/lnk_encounter_practitioner", [lp_part("hub_encounter", "encounter", "hk_encounter", ["encounter_id"]), lp_part("hub_practitioner", "attending", "hk_practitioner_attending", ["att_phys_id"]), lp_part("hub_practitioner", "admitting", "hk_practitioner_admitting", ["adm_phys_id"])], s1, t_enc),
        lnk_spec("lnk_encounter_condition", f"{ns}/lnk_encounter_condition", [lp_part("hub_encounter", "encounter", "hk_encounter", ["encounter_id"]), lp_part("hub_condition", "condition", "hk_condition", ["icd10_code"])], s1, t_enc),
        lnk_spec("lnk_encounter_observation", f"{ns}/lnk_encounter_observation", [lp_part("hub_encounter", "encounter", "hk_encounter", ["encounter_id"]), lp_part("hub_observation", "observation", "hk_observation", ["observation_id"])], s1, t_obs),
    ]
    sats = [
        sat_spec("sat_patient", "hub_patient", s1, t_pat, [df_field("mrn"), df_field("sex_cd")]),
        sat_spec("sat_patient_pii", "hub_patient", s1, t_pat, [df_field("pat_full_name", pii=True), df_field("pat_ssn", pii=True), df_field("pat_dob", "DATE32", pii=True)], kind="PII"),
        sat_spec("sat_practitioner", "hub_practitioner", s1, t_prc, [df_field("specialty_cd")]),
        sat_spec("sat_encounter", "hub_encounter", s1, t_enc, [df_field("status_code"), df_field("dosage_mg", DEC_18_4), df_field("dose_uom")], bitemporal=True, applied_dts="applied_dts"),
        sat_spec("sat_condition", "hub_condition", s1, t_cnd, [df_field("chapter_cd"), df_field("short_desc")]),
        sat_spec("sat_observation_hdr", "hub_observation", s1, t_obs, [df_field("effective_dts", "TIMESTAMP_UTC_US")]),
        sat_spec("mas_observation_component", "hub_observation", s1, t_obs, [df_field("component_seq", "INT64", nullable=False), df_field("loinc_code"), df_field("val_num", DEC_18_4), df_field("ucum_cd")], kind="MAS", cdks=["component_seq"]),
    ]
    draft = DraftVaultIR(project_id=fix.domain_id, ontology_version="2.0.0", wave_number=1, staging_specs=staging, hubs=hubs, links=links, satellites=sats)
    return ont, draft.model_copy(update={"column_triage": auto_triage(profiles, draft)})
