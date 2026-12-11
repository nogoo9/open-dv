"""Live-provider Mode-1 & Mode-2 E2E tests for structured-anchored unstructured enrichment."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from opendv.modeling._prompt_helpers import _compact_ont
from opendv.modeling.token_utils import compact_json_dumps
from opendv.models import HoldAnswersReq, WorkspaceSettings
from opendv.models.enrichment import EnrichmentDeltaBatch, EnrichmentProjectionResult
from opendv.models.grounding import GroundingResponse
from opendv.models.ontology import GraphAOntology
from opendv.models.project import ProjectSettingsPatchReq
from opendv.models.wire_dtos_discovery import (
    OntologyCommitReq,
    OntologyConstructReq,
    OntologyValidateReq,
    ProjectInitReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import HorizonActionReq, StorageCompileReq, VaultBuildReq
from opendv.service.workflows._vault_revisions import load_cegar_result
from tests.live._harnesses import (
    external_mode1_argv,
    live_provider,
    pinned_models,
    require_verified_provider,
)
from tests.live._helpers import REPO_ROOT, assert_no_leaks, build_accountability_exclusions
from tests.parity._v2_parity_helpers import setup_isolated_env, snapshot_dir_mtimes

_BENCHMARK_SQLITE = (
    REPO_ROOT / "tests" / "fixtures" / "am_enrichment_benchmark" / "am_cryptic.sqlite"
)
_BENCHMARK_PDF = REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"
_BENCHMARK_NOTES = REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"

_CANARY = "CANARY-ENRICHMENT-LIVE-E2E-7C3A"
_NO_PROXY_VALUE = "127.0.0.1,localhost,::1"
_RAW_PII_SENTINELS = (
    "elena.vance@example.com",
    "212-555-0101",
    "marcus.chen@example.org",
    "(415) 555-0102",
    "415-555-0102",
    "priya.nair@example.net",
    "646-555-0103",
    "david.miller@example.com",
    "312-555-0104",
)
_UNAPPROVED_SCAN_SENTINELS = ("Scan p4", "[figure:p4_1]")

_AM_PREAPPROVED_GLOSSARY = """\
version: 1
terms:
  security:
    label: Security
    definition: Listed financial instrument traded on an exchange or OTC market.
    aliases: ["sec_master", "sec_uid", "sec_isin", "sec_typ_cd", "exch_mic", "ccy_cd"]
    kind: entity
  isin_code:
    label: ISIN
    definition: ISO 6166 primary global security identifier.
    aliases: ["isin_cd", "sec_isin"]
    kind: identifier
    domain_entity: security
    identifies: security
    identifier_scope: global_standard
    expected_type: string
  issuer:
    label: Issuer
    definition: Legal entity issuing financial securities or subject to stewardship review.
    aliases: ["iss_nm", "iss_cik", "ctry_inc"]
    kind: entity
  issuer_lei:
    label: Legal Entity Identifier
    definition: ISO 17442 global Legal Entity Identifier for an issuer or counterparty.
    aliases: ["iss_lei", "cp_lei", "lei"]
    kind: identifier
    domain_entity: issuer
    identifies: issuer
    identifier_scope: global_standard
    expected_type: string
  issued_by:
    label: issued_by
    definition: Relationship linking a Security to its issuing Issuer legal entity.
    aliases: ["issuer_security_link"]
    kind: relationship
    domain_entity: security
  position_holding:
    label: Position Holding
    definition: Fund custody holding position valued at period end.
    aliases: ["pos_holdings", "pos_id", "f_cik", "pb_id", "pos_dt"]
    kind: entity
  nav_usd:
    label: Net Asset Value USD
    definition: Position market value denominated in US dollars.
    aliases: ["nav_usd"]
    kind: quantity_measure
    domain_entity: position_holding
    expected_type: decimal
  proxy_ballot:
    label: Proxy Ballot
    definition: Stewardship proxy vote and issuer escalation case record.
    aliases: ["proxy_votes", "vote_id"]
    kind: entity
  intraday_margin_haircut_schedule:
    label: Intraday Margin Haircut Schedule
    definition: OTC collateral valuation and haircut schedule in basis points.
    aliases: ["otc_coll_sched", "coll_id", "val_dt"]
    kind: entity
  breach_severity:
    label: Breach Severity
    definition: Stewardship policy breach severity classification code.
    aliases: ["bch_sev"]
    kind: code
    domain_entity: security
    allowed_values: ["COMPLIANT", "SOFT_WARN", "HARD_BREACH"]
  proposal_category:
    label: Proposal Category
    definition: Proxy ballot proposal topic category.
    aliases: ["prop_cat"]
    kind: code
    domain_entity: proxy_ballot
    allowed_values: ["CLIMATE_TRANSITION", "AI_GOVERNANCE"]
  vote_cast:
    label: Vote Cast
    definition: Fiduciary proxy vote cast direction.
    aliases: ["v_cast"]
    kind: code
    domain_entity: proxy_ballot
    allowed_values: ["FOR", "AGAINST", "ABSTAIN"]
  escalation_tier:
    label: Escalation Tier
    definition: Stewardship engagement escalation tier.
    aliases: ["esc_t"]
    kind: code
    domain_entity: proxy_ballot
    allowed_values: ["DIALOGUE", "BOARD_LETTER", "CO_FILING", "DIVESTMENT_REVIEW"]
"""


def _assert_no_leaks(*texts: str, allow_masked_placeholder: bool = False) -> None:
    if not allow_masked_placeholder:
        assert_no_leaks(*texts, canary=_CANARY)
    for txt in texts:
        assert _CANARY not in txt, "OPENDV_TEST_CANARY leaked"
        assert "[REDACTED_" not in txt, "[REDACTED_*] placeholder leaked"
        for pii in _RAW_PII_SENTINELS:
            assert pii not in txt, f"Raw PII sentinel leaked: {pii}"


def _with_live_proxy_env(base_env: dict[str, str], *, strip_api_keys: bool = False) -> dict[str, str]:
    child = {
        **base_env,
        "OPENDV_TEST_CANARY": _CANARY,
        "NO_PROXY": _NO_PROXY_VALUE,
        "no_proxy": _NO_PROXY_VALUE,
    }
    if strip_api_keys:
        for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENDV_HOME"):
            child.pop(key, None)
    return child


def _run_cli_json(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    check: bool = True,
    allow_masked_placeholder: bool = False,
) -> tuple[int, dict[str, Any], str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "opendv.cli.main", "--json", *argv],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    _assert_no_leaks(
        proc.stdout,
        proc.stderr,
        allow_masked_placeholder=allow_masked_placeholder,
    )
    payload: dict[str, Any] = json.loads(proc.stdout) if proc.stdout.strip() else {}
    if check:
        assert proc.returncode == 0, f"CLI {argv} failed ({proc.returncode}): {proc.stderr or proc.stdout}"
        assert payload.get("ok") is True, payload
    return proc.returncode, payload, proc.stdout, proc.stderr


def _build_mode1_enrichment_prompt(
    ws: Path,
    ground_resp: GroundingResponse,
    base_ont: GraphAOntology,
) -> str:
    packets_json = json.dumps(
        [p.model_dump(mode="json") for p in ground_resp.enrichment_packets],
        indent=2,
    )
    concept_summary = [
        {
            "concept_uri": c.concept_uri,
            "concept_name": c.concept_name,
            "description": c.description,
            "attributes": [
                {"name": a.name, "description": a.description, "is_pii": a.is_pii}
                for a in c.attributes
            ],
        }
        for c in base_ont.concepts
    ]
    base_concepts_json = json.dumps(concept_summary, indent=2)
    return (
        f"Work strictly inside {ws}. Do NOT create .opendv/ or call `opendv project init`.\n"
        "Your ONLY deliverable is writing valid JSON to `out/enrichment_deltas.json` matching "
        "`EnrichmentDeltaBatch` (`src/opendv/models/enrichment.py` & `ontology_deltas.py`).\n\n"
        "Strict Schema Requirements:\n"
        '- Top-level object: `{"ops": [<EnrichmentProposedOp>, ...]}` (extra keys forbidden).\n'
        '- Each `<EnrichmentProposedOp>` has `{"op": <OntologyDelta>, "citation_proposals": [<CitationProposal>]}`.\n'
        '- Each `<CitationProposal>` has `{"doc_id": "<doc_id>", "page_number": <int >= 1>, "block_id": "<block_id>", "verbatim_quote": "<exact substring >= 12 chars copied verbatim from block text_sanitized>"}`.\n'
        "- You MUST include BOTH risk tiers:\n"
        "  1) At least ONE `LOW_DESCRIPTIVE` op targeting an EXISTING concept/attribute below whose description is blank or auto-generated, such as:\n"
        '     - `UpdateAttributeMetadata`: `{"op_type": "UpdateAttributeMetadata", "concept_uri": "<existing concept_uri>", "attribute_name": "c_int_tco2", "description": "<decoded meaning without modifying logical_type/nullable/is_business_key/is_pii>", "synonyms_add": ["scope_1_2_carbon_intensity"]}`\n'
        '     - and/or `SetDescription`: `{"op_type": "SetDescription", "concept_uri": "<existing concept_uri>", "description": "<concise grounded domain description>"}`\n'
        "  2) At least ONE `HIGH_STRUCTURAL` op (note: `AddSourceCitation` is classified as `LOW_DESCRIPTIVE`, NOT `HIGH_STRUCTURAL`), such as:\n"
        '     - `AddEnumeration`: `{"op_type": "AddEnumeration", "enumeration": {"enum_uri": "urn:opendv:opendv:enum:bch_sev", "enumeration_name": "bch_sev", "target_reference_table": "ref_bch_sev", "codes": {"HARD_BREACH": "Hard Mandate Breach"}, "description": "...", "source_citations": []}}`\n'
        '     - and/or `AddRelationship` / `AddConcept` / `AddAttribute` (setting exact required fields).\n'
        "- Every op MUST have >= 1 entry in `citation_proposals` copied VERBATIM from a `text_sanitized` field in the packets below with exact `doc_id`, `page_number`, and `block_id`.\n"
        "- NEVER cite Page 4, NEVER invent quotes, NEVER output `<MASKED_PII>` or `[REDACTED_*]` or email/phone strings, and NEVER set `is_pii=false` on PII columns.\n\n"
        f"Existing Base Ontology Concepts:\n```json\n{base_concepts_json}\n```\n\n"
        f"Retrieved `enrichment_packets` JSON:\n```json\n{packets_json}\n```\n\n"
        "Write `out/enrichment_deltas.json` now and stop once written."
    )


def _validate_mode1_candidate_deltas(
    ws: Path,
    env: dict[str, str],
) -> tuple[str | None, dict[str, Any] | None]:
    deltas_path = ws / "out" / "enrichment_deltas.json"
    if not deltas_path.is_file():
        return ("Missing `out/enrichment_deltas.json`. Create it using the exact schema.", None)
    try:
        raw = deltas_path.read_text(encoding="utf-8")
        _assert_no_leaks(raw)
        EnrichmentDeltaBatch.model_validate_json(raw)
    except (OSError, ValueError, AssertionError) as exc:
        return (f"`out/enrichment_deltas.json` failed EnrichmentDeltaBatch validation: {exc}", None)

    rc, proj_payload, stdout, stderr = _run_cli_json(
        [
            "ontology",
            "project",
            "--grounding",
            "out/ground_resp.json",
            "--profile",
            "out/profile.json",
            "--doc",
            "am_custody_and_voting_guide.pdf",
            "--doc",
            "am_stewardship_domain_notes.md",
            "--enrichment-deltas",
            "out/enrichment_deltas.json",
            "--steward-control",
            "structural",
            "--out",
            "out/enriched.yaml",
        ],
        cwd=ws,
        env=env,
        check=False,
    )
    if rc != 0 or proj_payload.get("ok") is not True:
        return (f"`opendv ontology project` failed ({rc}): {stderr or stdout}", None)
    data = proj_payload.get("data") or {}
    enr_raw = data.get("enrichment_projection")
    if enr_raw is None:
        return ("`enrichment_projection` missing from `ontology project` response.", None)
    enr = EnrichmentProjectionResult.model_validate(enr_raw)
    issues: list[str] = []
    if enr.metrics.citations_rejected_v4 > 0 or enr.rejected_claims:
        issues.append(
            "Gate V4 / claim rejections occurred: "
            + json.dumps([r.model_dump(mode="json") for r in enr.rejected_claims], indent=2)
        )
    if enr.metrics.citations_verified < 1:
        issues.append("Expected metrics.citations_verified >= 1.")
    if enr.metrics.deltas_low_descriptive < 1:
        issues.append(
            "Expected metrics.deltas_low_descriptive >= 1 (include UpdateAttributeMetadata on a blank/auto-generated attribute or SetDescription on an existing concept)."
        )
    if enr.metrics.deltas_high_structural < 1:
        issues.append(
            "Expected metrics.deltas_high_structural >= 1 (include AddEnumeration, AddRelationship, AddConcept, or AddAttribute; AddSourceCitation counts as LOW_DESCRIPTIVE)."
        )
    if issues:
        return ("\n".join(issues), data)
    return (None, data)


def _collect_staged_enrichment_commit_ops(svc: Any, project_id: str) -> tuple[list[Any], list[str]]:
    """Collect, order, and deduplicate staged_candidates including enrichment metadata/citations."""
    bundle = svc.get_ontology_bundle(project_id)
    grounded_uris: set[str] = set()
    for sc in bundle.staged_candidates:
        if sc.status == "PROMOTED" or sc.grounding_path == "PATH_B2":
            continue
        for op in sc.staged_ops:
            cu = getattr(op, "concept_uri", None)
            if isinstance(cu, str) and op.op_type in (
                "AddConcept",
                "AddTableBinding",
                "AddExternalMapping",
                "AddSourceCitation",
                "AddMcpEvidence",
            ):
                grounded_uris.add(cu)
    b2_concept_uris = {
        op.concept_uri
        for sc in bundle.staged_candidates
        if sc.status != "PROMOTED" and sc.grounding_path == "PATH_B2"
        for op in sc.staged_ops
        if op.op_type == "AddConcept"
    }
    existing_uris = {c.concept_uri for c in bundle.ontology.concepts}
    rejected_b2_uris = b2_concept_uris - grounded_uris - existing_uris
    op_order = {
        "AddConcept": 0,
        "AddEnumeration": 1,
        "AddEnumerationCode": 2,
        "AddTableBinding": 3,
        "AddAttribute": 4,
        "SetDescription": 5,
        "UpdateAttributeMetadata": 6,
        "SetConceptKeyAuthority": 7,
        "AddKeyAuthorityPattern": 8,
        "AddRelationship": 9,
        "UpdateRelationshipMetadata": 10,
        "AddSynonym": 11,
        "AddSourceCitation": 12,
        "SetConceptGovernanceTags": 13,
    }
    accepted = [
        sc
        for sc in bundle.staged_candidates
        if sc.status != "PROMOTED"
        and not (
            sc.grounding_path == "PATH_B2"
            and any(
                op.op_type == "AddConcept" and op.concept_uri in rejected_b2_uris
                for op in sc.staged_ops
            )
        )
    ]

    def _refs_rejected(op: Any) -> bool:
        if op.op_type == "AddRelationship":
            rel = op.relationship
            return (
                rel.source_concept_uri in rejected_b2_uris
                or rel.target_concept_uri in rejected_b2_uris
            )
        return getattr(op, "concept_uri", None) in rejected_b2_uris

    raw_ops = [op for sc in accepted for op in sc.staged_ops if not _refs_rejected(op)]
    raw_ops.sort(key=lambda o: op_order.get(o.op_type, 20))
    bound_cols_by_concept: dict[str, set[str]] = {}
    for op in raw_ops:
        if op.op_type == "AddConcept":
            bound_cols_by_concept.setdefault(op.concept_uri, set()).update(
                b.col_name for b in op.table_bindings
            )
        elif op.op_type == "AddTableBinding":
            bound_cols_by_concept.setdefault(op.concept_uri, set()).add(op.binding.col_name)
    attrs_on_bound_concepts: dict[str, set[str]] = {}
    for op in raw_ops:
        if op.op_type == "AddAttribute" and bound_cols_by_concept.get(op.concept_uri):
            attrs_on_bound_concepts.setdefault(op.attribute.name, set()).add(op.concept_uri)
    commit_ops: list[Any] = []
    seen_c: set[str] = set()
    seen_r: set[str] = set()
    seen_e: dict[str, int] = {}
    seen_b: set[tuple[str, str, str]] = set()
    seen_a: set[tuple[str, str]] = {
        (c.concept_uri, a.name) for c in bundle.ontology.concepts for a in c.attributes
    }
    for op in raw_ops:
        if op.op_type == "AddConcept":
            if op.concept_uri in seen_c:
                from opendv.models.ontology_deltas import (
                    AddAttribute,
                    AddSourceCitation,
                    AddTableBinding,
                    SetConceptKeyAuthority,
                )

                for b in op.table_bindings:
                    bk = (op.concept_uri, b.table_id, b.col_name)
                    if bk not in seen_b:
                        seen_b.add(bk)
                        commit_ops.append(AddTableBinding(concept_uri=op.concept_uri, binding=b))
                for a in op.attributes:
                    ak = (op.concept_uri, a.name)
                    if ak not in seen_a:
                        seen_a.add(ak)
                        commit_ops.append(AddAttribute(concept_uri=op.concept_uri, attribute=a))
                for cit in op.source_citations:
                    commit_ops.append(AddSourceCitation(concept_uri=op.concept_uri, citation=cit))
                if op.key_authority_tier == "TIER_1_GLOBAL_STANDARD":
                    commit_ops.append(
                        SetConceptKeyAuthority(
                            concept_uri=op.concept_uri,
                            key_authority_tier=op.key_authority_tier,
                        )
                    )
                continue
            seen_c.add(op.concept_uri)
            for b in op.table_bindings:
                seen_b.add((op.concept_uri, b.table_id, b.col_name))
            for a in op.attributes:
                seen_a.add((op.concept_uri, a.name))
        elif op.op_type == "AddTableBinding":
            bk = (op.concept_uri, op.binding.table_id, op.binding.col_name)
            if bk in seen_b:
                continue
            seen_b.add(bk)
        elif op.op_type == "AddAttribute":
            owners = attrs_on_bound_concepts.get(op.attribute.name, set())
            if (
                op.attribute.name not in bound_cols_by_concept.get(op.concept_uri, set())
                and any(u != op.concept_uri and op.attribute.name in bound_cols_by_concept.get(u, set()) for u in owners)
            ):
                continue
            ak = (op.concept_uri, op.attribute.name)
            if ak in seen_a:
                continue
            seen_a.add(ak)
        elif (
            op.op_type == "UpdateAttributeMetadata"
            or (op.op_type == "AddSourceCitation" and op.concept_uri and op.attribute_name)
        ):
            if (op.concept_uri, op.attribute_name) not in seen_a:
                continue
        elif op.op_type == "AddRelationship":
            if op.relationship.relationship_uri in seen_r:
                continue
            seen_r.add(op.relationship.relationship_uri)
        elif op.op_type == "AddEnumeration":
            existing_idx = seen_e.get(op.enumeration.enum_uri)
            if existing_idx is not None:
                prev_op = commit_ops[existing_idx]
                prev_codes = prev_op.enumeration.codes
                new_codes = op.enumeration.codes
                if new_codes and (set(prev_codes) == {"DEFAULT"} or len(new_codes) > len(prev_codes)):
                    commit_ops[existing_idx] = op
                continue
            seen_e[op.enumeration.enum_uri] = len(commit_ops)
        commit_ops.append(op)
    staged_ids = [
        sc.candidate_id
        for sc in accepted
        if any(not _refs_rejected(op) for op in sc.staged_ops)
    ]
    return commit_ops, staged_ids


async def _resolve_svc_ontology_holds(svc: Any, project_id: str, run_id: str) -> Any:
    cur = svc.get_ontology_run(project_id, run_id)
    for _ in range(6):
        if cur.status != "HOLD_CHECKPOINTED":
            break
        answers = {
            q.question_id: (
                q.recommended_answer
                or "Use isin_cd as Security Tier-1 BK, iss_lei as Issuer Tier-1 BK, mark off_contact as PII satellite, and proceed."
            )
            for q in cur.pending_questions
        }
        if not answers:
            break
        cur = await svc.answer_ontology_hold(project_id, run_id, HoldAnswersReq(answers=answers))
    assert cur.status in ("COMPLETED", "UNCERTIFIED_DRAFT"), cur
    return cur


async def _resolve_svc_vault_holds(svc: Any, project_id: str, run_id: str) -> Any:
    cur = svc.get_vault_run(project_id, run_id)
    for _ in range(8):
        if cur.status != "HOLD_CHECKPOINTED":
            break
        questions = list(cur.pending_questions)
        is_horizon = bool(questions) and all(hasattr(q, "brk_code") for q in questions)
        if not questions:
            questions = list(svc.get_vault_status(project_id, run_id=run_id, holds_only=True).open_holds)
            is_horizon = True
        answers = {
            q.question_id: (
                getattr(q, "recommended_answer", None)
                or getattr(q, "recommended_option_id", None)
                or (q.options[0].option_id if getattr(q, "options", None) else ("accept" if is_horizon else "proceed"))
            )
            for q in questions
        }
        if is_horizon:
            cur = await svc.submit_horizon_steering(
                project_id,
                run_id,
                HorizonActionReq(
                    action="accept",
                    answers=answers,
                    notes="Accept recommended Horizon assumptions for live E2E verification.",
                ),
            )
        else:
            cur = await svc.submit_vault_decisions(
                project_id, run_id, HoldAnswersReq(answers=answers)
            )
    assert cur.status in ("COMPLETED", "CERTIFIED", "CERTIFIED_FAST"), cur
    return cur


@pytest.mark.live_provider
@pytest.mark.live_e2e
def test_mode1_live_external_agent_structured_anchored_enrichment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mode-1 CLI ground --profile --doc -> live external agent EnrichmentDeltaBatch -> project --steward-control structural."""
    import asyncio

    binary = asyncio.run(require_verified_provider())
    assert binary is not None, f"Mode-1 CLI requires CLI harness, got {live_provider()!r}"
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("NO_PROXY", _NO_PROXY_VALUE)
    monkeypatch.setenv("no_proxy", _NO_PROXY_VALUE)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    db_dst = env.ws / _BENCHMARK_SQLITE.name
    pdf_dst = env.ws / _BENCHMARK_PDF.name
    md_dst = env.ws / _BENCHMARK_NOTES.name
    shutil.copy2(_BENCHMARK_SQLITE, db_dst)
    shutil.copy2(_BENCHMARK_PDF, pdf_dst)
    shutil.copy2(_BENCHMARK_NOTES, md_dst)
    out_dir = env.ws / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    if (env.ws / ".opendv").exists():
        shutil.rmtree(env.ws / ".opendv")

    cli_env = _with_live_proxy_env(dict(os.environ), strip_api_keys=True)

    # 1. Profile am_cryptic.sqlite into out/profile.json (PII samples must mask as <MASKED_PII>).
    _run_cli_json(
        ["model", "profile", "--source", f"sqlite:{db_dst.name}", "--out", "out/profile.json"],
        cwd=env.ws,
        env=cli_env,
        allow_masked_placeholder=True,
    )
    assert (out_dir / "profile.json").is_file()
    profile_raw = (out_dir / "profile.json").read_text(encoding="utf-8")
    _assert_no_leaks(profile_raw, allow_masked_placeholder=True)
    off_col = next(
        col
        for prof in json.loads(profile_raw)["profiles"]
        for tbl in prof["tables"]
        for col in tbl["columns"]
        if col["col_name"] == "off_contact"
    )
    assert off_col["pii_tags"]
    assert off_col["shape_stats"]["pii_suppressed"] is True
    assert off_col["sample_values"] and all(v == "<MASKED_PII>" for v in off_col["sample_values"])

    # 2. Ground profile + PDF (Page 4 unapproved scan) + Markdown notes deterministically.
    _, ground_payload, _, _ = _run_cli_json(
        [
            "ontology",
            "ground",
            "--profile",
            "out/profile.json",
            "--doc",
            pdf_dst.name,
            "--doc",
            md_dst.name,
            "--out",
            "out/ground_resp.json",
        ],
        cwd=env.ws,
        env=cli_env,
    )
    ground_resp = GroundingResponse.model_validate(ground_payload["data"])
    assert ground_resp.enrichment_packets, "Expected non-empty enrichment_packets"
    assert ground_resp.enrichment_metrics is not None
    assert ground_resp.enrichment_metrics.pages_skipped_unapproved_scan >= 1
    returned_blocks = [b for pkt in ground_resp.enrichment_packets for b in pkt.blocks]
    assert returned_blocks
    for blk in returned_blocks:
        assert not (blk.filename == pdf_dst.name and blk.page_number == 4)
        for scan_sentinel in _UNAPPROVED_SCAN_SENTINELS:
            assert scan_sentinel not in blk.text_sanitized
    _assert_no_leaks(ground_payload["data"] and json.dumps(ground_payload["data"]))

    # Project baseline ontology for prompt anchoring (keeps Mode-1 stateless).
    _, base_proj_payload, _, _ = _run_cli_json(
        [
            "ontology",
            "project",
            "--grounding",
            "out/ground_resp.json",
            "--profile",
            "out/profile.json",
            "--out",
            "out/base_ont.yaml",
        ],
        cwd=env.ws,
        env=cli_env,
    )
    base_ont = GraphAOntology.model_validate(base_proj_payload["data"]["ontology"])
    assert base_ont.concepts

    # 3. Invoke verified live external CLI agent to author out/enrichment_deltas.json.
    prompt = _build_mode1_enrichment_prompt(env.ws, ground_resp, base_ont)
    for attempt in range(2):
        proc = subprocess.run(
            external_mode1_argv(binary, str(env.ws), prompt),
            cwd=str(env.ws),
            env=cli_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=960,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        _assert_no_leaks(proc.stdout, proc.stderr)
        err_msg, _ = _validate_mode1_candidate_deltas(env.ws, cli_env)
        if err_msg is None:
            break
        assert attempt == 0, f"Live Mode-1 agent failed after retry: {err_msg}"
        prompt = (
            f"Repair `out/enrichment_deltas.json` in {env.ws} to resolve these validation issues:\n"
            f"{err_msg}\n\n"
            "Keep ONLY valid `EnrichmentDeltaBatch` JSON with both `LOW_DESCRIPTIVE` and "
            "`HIGH_STRUCTURAL` ops and verbatim citations from `out/ground_resp.json` blocks."
        )

    # 4. Execute real CLI `ontology project --steward-control structural` and verify metrics & tiers.
    rc, proj_payload, _, _ = _run_cli_json(
        [
            "ontology",
            "project",
            "--grounding",
            "out/ground_resp.json",
            "--profile",
            "out/profile.json",
            "--doc",
            pdf_dst.name,
            "--doc",
            md_dst.name,
            "--enrichment-deltas",
            "out/enrichment_deltas.json",
            "--steward-control",
            "structural",
            "--out",
            "out/enriched.yaml",
        ],
        cwd=env.ws,
        env=cli_env,
    )
    assert rc == 0
    assert (out_dir / "enriched.yaml").is_file()
    enriched_yaml_text = (out_dir / "enriched.yaml").read_text(encoding="utf-8")
    _assert_no_leaks(enriched_yaml_text)

    enr_proj = EnrichmentProjectionResult.model_validate(
        proj_payload["data"]["enrichment_projection"]
    )
    assert enr_proj.metrics.citations_verified >= 1
    assert enr_proj.metrics.citations_rejected_v4 == 0
    assert enr_proj.metrics.deltas_low_descriptive >= 1
    assert enr_proj.metrics.deltas_high_structural >= 1
    assert enr_proj.auto_staged_deltas
    assert enr_proj.steward_review_deltas

    enriched_ont = GraphAOntology.model_validate(yaml.safe_load(enriched_yaml_text))
    concepts_by_uri = {c.concept_uri: c for c in enriched_ont.concepts}
    enums_by_uri = {e.enum_uri for e in enriched_ont.enumerations}
    rels_by_uri = {r.relationship_uri for r in enriched_ont.relationships}

    for auto_op in enr_proj.auto_staged_deltas:
        if auto_op.op_type == "UpdateAttributeMetadata":
            concept = concepts_by_uri[auto_op.concept_uri]
            attr = next(a for a in concept.attributes if a.name == auto_op.attribute_name)
            if auto_op.description is not None:
                assert attr.description == auto_op.description
            for syn in auto_op.synonyms_add:
                assert syn in attr.synonyms
        elif auto_op.op_type == "SetDescription":
            assert concepts_by_uri[auto_op.concept_uri].description == auto_op.description

    for high_op in enr_proj.steward_review_deltas:
        if high_op.op_type == "AddEnumeration":
            assert high_op.enumeration.enum_uri not in enums_by_uri
        elif high_op.op_type == "AddRelationship":
            assert high_op.relationship.relationship_uri not in rels_by_uri
        elif high_op.op_type == "AddConcept":
            assert high_op.concept_uri not in concepts_by_uri
        elif high_op.op_type == "AddAttribute":
            c_obj = concepts_by_uri.get(high_op.concept_uri)
            if c_obj is not None:
                assert all(a.name != high_op.attribute.name for a in c_obj.attributes)

    assert not (env.ws / ".opendv").exists(), "Mode-1 must leave zero .opendv/ bytes"
    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


@pytest.mark.live_provider
@pytest.mark.live_e2e
@pytest.mark.asyncio
async def test_mode2_live_step4_to_step5_and_stage3_enrichment_vault_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mode-2 Step 4 (pre-approved glossary, Page 4 unapproved) -> Step 5 -> _compact_ont() -> Stage 3 V1-V6b + DDL."""
    await require_verified_provider()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("NO_PROXY", _NO_PROXY_VALUE)
    monkeypatch.setenv("no_proxy", _NO_PROXY_VALUE)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    bench_dir = env.ws / "am_bench"
    bench_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_BENCHMARK_SQLITE, bench_dir / _BENCHMARK_SQLITE.name)
    shutil.copy2(_BENCHMARK_PDF, bench_dir / _BENCHMARK_PDF.name)
    shutil.copy2(_BENCHMARK_NOTES, bench_dir / _BENCHMARK_NOTES.name)

    svc = env.make_service()
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=live_provider(),
                timeout_seconds=900,
                max_turns=40,
                model_overrides=pinned_models(),
                secret_backend="user_state_file",
            )
        )
        proj = svc.init_project(
            ProjectInitReq(
                project_id="enrichment-live-e2e",
                domain_mode="arbitrary",
                domain_namespace="asset_mgmt",
            )
        )
        svc.update_project_settings(
            proj.project_id,
            ProjectSettingsPatchReq(
                glossary_yaml=_AM_PREAPPROVED_GLOSSARY,
                glossary_label="AM Cryptic Benchmark Glossary",
            ),
        )
        svc.attach_source(
            proj.project_id,
            SourceAttachReq(kind="sqlite", uri_or_filename=f"am_bench/{_BENCHMARK_SQLITE.name}"),
        )
        pdf_sum = svc.attach_source(
            proj.project_id,
            SourceAttachReq(kind="pdf", uri_or_filename=f"am_bench/{_BENCHMARK_PDF.name}"),
        )
        svc.attach_source(
            proj.project_id,
            SourceAttachReq(kind="markdown", uri_or_filename=f"am_bench/{_BENCHMARK_NOTES.name}"),
        )

        # Page 4 must remain unapproved throughout Step 4.
        run4 = await svc.start_ontology_construction(
            proj.project_id,
            OntologyConstructReq(
                discovery_mode="incremental_new",
                steward_control="structural",
                hint=(
                    "Ground all 4 tables in am_cryptic.sqlite using ground_columns and "
                    "ground_documents(cluster_id=..., table_ids=...). Split sec_master into "
                    "Security (Tier-1 BK isin_cd) and Issuer (Tier-1 BK iss_lei) linked via "
                    "issued_by; model ProxyBallot, PositionHolding, and IntradayMarginHaircutSchedule; "
                    "classify off_contact as PII; add enumerations (prop_cat, v_cast, esc_t, bch_sev) "
                    "and attach verbatim Gate V4 citations from pages 1-3 of the PDF and the Markdown notes "
                    "without pausing for clarification holds."
                ),
            ),
        )
        run4 = await _resolve_svc_ontology_holds(svc, proj.project_id, run4.run_id)
        assert run4.status in ("COMPLETED", "UNCERTIFIED_DRAFT")

        events4 = svc.runtime_store.tail_run_events(
            proj.project_id, run4.run_id, since_seq=0
        ).events
        _assert_no_leaks(*(json.dumps(ev.payload, default=str) for ev in events4))
        assert any("enrichment_retrieval_metrics" in ev.payload for ev in events4)
        assert any("enrichment_verification_metrics" in ev.payload for ev in events4)

        pdf_after = next(s for s in svc.list_sources(proj.project_id) if s.source_id == pdf_sum.source_id)
        assert 4 not in pdf_after.approved_scan_pages

        bundle = svc.get_ontology_bundle(proj.project_id)
        assert bundle.staged_candidates, "Expected Step 4 staged candidates"
        verified_cits = [
            cit
            for sc in bundle.staged_candidates
            for cit in (
                list(sc.source_citations)
                + [c for op in sc.staged_ops for c in getattr(op, "source_citations", [])]
                + [
                    op.citation
                    for op in sc.staged_ops
                    if getattr(op, "op_type", None) == "AddSourceCitation"
                ]
            )
            if cit.char_start is not None and cit.char_end is not None and cit.content_sha256
        ]
        assert verified_cits, "Expected Gate V4-verified source_citations in staged enrichment"
        for cit in verified_cits:
            assert not (cit.doc_id == pdf_sum.source_id and cit.page_number == 4)
            _assert_no_leaks(cit.verbatim_quote)
            for scan_sentinel in _UNAPPROVED_SCAN_SENTINELS:
                assert scan_sentinel not in cit.verbatim_quote

        commit_ops, staged_ids = _collect_staged_enrichment_commit_ops(svc, proj.project_id)
        assert commit_ops and staged_ids
        base_rev = svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0"
        exclusions = build_accountability_exclusions(
            svc, proj.project_id, commit_ops, base_revision_id=base_rev
        )
        assert len(exclusions) <= 4, f"Too many unmapped residual columns: {exclusions}"
        val = svc.validate_ontology(
            proj.project_id,
            OntologyValidateReq(operations=commit_ops, confirmed_exclusions=exclusions),
        )
        assert val.valid, val.diagnostics

        svc.commit_ontology(
            proj.project_id,
            OntologyCommitReq(
                operations=commit_ops,
                confirmed_exclusions=exclusions,
                base_revision_id=base_rev,
                rationale="Commit structured-anchored enrichment candidates for Stage 3 live E2E",
                committed_proposal_ids=staged_ids,
            ),
        )
        committed_ont = svc.get_ontology_bundle(proj.project_id).ontology
        assert len(committed_ont.concepts) >= 2

        compacted = _compact_ont(committed_ont)
        compacted_json = compact_json_dumps(compacted)
        assert "source_citations" not in compacted_json
        assert "external_mappings" not in compacted_json
        _assert_no_leaks(compacted_json)

        run6 = await svc.build_vault(proj.project_id, VaultBuildReq(policy="balanced"))
        run6 = await _resolve_svc_vault_holds(svc, proj.project_id, run6.run_id)
        assert run6.status in ("COMPLETED", "CERTIFIED", "CERTIFIED_FAST")

        cegar = load_cegar_result(svc.runtime_store, proj.project_id, run6.run_id)
        assert cegar is not None and cegar.verifier_report is not None
        assert cegar.verifier_report.v1_v6_fail_count == 0
        assert cegar.verifier_report.v6b_fail_count == 0
        assert svc.verify_vault(proj.project_id).passed is True

        ir = svc.get_vault_ir(proj.project_id)
        hub_names_lower = {h.hub_name.lower() for h in ir.hubs}
        bk_cols = {bk.col_name for h in ir.hubs for bk in h.business_keys}
        assert any("sec" in name for name in hub_names_lower) or "isin_cd" in bk_cols
        assert any("iss" in name for name in hub_names_lower) or "iss_lei" in bk_cols
        assert any(s.sat_kind == "PII" for s in ir.satellites) or any(
            t.col_name == "off_contact" and t.disposition == "EXCLUDED_PII"
            for t in ir.column_triage
        )
        assert ir.reference_tables or committed_ont.enumerations

        compiled = svc.compile_target(
            proj.project_id,
            StorageCompileReq(target_id="duckdb_local", verify_runtime=True),
        )
        assert not isinstance(compiled, list)
        ddl_files = [a for a in compiled.artifacts if a.kind == "ddl"]
        assert ddl_files, f"Expected DDL artifacts, got {compiled.artifacts}"
        ddl_chunks = [
            svc.read_target_file(proj.project_id, "duckdb_local", f.relpath)[0].decode(
                "utf-8", errors="replace"
            )
            for f in ddl_files
        ]
        combined_ddl = "\n".join(ddl_chunks)
        assert "CREATE " in combined_ddl.upper()
        _assert_no_leaks(combined_ddl, json.dumps(ir.model_dump(mode="json"), default=str))
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes
