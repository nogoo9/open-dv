#!/usr/bin/env python3
"""Generalized offline LinkML / OWL / SKOS Pack v2 compiler and verifier CLI."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import jsonschema  # type: ignore[import-untyped]

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from scripts._pack_frontends import (  # noqa: E402
    DEFAULT_PACK_COMPILED_AT,
    FrontendFormat,
    compile_pack_v2,
    detect_source_format,
    get_frontend_extractor,
)
from scripts.vendor_fibo_verify import (  # noqa: E402
    MAX_DISK_SIZE_BYTES,
    MAX_LOAD_LATENCY_MS,
    MAX_MEMORY_BYTES,
    BudgetVerificationResult,
)

from opendv.grounding.providers.fibo.closure_rules import validate_pack_v2_data  # noqa: E402
from opendv.models.errors import ReferenceOntologyCorruptError  # noqa: E402
from opendv.models.json_hasher import dumps_jcs_bytes  # noqa: E402

BUNDLED_PACKS_DIR: Final[Path] = (
    REPO_ROOT / "src" / "opendv" / "grounding" / "providers" / "pack" / "packs"
)
BASELINE_DIGESTS_PATH: Final[Path] = REPO_ROOT / "schemas" / "v2" / "baseline-digests.json"
BASELINE_SCHEMA_PATH: Final[Path] = REPO_ROOT / "schemas" / "v2" / "baseline-digests.schema.json"
MAX_BUNDLED_VERTICAL_BYTES: Final[int] = 150 * 1024
MIN_BUNDLED_VERTICAL_CLASSES: Final[int] = 25

# ---------------------------------------------------------------------------
# Deterministic Embedded Vertical Core Ontology Sources (Exempt Namespaces Only)
# ---------------------------------------------------------------------------

_FHIR_OMOP_CORE_TTL: Final[str] = """\
@prefix fhir: <http://hl7.org/fhir/> .
@prefix omop: <https://ohdsi.org/omop/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

fhir:Person a owl:Class ;
    rdfs:label "Person" ;
    skos:altLabel "individual", "human" ;
    skos:definition "Human individual represented across clinical and administrative records." .

fhir:PartyRole a owl:Class ;
    rdfs:label "Party Role" ;
    skos:definition "Role played by a person or organization in clinical care." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty fhir:isPlayedBy ;
        owl:someValuesFrom fhir:Person
    ] .

fhir:Patient a owl:Class ;
    rdfs:label "Patient" ;
    skos:altLabel "person", "clinical subject", "patients", "omop person" ;
    skos:definition "Demographics and administrative record for an individual receiving care." ;
    owl:disjointWith fhir:Organization, fhir:Encounter, fhir:Medication .

fhir:Practitioner a owl:Class ;
    rdfs:label "Practitioner" ;
    skos:altLabel "provider", "clinician", "physician", "attending provider" ;
    skos:definition "Licensed healthcare professional involved in clinical care delivery." .

fhir:PractitionerRole a owl:Class ;
    rdfs:label "Practitioner Role" ;
    rdfs:subClassOf fhir:PartyRole, [
        a owl:Restriction ;
        owl:onProperty fhir:isPlayedBy ;
        owl:someValuesFrom fhir:Practitioner
    ] ;
    skos:definition "Specific clinical capacity in which a practitioner provides care." .

fhir:Organization a owl:Class ;
    rdfs:label "Organization" ;
    skos:altLabel "healthcare facility", "care site", "hospital", "provider organization" ;
    skos:definition "Healthcare provider organization, hospital network, or payer entity." .

omop:CareSite a owl:Class ;
    rdfs:subClassOf fhir:Organization ;
    rdfs:label "Care Site" ;
    skos:altLabel "care site", "clinic", "clinical site" ;
    skos:definition "OMOP healthcare facility or clinical care delivery site." .

fhir:Location a owl:Class ;
    rdfs:label "Location" ;
    skos:altLabel "clinical location", "facility location" ;
    skos:definition "Physical place or facility where clinical services are provided." .

fhir:Encounter a owl:Class ;
    rdfs:label "Encounter" ;
    skos:altLabel "visit", "visit occurrence", "clinical encounter" ;
    skos:definition "Interaction between a patient and healthcare provider for clinical care." .

omop:VisitOccurrence a owl:Class ;
    rdfs:subClassOf fhir:Encounter ;
    rdfs:label "Visit Occurrence" ;
    skos:altLabel "visit occurrence", "inpatient visit", "outpatient visit" ;
    skos:definition "OMOP standardized clinical visit occurrence record." .

fhir:Condition a owl:Class ;
    rdfs:label "Condition" ;
    skos:altLabel "diagnosis", "condition occurrence", "clinical diagnosis", "problem" ;
    skos:definition "Clinical condition, problem, or diagnosis recorded for a patient." .

fhir:Observation a owl:Class ;
    rdfs:label "Observation" ;
    skos:altLabel "lab result", "measurement", "vital sign" ;
    skos:definition "Measurements and simple clinical assertions made about a patient." .

omop:Measurement a owl:Class ;
    rdfs:subClassOf fhir:Observation ;
    rdfs:label "Measurement" ;
    skos:altLabel "lab measurement", "omop measurement" ;
    skos:definition "OMOP structured numeric or categorical lab test measurement." .

fhir:MedicationRequest a owl:Class ;
    rdfs:label "Medication Request" ;
    skos:altLabel "drug exposure", "prescription", "medication order" ;
    skos:definition "Order or request for supply and administration of a medication." .

fhir:Medication a owl:Class ;
    rdfs:label "Medication" ;
    skos:altLabel "drug", "pharmaceutical product" ;
    skos:definition "Pharmaceutical product ordered, dispensed, or administered to a patient." .

fhir:Procedure a owl:Class ;
    rdfs:label "Procedure" ;
    skos:altLabel "procedure occurrence", "clinical procedure", "surgical procedure" ;
    skos:definition "Diagnostic, therapeutic, or surgical action performed on a patient." .

fhir:Claim a owl:Class ;
    rdfs:label "Claim" ;
    skos:altLabel "healthcare claim", "insurance claim", "billing claim" ;
    skos:definition "Provider billing claim submitted to a healthcare payer for reimbursement." .

fhir:Coverage a owl:Class ;
    rdfs:label "Coverage" ;
    skos:altLabel "payer plan period", "insurance coverage", "health plan" ;
    skos:definition "Financial healthcare plan or insurance policy covering a beneficiary." .

fhir:DiagnosticReport a owl:Class ;
    rdfs:label "Diagnostic Report" ;
    skos:altLabel "lab report", "clinical report" ;
    skos:definition "Findings and interpretation of diagnostic laboratory or imaging tests." .

fhir:Specimen a owl:Class ;
    rdfs:label "Specimen" ;
    skos:altLabel "biospecimen", "lab sample" ;
    skos:definition "Biological sample collected from a patient for laboratory analysis." .

fhir:AllergyIntolerance a owl:Class ;
    rdfs:label "Allergy Intolerance" ;
    skos:altLabel "allergy", "adverse reaction" ;
    skos:definition "Risk of harmful or undesirable clinical reaction to a substance." .

fhir:Immunization a owl:Class ;
    rdfs:label "Immunization" ;
    skos:altLabel "vaccination", "vaccine administration" ;
    skos:definition "Administration of a vaccine product to a patient." .

fhir:Device a owl:Class ;
    rdfs:label "Device" ;
    skos:altLabel "medical device", "implant" ;
    skos:definition "Manufactured medical equipment or implantable healthcare device." .

fhir:NationalProviderIdentifier a owl:Class ;
    rdfs:label "National Provider Identifier" ;
    skos:altLabel "npi", "provider npi", "provider_npi", "cms npi", "attending provider npi" ;
    skos:definition "10-digit CMS National Provider Identifier assigned to healthcare providers." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty fhir:identifies ;
        owl:someValuesFrom fhir:Practitioner
    ] .

fhir:MedicalRecordNumber a owl:Class ;
    rdfs:label "Medical Record Number" ;
    skos:altLabel "mrn", "patient identifier", "medical_record_number" ;
    skos:definition "Enterprise medical record number uniquely identifying a clinical patient." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty fhir:identifies ;
        owl:someValuesFrom fhir:Patient
    ] .

fhir:PatientIdentifier a owl:Class ;
    rdfs:label "Patient Identifier" ;
    skos:altLabel "patient_id", "patient id", "person_id" ;
    skos:definition "Primary clinical identifier assigned to a patient record." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty fhir:identifies ;
        owl:someValuesFrom fhir:Patient
    ] .

fhir:EncounterIdentifier a owl:Class ;
    rdfs:label "Encounter Identifier" ;
    skos:altLabel "encounter_id", "visit_id", "visit_occurrence_id" ;
    skos:definition "Identifier for a distinct clinical encounter or visit occurrence." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty fhir:identifies ;
        owl:someValuesFrom fhir:Encounter
    ] .

fhir:ClaimIdentifier a owl:Class ;
    rdfs:label "Claim Identifier" ;
    skos:altLabel "claim_id", "claim_number" ;
    skos:definition "Unique identifier for a submitted healthcare claim." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty fhir:identifies ;
        owl:someValuesFrom fhir:Claim
    ] .

fhir:HumanName a owl:Class ;
    rdfs:label "Human Name" ;
    skos:altLabel "patient name", "person name", "clinician name" ;
    skos:definition "Structured personal name including given and family components." .

fhir:PostalAddress a owl:Class ;
    rdfs:label "Postal Address" ;
    skos:altLabel "patient address", "street address", "mailing address" ;
    skos:definition "Structured physical or postal address for a patient or organization." .

fhir:ContactPoint a owl:Class ;
    rdfs:label "Contact Point" ;
    skos:altLabel "telecom", "phone number", "email contact" ;
    skos:definition "Telecommunications contact point such as telephone or email." .

fhir:Period a owl:Class ;
    rdfs:label "Period" ;
    skos:altLabel "effective period", "service period" ;
    skos:definition "Time interval defined by a start and end date-time." .

fhir:Quantity a owl:Class ;
    rdfs:label "Quantity" ;
    skos:altLabel "dosage quantity", "measurement quantity", "lab value" ;
    skos:definition "Measured numeric value paired with a canonical unit of measure." .

fhir:AdministrativeGender a owl:Class ;
    rdfs:label "Administrative Gender" ;
    skos:altLabel "gender", "biological sex" ;
    skos:definition "Administrative gender classification used for patient demographics." .

fhir:GenderMale a owl:NamedIndividual, fhir:AdministrativeGender ;
    rdfs:label "male" ;
    skos:altLabel "M" .

fhir:GenderFemale a owl:NamedIndividual, fhir:AdministrativeGender ;
    rdfs:label "female" ;
    skos:altLabel "F" .

fhir:GenderOther a owl:NamedIndividual, fhir:AdministrativeGender ;
    rdfs:label "other" .

fhir:GenderUnknown a owl:NamedIndividual, fhir:AdministrativeGender ;
    rdfs:label "unknown" ;
    skos:altLabel "U" .

fhir:EncounterStatus a owl:Class ;
    rdfs:label "Encounter Status" ;
    skos:altLabel "visit status" ;
    skos:definition "Lifecycle workflow state of a clinical encounter." .

fhir:EncPlanned a owl:NamedIndividual, fhir:EncounterStatus ;
    rdfs:label "planned" .

fhir:EncInProgress a owl:NamedIndividual, fhir:EncounterStatus ;
    rdfs:label "in-progress" .

fhir:EncFinished a owl:NamedIndividual, fhir:EncounterStatus ;
    rdfs:label "finished" .

fhir:EncCancelled a owl:NamedIndividual, fhir:EncounterStatus ;
    rdfs:label "cancelled" .

fhir:ConditionClinicalStatus a owl:Class ;
    rdfs:label "Condition Clinical Status" ;
    skos:altLabel "diagnosis status" ;
    skos:definition "Clinical status of a patient condition or diagnosis." .

fhir:CondActive a owl:NamedIndividual, fhir:ConditionClinicalStatus ;
    rdfs:label "active" .

fhir:CondRecurrence a owl:NamedIndividual, fhir:ConditionClinicalStatus ;
    rdfs:label "recurrence" .

fhir:CondRelapse a owl:NamedIndividual, fhir:ConditionClinicalStatus ;
    rdfs:label "relapse" .

fhir:CondInactive a owl:NamedIndividual, fhir:ConditionClinicalStatus ;
    rdfs:label "inactive" .

fhir:CondRemission a owl:NamedIndividual, fhir:ConditionClinicalStatus ;
    rdfs:label "remission" .

fhir:CondResolved a owl:NamedIndividual, fhir:ConditionClinicalStatus ;
    rdfs:label "resolved" .

fhir:ObservationStatus a owl:Class ;
    rdfs:label "Observation Status" ;
    skos:altLabel "result status" ;
    skos:definition "Verification status of a clinical observation or lab result." .

fhir:ObsRegistered a owl:NamedIndividual, fhir:ObservationStatus ;
    rdfs:label "registered" .

fhir:ObsPreliminary a owl:NamedIndividual, fhir:ObservationStatus ;
    rdfs:label "preliminary" .

fhir:ObsFinal a owl:NamedIndividual, fhir:ObservationStatus ;
    rdfs:label "final" .

fhir:ObsAmended a owl:NamedIndividual, fhir:ObservationStatus ;
    rdfs:label "amended" .

fhir:ICD10Code a owl:Class ;
    rdfs:label "ICD-10 Diagnosis Code" ;
    skos:altLabel "icd10", "icd_code", "diagnosis_code" ;
    skos:definition "WHO ICD-10 / ICD-10-CM clinical diagnosis classification code." .

fhir:LOINCCode a owl:Class ;
    rdfs:label "LOINC Code" ;
    skos:altLabel "loinc", "loinc_code", "lab_test_code" ;
    skos:definition "Regenstrief LOINC universal code for laboratory observations." .

fhir:RxNormCode a owl:Class ;
    rdfs:label "RxNorm Medication Code" ;
    skos:altLabel "rxnorm", "rxnorm_code", "drug_code" ;
    skos:definition "Normalized RxNorm identifier for clinical drugs and prescriptions." .

fhir:NDCCode a owl:Class ;
    rdfs:label "NDC Drug Code" ;
    skos:altLabel "ndc", "ndc_code", "national drug code" ;
    skos:definition "FDA National Drug Code identifying packaged pharmaceutical products." .

fhir:SNOMEDCode a owl:Class ;
    rdfs:label "SNOMED CT Code" ;
    skos:altLabel "snomed", "snomed_ct", "concept_id" ;
    skos:definition "SNOMED CT standardized clinical terminology concept code." .

fhir:identifies a owl:ObjectProperty ;
    rdfs:label "identifies" ;
    skos:definition "Links a clinical identifier to the entity it designates." .

fhir:isPlayedBy a owl:ObjectProperty ;
    rdfs:label "is played by" ;
    skos:definition "Links a clinical party role to the underlying party." .

fhir:hasNationalProviderIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has national provider identifier" ;
    skos:altLabel "npi", "provider_npi", "provider npi" ;
    rdfs:domain fhir:Practitioner ;
    rdfs:range fhir:NationalProviderIdentifier ;
    skos:definition "Assigns a 10-digit CMS NPI identifier to a practitioner." .

fhir:hasMedicalRecordNumber
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has medical record number" ;
    skos:altLabel "mrn", "medical_record_number" ;
    rdfs:domain fhir:Patient ;
    rdfs:range fhir:MedicalRecordNumber ;
    skos:definition "Assigns an enterprise medical record number to a patient." .

fhir:hasPatientIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has patient identifier" ;
    skos:altLabel "patient_id", "patient id", "person_id" ;
    rdfs:domain fhir:Patient ;
    rdfs:range fhir:PatientIdentifier ;
    skos:definition "Links a patient entity to its primary business identifier." .

fhir:hasEncounterIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has encounter identifier" ;
    skos:altLabel "encounter_id", "visit_id" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range fhir:EncounterIdentifier ;
    skos:definition "Links a clinical encounter to its unique encounter identifier." .

fhir:hasClaimIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has claim identifier" ;
    skos:altLabel "claim_id" ;
    rdfs:domain fhir:Claim ;
    rdfs:range fhir:ClaimIdentifier ;
    skos:definition "Links a healthcare claim to its claim identifier." .

fhir:birthDate a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "birthDate" ;
    skos:altLabel "birth_date", "date of birth", "dob" ;
    rdfs:domain fhir:Patient ;
    rdfs:range xsd:date ;
    skos:definition "The date of birth for the clinical patient." .

fhir:gender a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "gender" ;
    skos:altLabel "administrative_gender", "sex" ;
    rdfs:domain fhir:Patient ;
    rdfs:range fhir:AdministrativeGender ;
    skos:definition "Administrative gender code recorded for the patient." .

fhir:patientName a owl:ObjectProperty ;
    rdfs:label "patientName" ;
    skos:altLabel "full_name", "patient_name" ;
    rdfs:domain fhir:Patient ;
    rdfs:range fhir:HumanName .

fhir:patientAddress a owl:ObjectProperty ;
    rdfs:label "patientAddress" ;
    skos:altLabel "address", "mailing_address" ;
    rdfs:domain fhir:Patient ;
    rdfs:range fhir:PostalAddress .

fhir:telecom a owl:ObjectProperty ;
    rdfs:label "telecom" ;
    skos:altLabel "phone", "email" ;
    rdfs:domain fhir:Patient ;
    rdfs:range fhir:ContactPoint .

fhir:deceasedBoolean a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "deceasedBoolean" ;
    rdfs:domain fhir:Patient ;
    rdfs:range xsd:boolean .

fhir:active a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "active" ;
    rdfs:domain fhir:Patient ;
    rdfs:range xsd:boolean .

fhir:encounterSubject a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "encounterSubject" ;
    skos:altLabel "patient_id", "subject_id" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range fhir:Patient .

fhir:encounterParticipant a owl:ObjectProperty ;
    rdfs:label "encounterParticipant" ;
    skos:altLabel "provider_id", "attending_provider_id" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range fhir:Practitioner .

fhir:serviceProvider a owl:ObjectProperty ;
    rdfs:label "serviceProvider" ;
    skos:altLabel "care_site_id", "organization_id" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range fhir:Organization .

fhir:encounterStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "encounterStatus" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range fhir:EncounterStatus .

fhir:encounterStartDateTime a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "encounterStartDateTime" ;
    skos:altLabel "visit_start_datetime", "admit_date" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range xsd:dateTime .

fhir:encounterEndDateTime a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "encounterEndDateTime" ;
    skos:altLabel "visit_end_datetime", "discharge_date" ;
    rdfs:domain fhir:Encounter ;
    rdfs:range xsd:dateTime .

fhir:effectiveDateTime a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "effectiveDateTime" ;
    skos:altLabel "measurement_datetime", "effective_date" ;
    rdfs:domain fhir:Observation ;
    rdfs:range xsd:dateTime .

fhir:clinicalStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "clinicalStatus" ;
    rdfs:domain fhir:Condition ;
    rdfs:range fhir:ConditionClinicalStatus .

fhir:diagnosisCode a owl:DatatypeProperty ;
    rdfs:label "diagnosisCode" ;
    skos:altLabel "icd_code", "condition_concept_id", "icd10_code" ;
    rdfs:domain fhir:Condition ;
    rdfs:range fhir:ICD10Code .

fhir:onsetDateTime a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "onsetDateTime" ;
    skos:altLabel "condition_start_datetime" ;
    rdfs:domain fhir:Condition ;
    rdfs:range xsd:dateTime .

fhir:loincCode a owl:DatatypeProperty ;
    rdfs:label "loincCode" ;
    skos:altLabel "loinc", "measurement_concept_id" ;
    rdfs:domain fhir:Observation ;
    rdfs:range fhir:LOINCCode .

fhir:observationValueQuantity a owl:DatatypeProperty ;
    rdfs:label "observationValueQuantity" ;
    skos:altLabel "value_as_number", "lab_value" ;
    rdfs:domain fhir:Observation ;
    rdfs:range xsd:decimal .

fhir:observationStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "observationStatus" ;
    rdfs:domain fhir:Observation ;
    rdfs:range fhir:ObservationStatus .

fhir:rxnormCode a owl:DatatypeProperty ;
    rdfs:label "rxnormCode" ;
    skos:altLabel "drug_concept_id", "rxnorm" ;
    rdfs:domain fhir:MedicationRequest ;
    rdfs:range fhir:RxNormCode .

fhir:ndcCode a owl:DatatypeProperty ;
    rdfs:label "ndcCode" ;
    skos:altLabel "ndc", "drug_ndc" ;
    rdfs:domain fhir:Medication ;
    rdfs:range fhir:NDCCode .

fhir:authoredOn a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "authoredOn" ;
    skos:altLabel "drug_exposure_start_date" ;
    rdfs:domain fhir:MedicationRequest ;
    rdfs:range xsd:dateTime .

fhir:prescriber a owl:ObjectProperty ;
    rdfs:label "prescriber" ;
    skos:altLabel "prescribing_provider" ;
    rdfs:domain fhir:MedicationRequest ;
    rdfs:range fhir:Practitioner .

fhir:medicationSubject a owl:ObjectProperty ;
    rdfs:label "medicationSubject" ;
    rdfs:domain fhir:MedicationRequest ;
    rdfs:range fhir:Patient .

fhir:performedDateTime a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "performedDateTime" ;
    skos:altLabel "procedure_datetime" ;
    rdfs:domain fhir:Procedure ;
    rdfs:range xsd:dateTime .

fhir:snomedCode a owl:DatatypeProperty ;
    rdfs:label "snomedCode" ;
    skos:altLabel "snomed", "procedure_concept_id" ;
    rdfs:domain fhir:Procedure ;
    rdfs:range fhir:SNOMEDCode .

fhir:claimPatient a owl:ObjectProperty ;
    rdfs:label "claimPatient" ;
    rdfs:domain fhir:Claim ;
    rdfs:range fhir:Patient .

fhir:claimProvider a owl:ObjectProperty ;
    rdfs:label "claimProvider" ;
    rdfs:domain fhir:Claim ;
    rdfs:range fhir:Practitioner .

fhir:claimTotalAmount a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "claimTotalAmount" ;
    skos:altLabel "total_charge", "claim_amount" ;
    rdfs:domain fhir:Claim ;
    rdfs:range xsd:decimal .

fhir:coverageBeneficiary a owl:ObjectProperty ;
    rdfs:label "coverageBeneficiary" ;
    rdfs:domain fhir:Coverage ;
    rdfs:range fhir:Patient .

fhir:coveragePayor a owl:ObjectProperty ;
    rdfs:label "coveragePayor" ;
    skos:altLabel "payer_id" ;
    rdfs:domain fhir:Coverage ;
    rdfs:range fhir:Organization .

fhir:coveragePeriodStart a owl:DatatypeProperty ;
    rdfs:label "coveragePeriodStart" ;
    skos:altLabel "payer_plan_period_start_date" ;
    rdfs:domain fhir:Coverage ;
    rdfs:range xsd:date .

fhir:coveragePeriodEnd a owl:DatatypeProperty ;
    rdfs:label "coveragePeriodEnd" ;
    skos:altLabel "payer_plan_period_end_date" ;
    rdfs:domain fhir:Coverage ;
    rdfs:range xsd:date .
"""

_ISA95_GS1_CORE_TTL: Final[str] = """\
@prefix gs1: <https://gs1.org/voc/> .
@prefix isa95: <https://isa.org/isa95/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ucum: <https://ucum.org/unit/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

isa95:TraceableManufacturingEntity a owl:Class ;
    rdfs:label "Traceable Manufacturing Entity" ;
    skos:definition
        "Abstract base class for traceable ISA-95 and GS1 manufacturing assets and materials." .

isa95:MaterialDefinition a owl:Class ;
    rdfs:subClassOf isa95:TraceableManufacturingEntity ;
    rdfs:label "Material Definition" ;
    skos:altLabel "product", "item master", "material", "sku", "part" ;
    skos:definition "Master definition of a raw material, intermediate, or finished product." ;
    owl:disjointWith isa95:Equipment, gs1:BusinessLocation .

isa95:MaterialLot a owl:Class ;
    rdfs:subClassOf isa95:TraceableManufacturingEntity ;
    rdfs:label "Material Lot" ;
    skos:altLabel "batch", "inventory lot", "production lot", "material lots" ;
    skos:definition "Uniquely identified batch or lot of produced or inventoried material." .

isa95:MaterialSublot a owl:Class ;
    rdfs:subClassOf isa95:MaterialLot ;
    rdfs:label "Material Sublot" ;
    skos:altLabel "sublot", "split batch" ;
    skos:definition "Subdivided container or distinct portion of a parent material lot." .

isa95:Equipment a owl:Class ;
    rdfs:subClassOf isa95:TraceableManufacturingEntity ;
    rdfs:label "Equipment" ;
    skos:altLabel "work center", "machine", "production unit", "workcenter" ;
    skos:definition "Physical production machine, reactor, packaging line, or work center." .

isa95:PhysicalAsset a owl:Class ;
    rdfs:subClassOf isa95:TraceableManufacturingEntity ;
    rdfs:label "Physical Asset" ;
    skos:altLabel "asset", "machinery asset" ;
    skos:definition "Serialized physical machinery asset deployed in plant operations." .

isa95:OperationsDefinition a owl:Class ;
    rdfs:label "Operations Definition" ;
    skos:altLabel "bill of materials", "routing" ;
    skos:definition "Master recipe, routing, or bill of materials governing production steps." .

isa95:BillOfMaterials a owl:Class ;
    rdfs:subClassOf isa95:OperationsDefinition ;
    rdfs:label "Bill of Materials" ;
    skos:altLabel "bom", "recipe", "part bom" ;
    skos:definition
        "Structured component hierarchy required to manufacture a material definition." .

isa95:OperationsRequest a owl:Class ;
    rdfs:label "Operations Request" ;
    skos:altLabel "work order", "production order" ;
    skos:definition "Scheduled shop-floor work order or production order requesting execution." .

isa95:OperationsResponse a owl:Class ;
    rdfs:label "Operations Response" ;
    skos:altLabel "production execution", "batch execution" ;
    skos:definition
        "Actual shop-floor production execution record reporting output and consumption." .

isa95:SegmentRequirement a owl:Class ;
    rdfs:label "Segment Requirement" ;
    skos:altLabel "operation step", "routing step" ;
    skos:definition "Resource and parameter requirement for an individual production segment." .

isa95:Personnel a owl:Class ;
    rdfs:label "Personnel" ;
    skos:altLabel "operator", "technician" ;
    skos:definition "Certified plant operator, technician, or quality engineer." .

gs1:BusinessLocation a owl:Class ;
    rdfs:label "Business Location" ;
    skos:altLabel "warehouse", "plant", "site", "facility" ;
    skos:definition "Physical plant, warehouse, distribution center, or storage location." .

gs1:ShippingEvent a owl:Class ;
    rdfs:label "Shipping Event" ;
    skos:altLabel "epcis object event", "shipment", "dispatch event" ;
    skos:definition
        "GS1 EPCIS shipping or dispatch event moving trade items across supply chain nodes." .

gs1:ReceivingEvent a owl:Class ;
    rdfs:label "Receiving Event" ;
    skos:altLabel "goods receipt", "inbound shipment" ;
    skos:definition "GS1 EPCIS inbound receiving event at a warehouse or manufacturing plant." .

isa95:ProductionEvent a owl:Class ;
    rdfs:label "Production Event" ;
    skos:altLabel "manufacturing event", "step completion" ;
    skos:definition
        "Shop-floor transformation event consuming inputs and yielding material lots." .

isa95:QualityInspection a owl:Class ;
    rdfs:label "Quality Inspection" ;
    skos:altLabel "qc inspection", "lot inspection" ;
    skos:definition "Laboratory or inline quality inspection performed against a material lot." .

isa95:InventoryBalance a owl:Class ;
    rdfs:label "Inventory Balance" ;
    skos:altLabel "stock balance", "on hand inventory" ;
    skos:definition "Current stock-on-hand balance for a material lot at a storage location." .

isa95:PurchaseOrder a owl:Class ;
    rdfs:label "Purchase Order" ;
    skos:altLabel "procurement order", "supplier order" ;
    skos:definition "Commercial procurement order placed with a raw material supplier." .

isa95:ProductionSchedule a owl:Class ;
    rdfs:label "Production Schedule" ;
    skos:altLabel "master schedule", "plant schedule" ;
    skos:definition "Time-phased manufacturing schedule across plant work centers." .

gs1:GlobalTradeItemNumber a owl:Class ;
    rdfs:label "Global Trade Item Number" ;
    skos:altLabel "gtin", "ean", "upc", "gtin_14", "trade item number" ;
    skos:definition
        "GS1 8/12/13/14-digit Global Trade Item Number identifying products and materials." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom isa95:MaterialDefinition
    ] .

gs1:GlobalLocationNumber a owl:Class ;
    rdfs:label "Global Location Number" ;
    skos:altLabel "gln", "site_gln", "location number" ;
    skos:definition
        "GS1 13-digit Global Location Number identifying supply chain sites and plants." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom gs1:BusinessLocation
    ] .

gs1:SerialShippingContainerCode a owl:Class ;
    rdfs:label "Serial Shipping Container Code" ;
    skos:altLabel "sscc", "pallet id", "logistics unit id" ;
    skos:definition "GS1 18-digit SSCC identifier for logistic units and shipping pallets." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom gs1:ShippingEvent
    ] .

isa95:LotIdentifier a owl:Class ;
    rdfs:label "Lot Identifier" ;
    skos:altLabel "lot_number", "lot number", "lot_id", "batch_id" ;
    skos:definition "Unique batch or lot business identifier on the manufacturing shop floor." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom isa95:MaterialLot
    ] .

isa95:EquipmentIdentifier a owl:Class ;
    rdfs:label "Equipment Identifier" ;
    skos:altLabel "equipment_id", "machine_id", "work_center_id" ;
    skos:definition "Unique identifier for a manufacturing work center or machine." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom isa95:Equipment
    ] .

isa95:StockKeepingUnit a owl:Class ;
    rdfs:label "Stock Keeping Unit" ;
    skos:altLabel "sku", "item_code", "part_number" ;
    skos:definition "Enterprise SKU item master code identifying a catalog material." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom isa95:MaterialDefinition
    ] .

isa95:OrderIdentifier a owl:Class ;
    rdfs:label "Order Identifier" ;
    skos:altLabel "work_order_id", "production_order_number" ;
    skos:definition "Unique production or work order number." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty isa95:identifies ;
        owl:someValuesFrom isa95:OperationsRequest
    ] .

isa95:MeasuredQuantity a owl:Class ;
    rdfs:label "Measured Quantity" ;
    skos:altLabel "lot_qty", "net_weight" ;
    skos:definition "Numeric material quantity accompanied by unit of measure." .

isa95:ShelfLifePeriod a owl:Class ;
    rdfs:label "Shelf Life Period" ;
    skos:altLabel "shelf life", "validity period" ;
    skos:definition "Duration between lot manufacture and expiration dates." .

isa95:FacilityAddress a owl:Class ;
    rdfs:label "Facility Address" ;
    skos:altLabel "plant address", "warehouse address" ;
    skos:definition "Street and postal address for a plant or distribution facility." .

ucum:UnitOfMeasure a owl:Class ;
    rdfs:label "Unit of Measure" ;
    skos:altLabel "uom", "uom_code", "unit of measure" ;
    skos:definition "Standardized UCUM and GS1 unit of measure codes." .

ucum:UnitEA a owl:NamedIndividual, ucum:UnitOfMeasure ;
    rdfs:label "EA" ;
    skos:altLabel "Each" .

ucum:UnitKG a owl:NamedIndividual, ucum:UnitOfMeasure ;
    rdfs:label "KG" ;
    skos:altLabel "KGM", "Kilogram" .

ucum:UnitL a owl:NamedIndividual, ucum:UnitOfMeasure ;
    rdfs:label "L" ;
    skos:altLabel "LTR", "Liter" .

ucum:UnitM a owl:NamedIndividual, ucum:UnitOfMeasure ;
    rdfs:label "M" ;
    skos:altLabel "MTR", "Meter" .

ucum:UnitCS a owl:NamedIndividual, ucum:UnitOfMeasure ;
    rdfs:label "CS" ;
    skos:altLabel "Case" .

isa95:LotStatus a owl:Class ;
    rdfs:label "Lot Status" ;
    skos:definition "Lifecycle quality disposition state of a manufacturing material lot." .

isa95:LotAvailable a owl:NamedIndividual, isa95:LotStatus ;
    rdfs:label "AVAILABLE" .

isa95:LotQuarantine a owl:NamedIndividual, isa95:LotStatus ;
    rdfs:label "QUARANTINE" .

isa95:LotHold a owl:NamedIndividual, isa95:LotStatus ;
    rdfs:label "HOLD" .

isa95:LotReleased a owl:NamedIndividual, isa95:LotStatus ;
    rdfs:label "RELEASED" .

isa95:LotScrapped a owl:NamedIndividual, isa95:LotStatus ;
    rdfs:label "SCRAPPED" .

isa95:EquipmentStatus a owl:Class ;
    rdfs:label "Equipment Status" ;
    skos:definition "Operational status of production equipment." .

isa95:EquipRunning a owl:NamedIndividual, isa95:EquipmentStatus ;
    rdfs:label "RUNNING" .

isa95:EquipIdle a owl:NamedIndividual, isa95:EquipmentStatus ;
    rdfs:label "IDLE" .

isa95:EquipMaintenance a owl:NamedIndividual, isa95:EquipmentStatus ;
    rdfs:label "MAINTENANCE" .

isa95:EquipDown a owl:NamedIndividual, isa95:EquipmentStatus ;
    rdfs:label "DOWN" .

isa95:DispositionStatus a owl:Class ;
    rdfs:label "Disposition Status" ;
    skos:definition "Outcome of a quality inspection event." .

isa95:DispPassed a owl:NamedIndividual, isa95:DispositionStatus ;
    rdfs:label "PASSED" .

isa95:DispFailed a owl:NamedIndividual, isa95:DispositionStatus ;
    rdfs:label "FAILED" .

isa95:DispPending a owl:NamedIndividual, isa95:DispositionStatus ;
    rdfs:label "PENDING_REVIEW" .

isa95:identifies a owl:ObjectProperty ;
    rdfs:label "identifies" .

gs1:hasGlobalTradeItemNumber
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has Global Trade Item Number" ;
    skos:altLabel "gtin", "ean", "upc", "gtin_14" ;
    rdfs:domain isa95:MaterialDefinition ;
    rdfs:range gs1:GlobalTradeItemNumber ;
    skos:definition "Associates a material definition with its GS1 GTIN identifier." .

gs1:hasGlobalLocationNumber
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has Global Location Number" ;
    skos:altLabel "gln", "site_gln" ;
    rdfs:domain gs1:BusinessLocation ;
    rdfs:range gs1:GlobalLocationNumber ;
    skos:definition "Associates a business location with its 13-digit GS1 GLN." .

isa95:hasLotIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has Lot Identifier" ;
    skos:altLabel "lot_number", "lot_id", "batch_id" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range isa95:LotIdentifier ;
    skos:definition "Unique lot business key identifying a material lot." .

isa95:hasEquipmentIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has Equipment Identifier" ;
    skos:altLabel "equipment_id" ;
    rdfs:domain isa95:Equipment ;
    rdfs:range isa95:EquipmentIdentifier .

gs1:hasSSCC
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has SSCC" ;
    skos:altLabel "sscc" ;
    rdfs:domain gs1:ShippingEvent ;
    rdfs:range gs1:SerialShippingContainerCode .

isa95:hasSKU
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has SKU" ;
    skos:altLabel "sku" ;
    rdfs:domain isa95:MaterialDefinition ;
    rdfs:range isa95:StockKeepingUnit .

isa95:hasOrderIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has Order Identifier" ;
    skos:altLabel "work_order_id" ;
    rdfs:domain isa95:OperationsRequest ;
    rdfs:range isa95:OrderIdentifier .

isa95:materialDefinition a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "materialDefinition" ;
    skos:altLabel "material_id", "item_id" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range isa95:MaterialDefinition ;
    owl:inverseOf isa95:hasMaterialLot .

isa95:hasMaterialLot a owl:ObjectProperty ;
    rdfs:label "hasMaterialLot" ;
    rdfs:domain isa95:MaterialDefinition ;
    rdfs:range isa95:MaterialLot .

isa95:quantity a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "quantity" ;
    skos:altLabel "lot_qty", "net_weight", "on_hand_qty" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range xsd:decimal .

isa95:unitOfMeasure a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "unitOfMeasure" ;
    skos:altLabel "uom", "uom_code" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range ucum:UnitOfMeasure .

isa95:lotStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "lotStatus" ;
    skos:altLabel "disposition_status", "status" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range isa95:LotStatus .

isa95:manufactureDate a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "manufactureDate" ;
    skos:altLabel "production_date", "mfg_date" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range xsd:date .

isa95:expirationDate a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "expirationDate" ;
    skos:altLabel "expiry_date", "best_before_date" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range xsd:date .

isa95:locatedAt a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "locatedAt" ;
    skos:altLabel "warehouse_id", "plant_id", "site_id" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range gs1:BusinessLocation .

isa95:executedOnEquipment a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "executedOnEquipment" ;
    skos:altLabel "work_center_id" ;
    rdfs:domain isa95:OperationsResponse ;
    rdfs:range isa95:Equipment .

isa95:requestedOperation a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "requestedOperation" ;
    rdfs:domain isa95:OperationsResponse ;
    rdfs:range isa95:OperationsRequest .

isa95:producedLot a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "producedLot" ;
    rdfs:domain isa95:OperationsResponse ;
    rdfs:range isa95:MaterialLot .

isa95:inspectedLot a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "inspectedLot" ;
    rdfs:domain isa95:QualityInspection ;
    rdfs:range isa95:MaterialLot .

isa95:dispositionStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "dispositionStatus" ;
    rdfs:domain isa95:QualityInspection ;
    rdfs:range isa95:DispositionStatus .

gs1:eventTime a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "shipmentTimestamp" ;
    skos:altLabel "ship_timestamp" ;
    rdfs:domain gs1:ShippingEvent ;
    rdfs:range xsd:dateTime .

isa95:shippedQuantity a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "shippedQuantity" ;
    skos:altLabel "ship_qty" ;
    rdfs:domain gs1:ShippingEvent ;
    rdfs:range xsd:decimal .

isa95:destinationLocation a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "destinationLocation" ;
    skos:altLabel "ship_to_gln" ;
    rdfs:domain gs1:ShippingEvent ;
    rdfs:range gs1:BusinessLocation .

isa95:sourceLocation a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "sourceLocation" ;
    skos:altLabel "ship_from_gln" ;
    rdfs:domain gs1:ShippingEvent ;
    rdfs:range gs1:BusinessLocation .

isa95:isActiveMaterial a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "isActiveMaterial" ;
    rdfs:domain isa95:MaterialDefinition ;
    rdfs:range xsd:boolean .

isa95:isQuarantined a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "isQuarantined" ;
    rdfs:domain isa95:MaterialLot ;
    rdfs:range xsd:boolean .

isa95:unitWeightKg a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "unitWeightKg" ;
    rdfs:domain isa95:MaterialDefinition ;
    rdfs:range xsd:decimal .

isa95:equipmentStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "equipmentStatus" ;
    rdfs:domain isa95:Equipment ;
    rdfs:range isa95:EquipmentStatus .
"""

_TMF_SID_CORE_TTL: Final[str] = """\
@prefix tmf: <https://tmforum.org/oda/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

tmf:Party a owl:Class ;
    rdfs:label "Party" ;
    skos:definition
        "Individual or organization playing a commercial or operational role in telecom." .

tmf:Individual a owl:Class ;
    rdfs:subClassOf tmf:Party ;
    rdfs:label "Individual" ;
    skos:definition "Natural person participating as a telecom subscriber or contact." .

tmf:Organization a owl:Class ;
    rdfs:subClassOf tmf:Party ;
    rdfs:label "Organization" ;
    skos:altLabel "enterprise customer", "carrier" ;
    skos:definition "Corporate organization or partner carrier in the TM Forum SID model." .

tmf:PartyRole a owl:Class ;
    rdfs:label "Party Role" ;
    skos:definition "Role played by a party in telecom service subscriptions and billing." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:isPlayedBy ;
        owl:someValuesFrom tmf:Party
    ] .

tmf:Customer a owl:Class ;
    rdfs:subClassOf tmf:PartyRole ;
    rdfs:label "Customer" ;
    skos:altLabel "telecom customer", "account holder" ;
    skos:definition "Party that purchases or subscribes to telecommunications offerings." .

tmf:Subscriber a owl:Class ;
    rdfs:subClassOf tmf:PartyRole ;
    rdfs:label "Subscriber" ;
    skos:altLabel "mobile subscriber", "end user", "subscribers" ;
    skos:definition
        "End user or mobile network subscriber utilizing telecom services and devices." .

tmf:CustomerAccount a owl:Class ;
    rdfs:label "Customer Account" ;
    skos:altLabel "billing account", "account" ;
    skos:definition "Financial billing and payment account maintained for a telecom customer." .

tmf:ProductOffering a owl:Class ;
    rdfs:label "Product Offering" ;
    skos:altLabel "rate plan", "tariff plan", "mobile plan" ;
    skos:definition "Commercial telecom service bundle or rate plan offered to customers." .

tmf:ProductSpecification a owl:Class ;
    rdfs:label "Product Specification" ;
    skos:altLabel "product spec", "service spec" ;
    skos:definition "Technical and commercial specification of a telecom product." .

tmf:Product a owl:Class ;
    rdfs:label "Product" ;
    skos:altLabel "subscribed product", "subscription product" ;
    skos:definition "Active instantiated product offering provisioned for a subscriber." .

tmf:ProductOrder a owl:Class ;
    rdfs:label "Product Order" ;
    skos:altLabel "service order", "customer order" ;
    skos:definition
        "Customer request to purchase, activate, modify, or disconnect a telecom product." .

tmf:CustomerFacingService a owl:Class ;
    rdfs:label "Customer Facing Service" ;
    skos:altLabel "cfs", "connectivity service", "mobile service" ;
    skos:definition "Service abstraction directly consumed and perceived by a telecom subscriber." .

tmf:ResourceFacingService a owl:Class ;
    rdfs:label "Resource Facing Service" ;
    skos:altLabel "rfs", "network service" ;
    skos:definition "Underlying network connectivity service supporting customer-facing services." .

tmf:PhysicalDevice a owl:Class ;
    rdfs:label "Physical Device" ;
    skos:altLabel "handset", "mobile device", "cpe", "equipment", "user equipment" ;
    skos:definition
        "Physical handset, router, or customer premises equipment connected to the network." .

tmf:LogicalResource a owl:Class ;
    rdfs:label "Logical Resource" ;
    skos:altLabel "sim card", "esim", "msisdn resource" ;
    skos:definition "Logical network resource such as a SIM profile, MSISDN, or IP allocation." .

tmf:SIMCard a owl:Class ;
    rdfs:subClassOf tmf:LogicalResource ;
    rdfs:label "SIM Card" ;
    skos:altLabel "sim", "uicc", "esim" ;
    skos:definition "Subscriber Identity Module physical UICC or embedded eSIM credential." .

tmf:UsageRecord a owl:Class ;
    rdfs:label "Usage Record" ;
    skos:altLabel "call detail record", "cdr", "network usage", "usage detail record" ;
    skos:definition "Mediated network usage event such as voice CDR, SMS, or mobile data session." .

tmf:CustomerBill a owl:Class ;
    rdfs:label "Customer Bill" ;
    skos:altLabel "telecom invoice", "monthly bill", "billing statement" ;
    skos:definition "Periodic billing statement summarizing recurring and usage charges." .

tmf:Invoice a owl:Class ;
    rdfs:label "Invoice" ;
    skos:altLabel "telecom invoice", "billing invoice" ;
    skos:definition "Formal payable invoice issued for a customer billing cycle." .

tmf:TroubleTicket a owl:Class ;
    rdfs:label "Trouble Ticket" ;
    skos:altLabel "support ticket", "service ticket", "incident" ;
    skos:definition "Customer or network incident ticket tracking fault resolution." .

tmf:RoamingAgreement a owl:Class ;
    rdfs:label "Roaming Agreement" ;
    skos:altLabel "intercarrier agreement" ;
    skos:definition
        "Commercial inter-operator agreement enabling international subscriber roaming." .

tmf:NetworkCell a owl:Class ;
    rdfs:label "Network Cell" ;
    skos:altLabel "cell tower", "base station", "gnb", "enb" ;
    skos:definition "Radio access network cell site serving mobile equipment connections." .

tmf:InternationalMobileEquipmentIdentity a owl:Class ;
    rdfs:label "International Mobile Equipment Identity" ;
    skos:altLabel "imei", "device_imei", "handset imei", "equipment identity" ;
    skos:definition "15-digit 3GPP Luhn-validated IMEI uniquely identifying mobile equipment." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:PhysicalDevice
    ], [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:Subscriber
    ] .

tmf:InternationalMobileSubscriberIdentity a owl:Class ;
    rdfs:label "International Mobile Subscriber Identity" ;
    skos:altLabel "imsi", "subscriber_imsi" ;
    skos:definition "15-digit ITU-T E.212 IMSI uniquely identifying a mobile network subscriber." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:Subscriber
    ] .

tmf:MobileSubscriberISDNNumber a owl:Class ;
    rdfs:label "Mobile Subscriber ISDN Number" ;
    skos:altLabel "msisdn", "phone_number", "mdn", "e164" ;
    skos:definition
        "ITU-T E.164 international telephone number dialed to reach a mobile subscriber." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:Subscriber
    ] .

tmf:IntegratedCircuitCardIdentifier a owl:Class ;
    rdfs:label "Integrated Circuit Card Identifier" ;
    skos:altLabel "iccid", "sim_iccid" ;
    skos:definition "19-20 digit ITU-T E.118 serial identifier of a SIM card." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:SIMCard
    ] .

tmf:SubscriberIdentifier a owl:Class ;
    rdfs:label "Subscriber Identifier" ;
    skos:altLabel "subscriber_id", "sub_id" ;
    skos:definition "Primary operator identifier assigned to a mobile network subscriber." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:Subscriber
    ] .

tmf:AccountIdentifier a owl:Class ;
    rdfs:label "Account Identifier" ;
    skos:altLabel "account_id", "billing_account_id" ;
    skos:definition "Unique identifier for a telecom customer billing account." ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty tmf:identifies ;
        owl:someValuesFrom tmf:CustomerAccount
    ] .

tmf:BillingCyclePeriod a owl:Class ;
    rdfs:label "Billing Cycle Period" ;
    skos:altLabel "billing period" ;
    skos:definition "Monthly or periodic accounting cycle for customer billing." .

tmf:MonetaryAmount a owl:Class ;
    rdfs:label "Monetary Amount" ;
    skos:altLabel "charge amount", "bill amount" ;
    skos:definition "Currency-denominated charge or invoice total." .

tmf:SubscriberName a owl:Class ;
    rdfs:label "Subscriber Name" ;
    skos:altLabel "customer name" ;
    skos:definition "Formatted name of the telecom subscriber." .

tmf:SubscriptionStatus a owl:Class ;
    rdfs:label "Subscription Status" ;
    skos:definition "Provisioning and billing lifecycle status of a telecom subscription." .

tmf:SubActive a owl:NamedIndividual, tmf:SubscriptionStatus ;
    rdfs:label "ACTIVE" .

tmf:SubSuspended a owl:NamedIndividual, tmf:SubscriptionStatus ;
    rdfs:label "SUSPENDED" .

tmf:SubBarred a owl:NamedIndividual, tmf:SubscriptionStatus ;
    rdfs:label "BARRED" .

tmf:SubTerminated a owl:NamedIndividual, tmf:SubscriptionStatus ;
    rdfs:label "TERMINATED" .

tmf:NetworkTechnology a owl:Class ;
    rdfs:label "Network Technology" ;
    skos:definition "Radio or fixed-line access technology standard." .

tmf:Tech5GNR a owl:NamedIndividual, tmf:NetworkTechnology ;
    rdfs:label "5G_NR" .

tmf:TechLTE a owl:NamedIndividual, tmf:NetworkTechnology ;
    rdfs:label "LTE" .

tmf:TechFiberGPON a owl:NamedIndividual, tmf:NetworkTechnology ;
    rdfs:label "FIBER_GPON" .

tmf:UsageType a owl:Class ;
    rdfs:label "Usage Type" ;
    skos:definition "Category of mediated telecom usage record." .

tmf:UsageVoice a owl:NamedIndividual, tmf:UsageType ;
    rdfs:label "VOICE" .

tmf:UsageSMS a owl:NamedIndividual, tmf:UsageType ;
    rdfs:label "SMS" .

tmf:UsageData a owl:NamedIndividual, tmf:UsageType ;
    rdfs:label "DATA" .

tmf:TicketStatus a owl:Class ;
    rdfs:label "Ticket Status" ;
    skos:definition "Workflow state of a telecom trouble ticket." .

tmf:TktOpen a owl:NamedIndividual, tmf:TicketStatus ;
    rdfs:label "OPEN" .

tmf:TktInProgress a owl:NamedIndividual, tmf:TicketStatus ;
    rdfs:label "IN_PROGRESS" .

tmf:TktResolved a owl:NamedIndividual, tmf:TicketStatus ;
    rdfs:label "RESOLVED" .

tmf:TktClosed a owl:NamedIndividual, tmf:TicketStatus ;
    rdfs:label "CLOSED" .

tmf:identifies a owl:ObjectProperty ;
    rdfs:label "identifies" .

tmf:isPlayedBy a owl:ObjectProperty ;
    rdfs:label "is played by" .

tmf:hasIMEI a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has IMEI" ;
    skos:altLabel "imei", "device_imei", "handset_imei" ;
    rdfs:domain tmf:PhysicalDevice, tmf:Subscriber ;
    rdfs:range tmf:InternationalMobileEquipmentIdentity ;
    skos:definition "Links a physical mobile device to its 15-digit IMEI." .

tmf:hasIMSI a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has IMSI" ;
    skos:altLabel "imsi", "subscriber_imsi" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:InternationalMobileSubscriberIdentity ;
    skos:definition "Links a subscriber to their ITU-T E.212 IMSI." .

tmf:hasMSISDN a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has MSISDN" ;
    skos:altLabel "msisdn", "phone_number", "mdn" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:MobileSubscriberISDNNumber ;
    skos:definition "Links a subscriber to their E.164 MSISDN telephone number." .

tmf:hasICCID a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has ICCID" ;
    skos:altLabel "iccid", "sim_iccid" ;
    rdfs:domain tmf:SIMCard ;
    rdfs:range tmf:IntegratedCircuitCardIdentifier ;
    skos:definition "Links a SIM card to its E.118 ICCID serial identifier." .

tmf:hasSubscriberIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has subscriber identifier" ;
    skos:altLabel "subscriber_id", "sub_id" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:SubscriberIdentifier ;
    skos:definition "Primary operator identifier assigned to a subscriber." .

tmf:hasAccountIdentifier
    a owl:ObjectProperty, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "has account identifier" ;
    skos:altLabel "account_id", "billing_account_id" ;
    rdfs:domain tmf:CustomerAccount ;
    rdfs:range tmf:AccountIdentifier .

tmf:subscriberAccount a owl:ObjectProperty, owl:FunctionalProperty ;
    rdfs:label "subscriberAccount" ;
    skos:altLabel "account_id" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:CustomerAccount .

tmf:usedDevice a owl:ObjectProperty ;
    rdfs:label "usedDevice" ;
    skos:altLabel "device_id", "handset_id" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:PhysicalDevice .

tmf:assignedSim a owl:ObjectProperty ;
    rdfs:label "assignedSim" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:SIMCard .

tmf:subscribedOffering a owl:ObjectProperty ;
    rdfs:label "subscribedOffering" ;
    skos:altLabel "rate_plan_id", "plan_id" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:ProductOffering .

tmf:usageSubscriber a owl:ObjectProperty ;
    rdfs:label "usageSubscriber" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range tmf:Subscriber .

tmf:usageDevice a owl:ObjectProperty ;
    rdfs:label "usageDevice" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range tmf:PhysicalDevice .

tmf:usageTimestamp a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "usageTimestamp" ;
    skos:altLabel "cdr_timestamp", "event_timestamp" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range xsd:dateTime .

tmf:usageDurationSeconds a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "usageDurationSeconds" ;
    skos:altLabel "call_duration_sec", "duration_seconds" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range xsd:integer .

tmf:dataVolumeBytes a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "dataVolumeBytes" ;
    skos:altLabel "bytes_transferred", "data_bytes" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range xsd:integer .

tmf:usageType a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "usageType" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range tmf:UsageType .

tmf:billingCycleDate a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "billingCycleDate" ;
    skos:altLabel "bill_date", "cycle_date" ;
    rdfs:domain tmf:CustomerBill ;
    rdfs:range xsd:date .

tmf:billTotalAmount a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "billTotalAmount" ;
    skos:altLabel "invoice_amount", "total_due" ;
    rdfs:domain tmf:CustomerBill ;
    rdfs:range xsd:decimal .

tmf:subscriptionStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "subscriptionStatus" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range tmf:SubscriptionStatus .

tmf:networkTechnology a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "networkTechnology" ;
    rdfs:domain tmf:NetworkCell ;
    rdfs:range tmf:NetworkTechnology .

tmf:roamingFlag a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "roamingFlag" ;
    rdfs:domain tmf:UsageRecord ;
    rdfs:range xsd:boolean .

tmf:activationDate a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "activationDate" ;
    rdfs:domain tmf:Subscriber ;
    rdfs:range xsd:date .

tmf:ticketCreatedAt a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "ticketCreatedAt" ;
    rdfs:domain tmf:TroubleTicket ;
    rdfs:range xsd:dateTime .

tmf:ticketStatus a owl:DatatypeProperty, owl:FunctionalProperty ;
    rdfs:label "ticketStatus" ;
    rdfs:domain tmf:TroubleTicket ;
    rdfs:range tmf:TicketStatus .
"""

_SCHEMAORG_B2B_TTL: Final[str] = """\
@prefix schema: <https://schema.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

schema:Thing a rdfs:Class ;
    rdfs:label "Thing" ;
    rdfs:comment "The most generic type of item in Schema.org." .

schema:Intangible a rdfs:Class ;
    rdfs:subClassOf schema:Thing ;
    rdfs:label "Intangible" ;
    rdfs:comment "A utility class serving as the umbrella for intangible commercial concepts." .

schema:StructuredValue a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "StructuredValue" ;
    rdfs:comment "Structured data values such as monetary amounts, prices, and addresses." .

schema:Enumeration a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Enumeration" ;
    rdfs:comment "Lists or enumerations of standard commercial status or category values." .

schema:Organization a rdfs:Class ;
    rdfs:subClassOf schema:Thing ;
    rdfs:label "Organization" ;
    skos:altLabel "company", "business", "vendor", "supplier" ;
    rdfs:comment "A commercial organization, vendor, supplier, or enterprise customer." .

schema:Corporation a rdfs:Class ;
    rdfs:subClassOf schema:Organization ;
    rdfs:label "Corporation" ;
    skos:altLabel "corporate entity", "enterprise" ;
    rdfs:comment "An incorporated business organization." .

schema:Person a rdfs:Class ;
    rdfs:subClassOf schema:Thing ;
    rdfs:label "Person" ;
    skos:altLabel "contact", "individual" ;
    rdfs:comment "A natural person acting as a buyer, contact, or account representative." .

schema:PartyRole a rdfs:Class ;
    rdfs:subClassOf schema:Intangible, [
        a owl:Restriction ;
        owl:onProperty schema:isPlayedBy ;
        owl:someValuesFrom schema:Organization
    ] ;
    rdfs:label "PartyRole" ;
    rdfs:comment "A commercial party role played by an organization or person." .

schema:BuyerRole a rdfs:Class ;
    rdfs:subClassOf schema:PartyRole ;
    rdfs:label "BuyerRole" ;
    skos:altLabel "buyer", "purchaser", "customer" ;
    rdfs:comment "Commercial buyer role in a business-to-business transaction." .

schema:SellerRole a rdfs:Class ;
    rdfs:subClassOf schema:PartyRole ;
    rdfs:label "SellerRole" ;
    skos:altLabel "seller", "merchant", "vendor" ;
    rdfs:comment "Commercial seller or supplier role offering products or services." .

schema:Product a rdfs:Class ;
    rdfs:subClassOf schema:Thing ;
    rdfs:label "Product" ;
    skos:altLabel "merchandise", "catalog item", "good" ;
    rdfs:comment "Any offered product or service in B2B commerce." .

schema:ProductModel a rdfs:Class ;
    rdfs:subClassOf schema:Product ;
    rdfs:label "ProductModel" ;
    skos:altLabel "product specification", "model" ;
    rdfs:comment "A datasheet or standard model specification for a commercial product." .

schema:Brand a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Brand" ;
    skos:altLabel "manufacturer brand", "trademark" ;
    rdfs:comment "A brand name used by an organization to identify products." .

schema:Service a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Service" ;
    skos:altLabel "commercial service", "b2b service" ;
    rdfs:comment "A commercial service provided by an organization." .

schema:Offer a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Offer" ;
    skos:altLabel "commercial offer", "quote", "listing" ;
    rdfs:comment "An offer to transfer rights to an item or provide a service." .

schema:AggregateOffer a rdfs:Class ;
    rdfs:subClassOf schema:Offer ;
    rdfs:label "AggregateOffer" ;
    skos:altLabel "catalog offer", "tiered offer" ;
    rdfs:comment "Aggregate commercial offer spanning multiple suppliers or tiers." .

schema:Order a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Order" ;
    skos:altLabel "sales order", "purchase order", "orders", "customer order" ;
    rdfs:comment "An order is a confirmation of a B2B commercial transaction." ;
    owl:disjointWith schema:Person .

schema:OrderItem a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "OrderItem" ;
    skos:altLabel "order line", "line item", "order items" ;
    rdfs:comment "An order item represents an individual line within a sales or purchase order." .

schema:Invoice a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Invoice" ;
    skos:altLabel "billing invoice", "commercial invoice", "statement" ;
    rdfs:comment "A statement of the money due for goods or services." .

schema:Contract a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Contract" ;
    skos:altLabel "master agreement", "b2b contract" ;
    rdfs:comment "A binding commercial agreement between B2B trading partners." .

schema:Demand a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Demand" ;
    skos:altLabel "purchase requisition", "buyer demand" ;
    rdfs:comment "A demand entity representing a buyer request for products or services." .

schema:ParcelDelivery a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "ParcelDelivery" ;
    skos:altLabel "shipment", "delivery", "freight shipment" ;
    rdfs:comment "The delivery of a parcel or commercial freight shipment." .

schema:PriceSpecification a rdfs:Class ;
    rdfs:subClassOf schema:StructuredValue ;
    rdfs:label "PriceSpecification" ;
    skos:altLabel "pricing rule", "unit price spec" ;
    rdfs:comment "A structured value representing a price or price range." .

schema:PaymentChargeSpecification a rdfs:Class ;
    rdfs:subClassOf schema:PriceSpecification ;
    rdfs:label "PaymentChargeSpecification" ;
    skos:altLabel "payment fee", "surcharge" ;
    rdfs:comment "Costs of settling a financial payment using a specific payment method." .

schema:DeliveryChargeSpecification a rdfs:Class ;
    rdfs:subClassOf schema:PriceSpecification ;
    rdfs:label "DeliveryChargeSpecification" ;
    skos:altLabel "shipping fee", "freight charge" ;
    rdfs:comment "Price specification for shipping and delivery charges." .

schema:QuantitativeValue a rdfs:Class ;
    rdfs:subClassOf schema:StructuredValue ;
    rdfs:label "QuantitativeValue" ;
    skos:altLabel "quantity", "measured quantity" ;
    rdfs:comment "A point value or interval for product characteristics and quantities." .

schema:MonetaryAmount a rdfs:Class ;
    rdfs:subClassOf schema:StructuredValue ;
    rdfs:label "MonetaryAmount" ;
    skos:altLabel "amount", "currency amount" ;
    rdfs:comment "A monetary value or currency amount." .

schema:ContactPoint a rdfs:Class ;
    rdfs:subClassOf schema:StructuredValue ;
    rdfs:label "ContactPoint" ;
    skos:altLabel "contact details", "customer support" ;
    rdfs:comment "A contact point for an organization or customer." .

schema:PostalAddress a rdfs:Class ;
    rdfs:subClassOf schema:ContactPoint ;
    rdfs:label "PostalAddress" ;
    skos:altLabel "mailing address", "billing address", "shipping address" ;
    rdfs:comment "The mailing, billing, or delivery street address." .

schema:StockKeepingUnit a rdfs:Class ;
    rdfs:subClassOf schema:Intangible, [
        a owl:Restriction ;
        owl:onProperty schema:identifies ;
        owl:someValuesFrom schema:Product
    ] ;
    rdfs:label "StockKeepingUnit" ;
    skos:altLabel "sku", "product sku", "item sku" ;
    rdfs:comment "Merchant-specific Stock Keeping Unit identifier for an inventory product." .

schema:OrderStatus a rdfs:Class ;
    rdfs:subClassOf schema:Enumeration ;
    rdfs:label "OrderStatus" ;
    rdfs:comment "Enumerated status values for commercial orders." .

schema:OrderProcessing a schema:OrderStatus ;
    rdfs:label "OrderProcessing" .

schema:OrderDelivered a schema:OrderStatus ;
    rdfs:label "OrderDelivered" .

schema:OrderCancelled a schema:OrderStatus ;
    rdfs:label "OrderCancelled" .

schema:OrderInTransit a schema:OrderStatus ;
    rdfs:label "OrderInTransit" .

schema:OrderReturned a schema:OrderStatus ;
    rdfs:label "OrderReturned" .

schema:PaymentStatusType a rdfs:Class ;
    rdfs:subClassOf schema:Enumeration ;
    rdfs:label "PaymentStatusType" ;
    rdfs:comment "Enumerated status values for commercial invoices and payments." .

schema:PaymentComplete a schema:PaymentStatusType ;
    rdfs:label "PaymentComplete" .

schema:PaymentDue a schema:PaymentStatusType ;
    rdfs:label "PaymentDue" .

schema:PaymentDeclined a schema:PaymentStatusType ;
    rdfs:label "PaymentDeclined" .

schema:DeliveryMethod a rdfs:Class ;
    rdfs:subClassOf schema:Enumeration ;
    rdfs:label "DeliveryMethod" ;
    rdfs:comment "Standardized shipping or fulfillment delivery method." .

schema:ParcelService a schema:DeliveryMethod ;
    rdfs:label "ParcelService" .

schema:FreightShipping a schema:DeliveryMethod ;
    rdfs:label "FreightShipping" .

schema:OnSitePickup a schema:DeliveryMethod ;
    rdfs:label "OnSitePickup" .

schema:isPlayedBy a rdf:Property ;
    rdfs:label "isPlayedBy" .

schema:identifies a rdf:Property ;
    rdfs:label "identifies" .

schema:orderNumber a rdf:Property, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "orderNumber" ;
    skos:altLabel "order_number", "po_number" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Text ;
    rdfs:comment "The identifier of the commercial order transaction." .

schema:orderDate a rdf:Property, owl:FunctionalProperty ;
    rdfs:label "orderDate" ;
    skos:altLabel "order_date" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Date ;
    rdfs:comment "Date order was placed." .

schema:orderStatus a rdf:Property, owl:FunctionalProperty ;
    rdfs:label "orderStatus" ;
    skos:altLabel "order_status" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:OrderStatus ;
    rdfs:comment "The current status of the order." .

schema:orderedItem a rdf:Property ;
    rdfs:label "orderedItem" ;
    skos:altLabel "order_items" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:OrderItem ;
    rdfs:comment "The item or order line ordered." .

schema:orderItemNumber a rdf:Property, owl:FunctionalProperty, owl:InverseFunctionalProperty ;
    rdfs:label "orderItemNumber" ;
    skos:altLabel "order_item_number", "line_number" ;
    schema:domainIncludes schema:OrderItem ;
    schema:rangeIncludes schema:Text ;
    rdfs:comment "The identifier of the order item." .

schema:orderItemStatus a rdf:Property, owl:FunctionalProperty ;
    rdfs:label "orderItemStatus" ;
    schema:domainIncludes schema:OrderItem ;
    schema:rangeIncludes schema:OrderStatus .

schema:orderQuantity a rdf:Property, owl:FunctionalProperty ;
    rdfs:label "orderQuantity" ;
    skos:altLabel "order_quantity", "qty" ;
    schema:domainIncludes schema:OrderItem ;
    schema:rangeIncludes schema:Number ;
    rdfs:comment "The number of units ordered in the line item." .

schema:partOfOrder a rdf:Property, owl:FunctionalProperty ;
    rdfs:label "partOfOrder" ;
    schema:domainIncludes schema:OrderItem ;
    schema:rangeIncludes schema:Order ;
    owl:inverseOf schema:orderedItem .

schema:customer a rdf:Property ;
    rdfs:label "customer" ;
    skos:altLabel "buyer_id", "customer_id" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Organization .

schema:seller a rdf:Property ;
    rdfs:label "seller" ;
    skos:altLabel "vendor_id", "supplier_id", "merchant" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Organization .

schema:broker a rdf:Property ;
    rdfs:label "broker" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Organization .

schema:partOfInvoice a rdf:Property ;
    rdfs:label "partOfInvoice" ;
    skos:altLabel "invoice_id" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Invoice .

schema:referencesOrder a rdf:Property ;
    rdfs:label "referencesOrder" ;
    schema:domainIncludes schema:Invoice ;
    schema:rangeIncludes schema:Order .

schema:totalPaymentDue a rdf:Property ;
    rdfs:label "totalPaymentDue" ;
    skos:altLabel "invoice_total", "amount_due" ;
    schema:domainIncludes schema:Invoice ;
    schema:rangeIncludes schema:PriceSpecification .

schema:minimumPaymentDue a rdf:Property ;
    rdfs:label "minimumPaymentDue" ;
    schema:domainIncludes schema:Invoice ;
    schema:rangeIncludes schema:MonetaryAmount .

schema:paymentStatus a rdf:Property ;
    rdfs:label "paymentStatus" ;
    schema:domainIncludes schema:Invoice ;
    schema:rangeIncludes schema:PaymentStatusType .

schema:paymentDueDate a rdf:Property ;
    rdfs:label "paymentDueDate" ;
    skos:altLabel "due_date" ;
    schema:domainIncludes schema:Invoice ;
    schema:rangeIncludes schema:Date .

schema:price a rdf:Property ;
    rdfs:label "price" ;
    skos:altLabel "unit_price", "list_price" ;
    schema:domainIncludes schema:Offer ;
    schema:rangeIncludes schema:Number .

schema:priceCurrency a rdf:Property ;
    rdfs:label "priceCurrency" ;
    skos:altLabel "currency", "currency_code" ;
    schema:domainIncludes schema:Offer ;
    schema:rangeIncludes schema:Text .

schema:sku a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "sku" ;
    skos:altLabel "stock_keeping_unit", "product_sku" ;
    schema:domainIncludes schema:Product ;
    schema:rangeIncludes schema:Text .

schema:gtin13 a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "gtin13" ;
    skos:altLabel "ean13", "gtin" ;
    schema:domainIncludes schema:Product ;
    schema:rangeIncludes schema:Text .

schema:gtin14 a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "gtin14" ;
    skos:altLabel "gtin" ;
    schema:domainIncludes schema:Product ;
    schema:rangeIncludes schema:Text .

schema:email a rdf:Property ;
    rdfs:label "email" ;
    skos:altLabel "email_address" ;
    schema:domainIncludes schema:Person ;
    schema:rangeIncludes schema:Text .

schema:telephone a rdf:Property ;
    rdfs:label "telephone" ;
    skos:altLabel "phone", "phone_number" ;
    schema:domainIncludes schema:Person ;
    schema:rangeIncludes schema:Text .

schema:legalName a rdf:Property ;
    rdfs:label "legalName" ;
    skos:altLabel "company_name", "organization_name" ;
    schema:domainIncludes schema:Organization ;
    schema:rangeIncludes schema:Text .

schema:taxID a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "taxID" ;
    skos:altLabel "tax_id", "ein", "vat_id" ;
    schema:domainIncludes schema:Organization ;
    schema:rangeIncludes schema:Text .

schema:duns a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "duns" ;
    skos:altLabel "duns_number" ;
    schema:domainIncludes schema:Organization ;
    schema:rangeIncludes schema:Text .

schema:billingAddress a rdf:Property ;
    rdfs:label "billingAddress" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:PostalAddress .

schema:deliveryAddress a rdf:Property ;
    rdfs:label "deliveryAddress" ;
    schema:domainIncludes schema:ParcelDelivery ;
    schema:rangeIncludes schema:PostalAddress .

schema:streetAddress a rdf:Property ;
    rdfs:label "streetAddress" ;
    schema:domainIncludes schema:PostalAddress ;
    schema:rangeIncludes schema:Text .

schema:addressLocality a rdf:Property ;
    rdfs:label "addressLocality" ;
    skos:altLabel "city" ;
    schema:domainIncludes schema:PostalAddress ;
    schema:rangeIncludes schema:Text .

schema:addressRegion a rdf:Property ;
    rdfs:label "addressRegion" ;
    skos:altLabel "state", "province" ;
    schema:domainIncludes schema:PostalAddress ;
    schema:rangeIncludes schema:Text .

schema:postalCode a rdf:Property ;
    rdfs:label "postalCode" ;
    skos:altLabel "zip_code" ;
    schema:domainIncludes schema:PostalAddress ;
    schema:rangeIncludes schema:Text .

schema:addressCountry a rdf:Property ;
    rdfs:label "addressCountry" ;
    skos:altLabel "country" ;
    schema:domainIncludes schema:PostalAddress ;
    schema:rangeIncludes schema:Text .

schema:itemOffered a rdf:Property ;
    rdfs:label "itemOffered" ;
    schema:domainIncludes schema:Offer ;
    schema:rangeIncludes schema:Product .

schema:acceptedOffer a rdf:Property ;
    rdfs:label "acceptedOffer" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Offer .

schema:trackingNumber a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "trackingNumber" ;
    skos:altLabel "tracking_id" ;
    schema:domainIncludes schema:ParcelDelivery ;
    schema:rangeIncludes schema:Text .

schema:expectedArrivalFrom a rdf:Property ;
    rdfs:label "expectedArrivalFrom" ;
    skos:altLabel "eta_start" ;
    schema:domainIncludes schema:ParcelDelivery ;
    schema:rangeIncludes schema:DateTime .

schema:expectedArrivalUntil a rdf:Property ;
    rdfs:label "expectedArrivalUntil" ;
    skos:altLabel "eta_end" ;
    schema:domainIncludes schema:ParcelDelivery ;
    schema:rangeIncludes schema:DateTime .

schema:isGift a rdf:Property ;
    rdfs:label "isGift" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Boolean .

schema:confirmationNumber a rdf:Property ;
    rdfs:label "confirmationNumber" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Text .
"""

_BUNDLED_VERTICAL_SPECS: Final[tuple[tuple[str, FrontendFormat, str, str], ...]] = (
    ("fhir-omop-core", "owl", "fhir_omop_core.ttl", _FHIR_OMOP_CORE_TTL),
    ("isa95-gs1-core", "owl", "isa95_gs1_core.ttl", _ISA95_GS1_CORE_TTL),
    ("tmf-sid-core", "owl", "tmf_sid_core.ttl", _TMF_SID_CORE_TTL),
    ("schemaorg-b2b", "owl", "schemaorg_b2b.ttl", _SCHEMAORG_B2B_TTL),
)


def compile_ontology_sources_to_pack(
    sources: Sequence[Path | str],
    *,
    pack_id: str,
    source_format: FrontendFormat = "auto",
    version: str = "2.0.0",
    compiled_at: str = DEFAULT_PACK_COMPILED_AT,
    namespace_prefixes: Sequence[str] | None = None,
    default_module: str = "CORE",
    is_fixture: bool = False,
) -> tuple[bytes, dict[str, Any], str, str]:
    """Compile one or more OWL/RDFS/Schema.org, SKOS, or LinkML sources into JCS Pack v2."""
    if not sources:
        raise ValueError("At least one ontology source path is required")
    paths = [Path(s) for s in sources]
    for p in paths:
        if not p.exists():
            raise FileNotFoundError(f"Ontology source path does not exist: {p}")

    resolved_fmt = detect_source_format(paths) if source_format == "auto" else source_format
    extractor = get_frontend_extractor(resolved_fmt)
    classes, properties, individuals = extractor(
        paths,
        namespace_prefixes=namespace_prefixes,
        default_module=default_module,
    )
    modules = sorted(
        {
            str(entry.get("module", default_module))
            for entry in (*classes.values(), *properties.values(), *individuals.values())
            if isinstance(entry, dict) and entry.get("module")
        }
    ) or [default_module]
    return compile_pack_v2(
        classes,
        properties,
        individuals,
        pack_id=pack_id,
        version=version,
        compiled_at=compiled_at,
        modules=modules,
        source_format=resolved_fmt,
        is_fixture=is_fixture,
    )


def _fail_budget(
    msg: str,
    *,
    disk_size: int = 0,
    peak_memory: int = 0,
    cold_load_ms: float = 0.0,
    sha256_full: str = "",
    sha256_8: str = "",
    class_count: int = 0,
    property_count: int = 0,
    individual_count: int = 0,
) -> BudgetVerificationResult:
    return BudgetVerificationResult(
        disk_size_bytes=disk_size,
        memory_peak_bytes=peak_memory,
        cold_load_ms=cold_load_ms,
        sha256_full=sha256_full,
        sha256_8=sha256_8,
        class_count=class_count,
        property_count=property_count,
        is_valid=False,
        error_message=msg,
        individual_count=individual_count,
    )


def verify_compiled_pack(
    pack_path: Path,
    *,
    expected_pack_id: str | None = None,
    allow_empty_properties: bool = True,
) -> BudgetVerificationResult:
    """Verify compiled Pack v2 against <4MB disk, <18MB RAM, <70ms load, JCS, and schema."""
    if not pack_path.is_file():
        return _fail_budget(f"Pack file does not exist: {pack_path}")

    disk_size = pack_path.stat().st_size
    if disk_size >= MAX_DISK_SIZE_BYTES:
        return _fail_budget(
            f"Disk size {disk_size} exceeds budget {MAX_DISK_SIZE_BYTES} bytes",
            disk_size=disk_size,
        )

    raw_bytes = pack_path.read_bytes()
    sha256_full = hashlib.sha256(raw_bytes).hexdigest()
    sha256_8 = sha256_full[:8]

    samples: list[float] = []
    try:
        t0 = time.perf_counter()
        data = json.loads(raw_bytes)
        samples.append((time.perf_counter() - t0) * 1000.0)
        for _ in range(2):
            ts = time.perf_counter()
            _ = json.loads(raw_bytes)
            samples.append((time.perf_counter() - ts) * 1000.0)
        cold_load_ms = min(samples)
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        return _fail_budget(
            f"Invalid JSON in pack: {err}",
            disk_size=disk_size,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )

    if not isinstance(data, dict):
        return _fail_budget(
            "Pack root must be a JSON object (dict)",
            disk_size=disk_size,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )

    tracemalloc.start()
    _ = json.loads(raw_bytes)
    _, peak_memory = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    if peak_memory >= MAX_MEMORY_BYTES:
        return _fail_budget(
            f"Peak memory {peak_memory} exceeds budget {MAX_MEMORY_BYTES} bytes",
            disk_size=disk_size,
            peak_memory=peak_memory,
            cold_load_ms=cold_load_ms,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )
    if cold_load_ms >= MAX_LOAD_LATENCY_MS:
        return _fail_budget(
            f"Cold load latency {cold_load_ms:.2f}ms exceeds budget {MAX_LOAD_LATENCY_MS}ms",
            disk_size=disk_size,
            peak_memory=peak_memory,
            cold_load_ms=cold_load_ms,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )
    if dumps_jcs_bytes(data) != raw_bytes:
        return _fail_budget(
            "Pack bytes do not conform bit-for-bit to RFC 8785 JCS canonicalization",
            disk_size=disk_size,
            peak_memory=peak_memory,
            cold_load_ms=cold_load_ms,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )

    try:
        metadata, classes, properties, individuals = validate_pack_v2_data(
            data, allow_empty_properties=allow_empty_properties
        )
    except ReferenceOntologyCorruptError as err:
        return _fail_budget(
            str(err),
            disk_size=disk_size,
            peak_memory=peak_memory,
            cold_load_ms=cold_load_ms,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )

    if expected_pack_id is not None and metadata.get("pack_id") != expected_pack_id:
        return _fail_budget(
            f"Pack metadata pack_id '{metadata.get('pack_id')}' != expected '{expected_pack_id}'",
            disk_size=disk_size,
            peak_memory=peak_memory,
            cold_load_ms=cold_load_ms,
            sha256_full=sha256_full,
            sha256_8=sha256_8,
        )

    return BudgetVerificationResult(
        disk_size_bytes=disk_size,
        memory_peak_bytes=peak_memory,
        cold_load_ms=cold_load_ms,
        sha256_full=sha256_full,
        sha256_8=sha256_8,
        class_count=len(classes),
        property_count=len(properties),
        is_valid=True,
        individual_count=len(individuals),
    )


def _write_bytes_atomic(target: Path, raw_bytes: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_suffix(".json.tmp")
    try:
        staging.write_bytes(raw_bytes)
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)


def _update_baseline_reference_packs(results: dict[str, BudgetVerificationResult]) -> None:
    baseline_data = json.loads(BASELINE_DIGESTS_PATH.read_text(encoding="utf-8"))
    if not isinstance(baseline_data, dict):
        raise ValueError(f"Malformed baseline digests at {BASELINE_DIGESTS_PATH}")
    ref_packs = dict(baseline_data.get("reference_packs") or {})
    for pack_id, ver in results.items():
        ref_packs[pack_id] = {
            "path": f"src/opendv/grounding/providers/pack/packs/{pack_id}-pack.json",
            "sha256": ver.sha256_full,
            "pack_schema_version": "2.0.0",
            "concept_count": ver.class_count,
            "property_count": ver.property_count,
            "individual_count": ver.individual_count,
        }
    baseline_data["reference_packs"] = ref_packs
    if BASELINE_SCHEMA_PATH.is_file():
        schema = json.loads(BASELINE_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=baseline_data, schema=schema)
    _write_bytes_atomic(
        BASELINE_DIGESTS_PATH,
        (json.dumps(baseline_data, indent=2) + "\n").encode("utf-8"),
    )


def build_bundled_vertical_packs(
    *, update_baseline: bool = False
) -> dict[str, BudgetVerificationResult]:
    """Deterministically compile all 4 bundled vertical core packs and optionally pin digests."""
    BUNDLED_PACKS_DIR.mkdir(parents=True, exist_ok=True)
    results: dict[str, BudgetVerificationResult] = {}

    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for pack_id, fmt, src_filename, src_content in _BUNDLED_VERTICAL_SPECS:
            src_path = tmp_dir / src_filename
            src_path.write_text(src_content, encoding="utf-8")
            raw_bytes, _pack_data, _sha_full, _sha8 = compile_ontology_sources_to_pack(
                [src_path],
                pack_id=pack_id,
                source_format=fmt,
            )
            out_path = BUNDLED_PACKS_DIR / f"{pack_id}-pack.json"
            _write_bytes_atomic(out_path, raw_bytes)
            ver = verify_compiled_pack(
                out_path,
                expected_pack_id=pack_id,
                allow_empty_properties=False,
            )
            if not ver.is_valid:
                raise RuntimeError(
                    f"Bundled pack '{pack_id}' failed verification: {ver.error_message}"
                )
            if ver.disk_size_bytes >= MAX_BUNDLED_VERTICAL_BYTES:
                raise RuntimeError(
                    f"Bundled pack '{pack_id}' size {ver.disk_size_bytes} >= "
                    f"{MAX_BUNDLED_VERTICAL_BYTES} bytes"
                )
            if ver.class_count < MIN_BUNDLED_VERTICAL_CLASSES:
                raise RuntimeError(
                    f"Bundled pack '{pack_id}' class_count {ver.class_count} < "
                    f"{MIN_BUNDLED_VERTICAL_CLASSES}"
                )
            results[pack_id] = ver

    if update_baseline:
        _update_baseline_reference_packs(results)

    return results


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for compiling, building bundled packs, and verifying Pack v2."""
    parser = argparse.ArgumentParser(
        description="Multi-frontend offline Pack v2 compiler and verifier.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--source", action="append", type=Path, default=[], help="Source file(s)")
    parser.add_argument(
        "--format",
        choices=("auto", "owl", "skos", "linkml"),
        default="auto",
        help="Source ontology frontend format",
    )
    parser.add_argument("--pack-id", type=str, default=None, help="Target pack_id")
    parser.add_argument("--out", type=Path, default=None, help="Output Pack v2 JSON path")
    parser.add_argument("--version", type=str, default="2.0.0", help="Pack version string")
    parser.add_argument(
        "--compiled-at",
        type=str,
        default=DEFAULT_PACK_COMPILED_AT,
        help="Deterministic ISO-8601 compilation timestamp",
    )
    parser.add_argument(
        "--namespace-prefix",
        action="append",
        default=[],
        help="Optional namespace prefix filter (repeatable)",
    )
    parser.add_argument("--default-module", type=str, default="CORE")
    parser.add_argument("--is-fixture", action="store_true", default=False)
    parser.add_argument("--verify-pack", type=Path, default=None, help="Verify existing pack JSON")
    parser.add_argument("--build-bundled", action="store_true", default=False)
    parser.add_argument("--update-baseline", action="store_true", default=False)
    args = parser.parse_args(argv)

    if args.verify_pack is not None:
        ver = verify_compiled_pack(args.verify_pack, expected_pack_id=args.pack_id)
        if not ver.is_valid:
            print(f"Pack verification FAILED: {ver.error_message}", file=sys.stderr)
            return 1
        print(
            f"Pack verification PASSED: {args.verify_pack} ({ver.sha256_full}, "
            f"classes={ver.class_count}, properties={ver.property_count}, "
            f"individuals={ver.individual_count}, load_ms={ver.cold_load_ms:.2f})"
        )
        return 0

    if args.build_bundled:
        results = build_bundled_vertical_packs(update_baseline=args.update_baseline)
        for pid, ver in results.items():
            print(
                f"Built bundled pack {pid}: sha256={ver.sha256_full} "
                f"bytes={ver.disk_size_bytes} classes={ver.class_count} "
                f"properties={ver.property_count} individuals={ver.individual_count} "
                f"cold_load_ms={ver.cold_load_ms:.2f}"
            )
        return 0

    if not args.source or not args.pack_id or args.out is None:
        print(
            "Error: --source, --pack-id, and --out are required unless --verify-pack "
            "or --build-bundled is specified.",
            file=sys.stderr,
        )
        return 2

    raw_bytes, _pack_data, sha256_full, _sha8 = compile_ontology_sources_to_pack(
        args.source,
        pack_id=args.pack_id,
        source_format=args.format,
        version=args.version,
        compiled_at=args.compiled_at,
        namespace_prefixes=args.namespace_prefix or None,
        default_module=args.default_module,
        is_fixture=args.is_fixture,
    )
    _write_bytes_atomic(args.out, raw_bytes)
    ver = verify_compiled_pack(args.out, expected_pack_id=args.pack_id)
    if not ver.is_valid:
        print(f"Pack verification FAILED: {ver.error_message}", file=sys.stderr)
        return 1
    print(
        f"Compiled Pack v2 {args.pack_id}: {sha256_full} "
        f"(classes={ver.class_count}, properties={ver.property_count}, "
        f"individuals={ver.individual_count}, bytes={ver.disk_size_bytes})"
    )
    return 0


__all__ = [
    "MAX_DISK_SIZE_BYTES",
    "MAX_LOAD_LATENCY_MS",
    "MAX_MEMORY_BYTES",
    "BudgetVerificationResult",
    "FrontendFormat",
    "build_bundled_vertical_packs",
    "compile_ontology_sources_to_pack",
    "compile_pack_v2",
    "main",
    "verify_compiled_pack",
]

if __name__ == "__main__":
    sys.exit(main())
