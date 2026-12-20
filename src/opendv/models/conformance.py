"""Layer-1 Enterprise Conformance Pack, Logical Port, and Mounted Contract DTOs.

Intentionally excluded from `opendv.models.__init__` to respect the D16 token budget.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from opendv.models._vault_ir_z1_z3 import HashRecipeSpec, IRField
from opendv.models.diagnostics import StrictModel
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.pii_tokenizer import PII_TOKEN_RE, REDACTED_LEAK_RE, detect_pii_in_value

MountEmissionMode = Literal["EXTERNAL_READ_ONLY", "HUB_FEEDER"]
ConformanceViolationReason = Literal[
    "conformance_contract_violation",
    "mounted_epoch_superseded",
]
ProofScopeEnum = Literal[
    "FULL_LOCAL",
    "DELTA_SUBGRAPH",
    "ESTATE_WAREHOUSE_PUSHDOWN",
]


def _fail_witness_violation(detail: str) -> None:
    raise OpenDVError(
        detail,
        error_code=ErrorCode.VERIFICATION_GATE_FAILED,
        context={
            "reason": CONFORMANCE_CONTRACT_VIOLATION,
            "field": "witness_vectors",
        },
    )


class WitnessVectorSpec(StrictModel):
    """Synthetic, PII-free Algorithm A.5 test vector attached to an Enterprise Hub contract."""

    inputs: dict[str, str]
    bkcc_literal: str | None = None
    expected_hk_hex: str

    @model_validator(mode="after")
    def _validate_pii_and_placeholders(self) -> WitnessVectorSpec:
        """Fail closed if any witness vector field contains PII, tokens, or placeholders."""
        for col_name, value in self.inputs.items():
            if REDACTED_LEAK_RE.search(col_name) or REDACTED_LEAK_RE.search(value):
                _fail_witness_violation(
                    f"WitnessVectorSpec input '{col_name}' contains a redaction placeholder."
                )
            if PII_TOKEN_RE.search(value):
                _fail_witness_violation(
                    f"WitnessVectorSpec input '{col_name}' contains a PII token placeholder."
                )
            # Omit col_name so digest-named keys (hk_*, *_sha256, *_digest) cannot bypass
            # RE_HEX_64 / HIGH_ENTROPY_SECRET checks in Git-versioned witness vectors.
            if detect_pii_in_value(value):
                _fail_witness_violation(
                    f"WitnessVectorSpec input '{col_name}' triggered PII/secret detection."
                )
        if self.bkcc_literal is not None and (
            REDACTED_LEAK_RE.search(self.bkcc_literal)
            or PII_TOKEN_RE.search(self.bkcc_literal)
            or detect_pii_in_value(self.bkcc_literal)
        ):
            _fail_witness_violation(
                "WitnessVectorSpec bkcc_literal contains PII or a redaction placeholder."
            )
        if (
            REDACTED_LEAK_RE.search(self.expected_hk_hex)
            or PII_TOKEN_RE.search(self.expected_hk_hex)
            or detect_pii_in_value(self.expected_hk_hex, col_name="hk_expected")
        ):
            _fail_witness_violation(
                "WitnessVectorSpec expected_hk_hex contains PII or a redaction placeholder."
            )
        return self


class LogicalPortContractSpec(StrictModel):
    """Backward-compatible Zone-2/3 Logical Port view contract exported by a domain."""

    port_view_name: str
    upstream_project_id: str
    upstream_wave_number: int = Field(ge=1)
    entity_name: str
    parent_hk_col: str
    exposed_fields: list[IRField] = Field(default_factory=list)
    contract_sha256: str


class EnterpriseHubContractSpec(StrictModel):
    """Git-versioned Enterprise Hub contract pairing glossary, grain lock, and witness vectors."""

    hub_name: str
    concept_uri: str
    glossary_term: GlossaryTermSpec
    contract_epoch: int = Field(ge=0)
    grain_lock: LockedHubGrainSpec
    hash_recipe: HashRecipeSpec
    witness_vectors: list[WitnessVectorSpec] = Field(default_factory=list)
    exported_ports: list[LogicalPortContractSpec] = Field(default_factory=list)
    owner_project_id: str
    target_schema_hint: str
    status: Literal["ACTIVE", "DEPRECATED", "SUPERSEDED"] = "ACTIVE"


class CrosswalkBindingSpec(StrictModel):
    """Explicit key-mapping binding for deterministic sal_* crosswalk compilation."""

    source_entity: str
    left_key_cols: list[str]
    right_key_cols: list[str]
    lookup_ref_table: str | None = None


class EnterpriseCrosswalkContractSpec(StrictModel):
    """Git-versioned Same-As Link (sal_*) crosswalk contract across Enterprise Hubs."""

    sal_name: str
    left_hub: str
    right_hub: str
    contract_epoch: int = Field(ge=0)
    crosswalk_bindings: list[CrosswalkBindingSpec] = Field(default_factory=list)
    status: Literal["ACTIVE", "DEPRECATED", "SUPERSEDED"] = "ACTIVE"


class DomainOwnershipContractSpec(StrictModel):
    """Declared Zone-2 table and Hub ownership boundary for a domain project."""

    project_id: str
    owned_tables: list[str] = Field(default_factory=list)
    owned_hubs: list[str] = Field(default_factory=list)
    contract_epoch: int = Field(ge=0)


class PublishedDomainContract(StrictModel):
    """Sealed upstream domain contract snapshot mounted by downstream consumer projects."""

    project_id: str
    wave_number: int = Field(ge=1)
    contract_epoch: int = Field(ge=0)
    hub_contracts: list[EnterpriseHubContractSpec] = Field(default_factory=list)
    logical_ports: list[LogicalPortContractSpec] = Field(default_factory=list)
    contract_sha256: str


class EnterpriseConformancePack(StrictModel):
    """Resolved Git Enterprise Conformance Pack assembled dynamically from per-contract files."""

    git_commit_sha: str | None = None
    hubs: list[EnterpriseHubContractSpec] = Field(default_factory=list)
    crosswalks: list[EnterpriseCrosswalkContractSpec] = Field(default_factory=list)
    domains: list[DomainOwnershipContractSpec] = Field(default_factory=list)


class MountedEntityContractSpec(StrictModel):
    """Copy-on-pin upstream entity mount embedded inside consumer Vault IR."""

    upstream_project_id: str
    upstream_wave_number: int = Field(ge=1)
    entity_name: str
    mount_role: MountEmissionMode
    contract_epoch: int = Field(ge=0)
    contract_sha256: str
    hub_contract: EnterpriseHubContractSpec | None = None
    logical_ports: list[LogicalPortContractSpec] = Field(default_factory=list)


__all__ = [
    "ConformanceViolationReason",
    "CrosswalkBindingSpec",
    "DomainOwnershipContractSpec",
    "EnterpriseConformancePack",
    "EnterpriseCrosswalkContractSpec",
    "EnterpriseHubContractSpec",
    "LogicalPortContractSpec",
    "MountEmissionMode",
    "MountedEntityContractSpec",
    "ProofScopeEnum",
    "PublishedDomainContract",
    "WitnessVectorSpec",
]
