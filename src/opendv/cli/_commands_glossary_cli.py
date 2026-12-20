"""CLI commands for `opendv ontology {spec, glossary, project}` (Mode-1 stateless & Mode-2)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer
import yaml
from pydantic import ValidationError

from opendv.cli._client import CliClient
from opendv.cli._commands_grounding import parse_approved_scan_pages
from opendv.cli._output import CliGlobalOptions, read_text_arg
from opendv.cli.commands_core import run_cli_action
from opendv.cli.commands_model import _run_stateless_action, _write_out_json
from opendv.models import (
    ErrorCode,
    GlossaryApproveReq,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
    GroundingResponse,
    OpenDVError,
)
from opendv.models.enrichment import EnrichmentDeltaBatch, StewardControlLevel
from opendv.models.ontology import GraphAOntology
from opendv.models.project import OntologyWaiverSpec
from opendv.models.wire_dtos_vault import ProfileBundle

_VALID_SPEC_PARTS = frozenset(
    {"all", "glossary", "packets", "descriptions", "containment", "enrichment"}
)
_MODE1_GLOSSARY_ACTIONS = frozenset({"emit-packet", "validate", "approve"})
_MODE2_GLOSSARY_ACTIONS = frozenset({"show", "bootstrap", "approve", "reject", "confirm"})


def _validate_non_blank(val: str | None, *, flag: str) -> str:
    if val is None or not val.strip():
        raise OpenDVError(
            f"{flag} is required and cannot be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return val.strip()


def ontology_spec(
    ctx: typer.Context,
    part: Annotated[
        str,
        typer.Option(
            "--part",
            help="Spec subset: all, glossary, packets, descriptions, containment, or enrichment.",
        ),
    ] = "all",
) -> None:
    """Emit Layer-1 glossary, work-packet, description, containment, and enrichment schemas."""

    def _run(_opts: CliGlobalOptions) -> Any:
        if part not in _VALID_SPEC_PARTS:
            raise OpenDVError(
                f"Invalid --part '{part}'; expected one of {sorted(_VALID_SPEC_PARTS)}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        from opendv.service.workflows.ontology_stateless import spec_stateless

        typed_part = cast(
            Literal["all", "glossary", "packets", "descriptions", "containment", "enrichment"],
            part,
        )
        return spec_stateless(part=typed_part)

    _run_stateless_action(ctx, _run)


def ontology_project(
    ctx: typer.Context,
    profile: Annotated[
        Path,
        typer.Option("--profile", help="Path to ProfileBundle JSON from `opendv model profile`."),
    ],
    grounding: Annotated[
        Path | None,
        typer.Option("--grounding", help="Optional path to GroundingResponse JSON file."),
    ] = None,
    existing_ontology: Annotated[
        Path | None,
        typer.Option("--existing-ontology", help="Optional existing GraphAOntology YAML file."),
    ] = None,
    glossary: Annotated[
        Path | None,
        typer.Option("--glossary", help="Optional pinned glossary YAML file."),
    ] = None,
    fibo_pack: Annotated[
        Path | None,
        typer.Option("--fibo-pack", help="Optional custom FIBO Pack v2 JSON file."),
    ] = None,
    doc: Annotated[
        list[str] | None,
        typer.Option(
            "--doc",
            help="Repeatable local document path (.pdf, .docx, .md, .txt) for citation checks.",
        ),
    ] = None,
    approved_scan_pages: Annotated[
        list[str] | None,
        typer.Option(
            "--approved-scan-pages",
            help="Repeatable approved scanned pages '<doc_id_or_filename>:<p1,p2>'.",
        ),
    ] = None,
    enrichment_deltas: Annotated[
        Path | None,
        typer.Option("--enrichment-deltas", help="Path to EnrichmentDeltaBatch JSON file."),
    ] = None,
    steward_control: Annotated[
        str,
        typer.Option("--steward-control", help="Steward control level: structural, all, or off."),
    ] = "structural",
    ontology_waivers: Annotated[
        Path | None,
        typer.Option(
            "--ontology-waivers",
            help="YAML/JSON OntologyWaiverSpec mapping ({waivers: [...]}).",
        ),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Write projected GraphAOntology YAML to file."),
    ] = None,
) -> None:
    """Statelessly project GroundingResponse / EnrichmentDeltaBatch to GraphAOntology YAML."""

    def _run(_opts: CliGlobalOptions) -> Any:
        from opendv.service.os_platform import atomic_write_text
        from opendv.service.workflows.ontology_stateless import project_stateless

        if glossary is not None and fibo_pack is not None:
            raise OpenDVError(
                "Specify at most one of --glossary or --fibo-pack.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if grounding is None and enrichment_deltas is None:
            raise OpenDVError(
                "Specify at least one of --grounding or --enrichment-deltas.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if doc is not None and (not doc or any(not item.strip() for item in doc)):
            raise OpenDVError(
                "--doc cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if enrichment_deltas is not None and not doc:
            raise OpenDVError(
                "--doc is required when --enrichment-deltas is provided.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if steward_control not in ("structural", "all", "off"):
            raise OpenDVError(
                f"Invalid --steward-control '{steward_control}'; expected structural, all, or off.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        parsed_approved = parse_approved_scan_pages(approved_scan_pages)

        resp: GroundingResponse | None = (
            GroundingResponse.model_validate_json(
                read_text_arg(str(grounding), label="--grounding")
            )
            if grounding is not None
            else None
        )
        prof = ProfileBundle.model_validate_json(read_text_arg(str(profile), label="--profile"))
        base_ont: GraphAOntology | None = None
        if existing_ontology is not None:
            raw_yaml = read_text_arg(str(existing_ontology), label="--existing-ontology")
            try:
                parsed = yaml.safe_load(raw_yaml)
            except yaml.YAMLError as exc:
                raise OpenDVError(
                    f"Invalid YAML in --existing-ontology: {exc}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ) from exc
            base_ont = GraphAOntology.model_validate(parsed)

        enr_batch: EnrichmentDeltaBatch | None = (
            EnrichmentDeltaBatch.model_validate_json(
                read_text_arg(str(enrichment_deltas), label="--enrichment-deltas")
            )
            if enrichment_deltas is not None
            else None
        )
        glossary_bytes = (
            read_text_arg(str(glossary), label="--glossary").encode("utf-8")
            if glossary is not None
            else None
        )
        waivers_list: list[OntologyWaiverSpec] = []
        if ontology_waivers is not None:
            raw_w = read_text_arg(str(ontology_waivers), label="--ontology-waivers")
            try:
                parsed_w = yaml.safe_load(raw_w)
            except yaml.YAMLError as exc:
                raise OpenDVError(
                    f"Invalid YAML/JSON in --ontology-waivers: {exc}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ) from exc
            if isinstance(parsed_w, list):
                raise OpenDVError(
                    "--ontology-waivers must be a mapping with a 'waivers' list, not a bare list.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            if not isinstance(parsed_w, dict) or not isinstance(parsed_w.get("waivers"), list):
                raise OpenDVError(
                    "--ontology-waivers expects a mapping containing a 'waivers' list.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            try:
                waivers_list = [OntologyWaiverSpec.model_validate(w) for w in parsed_w["waivers"]]
            except ValidationError as exc:
                raise OpenDVError(
                    f"Invalid OntologyWaiverSpec entry in --ontology-waivers: {exc}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ) from exc
        updated_ont, proj_res = project_stateless(
            resp,
            prof,
            existing_ontology=base_ont,
            glossary_bytes=glossary_bytes,
            fibo_pack_path=Path(fibo_pack) if fibo_pack is not None else None,
            doc_paths=list(doc or ()),
            approved_scan_pages=parsed_approved,
            enrichment_deltas=enr_batch,
            steward_control=cast(StewardControlLevel, steward_control),
            ontology_waivers=waivers_list,
        )
        ont_yaml = yaml.safe_dump(updated_ont.model_dump(mode="json"), sort_keys=False)
        out_path: str | None = None
        if out is not None:
            target = Path(out).resolve()
            atomic_write_text(target, ont_yaml)
            out_path = str(target)
        return {
            "ontology": updated_ont.model_dump(mode="json"),
            "ontology_yaml": ont_yaml,
            "suggested_delta_count": len(proj_res.suggested_deltas),
            "clarification_question_count": len(proj_res.clarification_questions),
            "held_table_ids": list(proj_res.held_table_ids),
            "enrichment_projection": (
                proj_res.enrichment_projection.model_dump(mode="json")
                if proj_res.enrichment_projection is not None
                else None
            ),
            "out_path": out_path,
        }

    _run_stateless_action(ctx, _run)


def _run_mode1_glossary(
    *,
    action: str,
    profile: Path | None,
    existing_glossary: Path | None,
    draft_in: Path | None,
    expected_sha256: str | None,
    feedback: str | None,
    approved_by: str,
    approve_patch: bool,
    wait: bool,
    out: Path | None,
) -> Any:
    from opendv.service.os_platform import atomic_write_text
    from opendv.service.workflows.ontology_stateless import (
        approve_glossary_draft_stateless,
        emit_bootstrap_packets_stateless,
        validate_glossary_draft_stateless,
    )

    if action not in _MODE1_GLOSSARY_ACTIONS:
        raise OpenDVError(
            f"Invalid Mode-1 glossary --action '{action}'; "
            f"expected one of {sorted(_MODE1_GLOSSARY_ACTIONS)}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if (
        expected_sha256 is not None
        or feedback is not None
        or approve_patch
        or wait
    ):
        raise OpenDVError(
            "--expected-sha256, --feedback, --approve-patch, and --wait require --project.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    if action == "emit-packet":
        if profile is None:
            raise OpenDVError(
                "--profile is required for `--action emit-packet`.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        bundle = ProfileBundle.model_validate_json(read_text_arg(str(profile), label="--profile"))
        existing_yaml = (
            read_text_arg(str(existing_glossary), label="--existing-glossary")
            if existing_glossary is not None
            else None
        )
        pkt_bundle = emit_bootstrap_packets_stateless(
            bundle,
            existing_glossary_yaml=existing_yaml,
        )
        _write_out_json(out, pkt_bundle)
        return pkt_bundle

    if draft_in is None:
        raise OpenDVError(
            f"--draft-in is required for Mode-1 `--action {action}`.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    draft_text = read_text_arg(str(draft_in), label="--draft-in")

    if action == "validate":
        prof_opt = (
            ProfileBundle.model_validate_json(read_text_arg(str(profile), label="--profile"))
            if profile is not None
            else None
        )
        res = validate_glossary_draft_stateless(draft_text, profile_bundle=prof_opt)
        _write_out_json(out, res)
        return res

    pinned, canonical_yaml = approve_glossary_draft_stateless(
        draft_text,
        approved_by=approved_by,
    )
    if out is not None:
        atomic_write_text(Path(out).resolve(), canonical_yaml)
    return pinned


def _run_mode2_glossary(
    client: CliClient,
    *,
    project: str,
    action: str,
    mode: str,
    profile: Path | None,
    existing_glossary: Path | None,
    draft_in: Path | None,
    expected_sha256: str | None,
    feedback: str | None,
    approved_by: str,
    approve_patch: bool,
    wait: bool,
    out: Path | None,
) -> Any:
    if profile is not None or existing_glossary is not None:
        raise OpenDVError(
            "--profile and --existing-glossary cannot be combined with --project.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if action not in _MODE2_GLOSSARY_ACTIONS:
        raise OpenDVError(
            f"Invalid Mode-2 glossary --action '{action}'; "
            f"expected one of {sorted(_MODE2_GLOSSARY_ACTIONS)}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if action == "show":
        shown = client.get_ontology_glossary(project)
        _write_out_json(out, shown)
        return shown
    if action == "bootstrap":
        if mode not in {"cold_start", "additive_patch"}:
            raise OpenDVError(
                f"Invalid --mode '{mode}'; expected cold_start or additive_patch.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        typed_mode = cast(Literal["cold_start", "additive_patch"], mode)
        res = client.bootstrap_glossary(project, GlossaryBootstrapReq(mode=typed_mode))
        _write_out_json(out, res)
        return res

    sha = _validate_non_blank(expected_sha256, flag="--expected-sha256")
    if action == "approve":
        from opendv.service.workflows.ontology_stateless import extract_yaml_from_draft_input

        draft_yaml = (
            extract_yaml_from_draft_input(read_text_arg(str(draft_in), label="--draft-in"))
            if draft_in is not None
            else None
        )
        res = client.approve_glossary(
            project,
            GlossaryApproveReq(
                draft_yaml=draft_yaml,
                approve_patch=approve_patch,
                expected_draft_sha256=sha,
                approved_by=approved_by,
            ),
            wait=wait,
        )
        _write_out_json(out, res)
        return res

    if action == "reject":
        fb = _validate_non_blank(feedback, flag="--feedback")
        res = client.reject_glossary(
            project,
            GlossaryRejectReq(expected_draft_sha256=sha, feedback=fb),
        )
        _write_out_json(out, res)
        return res

    res = client.confirm_imported_glossary(
        project,
        GlossaryConfirmReq(expected_glossary_sha256=sha, confirmed_by=approved_by),
    )
    _write_out_json(out, res)
    return res


def ontology_glossary(
    ctx: typer.Context,
    action: Annotated[
        str,
        typer.Option(
            "--action",
            help=(
                "Mode 1: emit-packet|validate|approve. "
                "Mode 2 (--project): show|bootstrap|approve|reject|confirm."
            ),
        ),
    ],
    project: Annotated[
        str | None,
        typer.Option("--project", help="Optional project ID for managed Mode-2 lifecycle."),
    ] = None,
    mode: Annotated[
        str,
        typer.Option("--mode", help="Bootstrap mode: cold_start or additive_patch."),
    ] = "cold_start",
    profile: Annotated[
        Path | None,
        typer.Option("--profile", help="Path to ProfileBundle JSON (Mode 1)."),
    ] = None,
    existing_glossary: Annotated[
        Path | None,
        typer.Option("--existing-glossary", help="Existing glossary YAML for Wave-2 packet emit."),
    ] = None,
    draft_in: Annotated[
        Path | None,
        typer.Option("--draft-in", help="Path to draft glossary YAML or GlossaryDraftBundle JSON."),
    ] = None,
    expected_sha256: Annotated[
        str | None,
        typer.Option("--expected-sha256", help="Expected draft/patch/glossary SHA-256."),
    ] = None,
    feedback: Annotated[
        str | None,
        typer.Option("--feedback", help="Steward rejection feedback (Mode 2 --action reject)."),
    ] = None,
    approved_by: Annotated[
        str,
        typer.Option("--approved-by", help="Steward actor identifier."),
    ] = "steward",
    approve_patch: Annotated[
        bool,
        typer.Option("--approve-patch", help="Approve staged Wave-2 GlossaryPatchProposal."),
    ] = False,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Output file path (JSON or canonical YAML on Mode-1 approve)."),
    ] = None,
    wait: Annotated[
        bool,
        typer.Option("--wait", help="Poll resumed Step-4 Phase-B run until terminal/hold."),
    ] = False,
) -> None:
    """Stateless glossary packet/validation/approval (Mode 1) or managed steward gate (Mode 2)."""
    if project is None:
        _run_stateless_action(
            ctx,
            lambda _opts: _run_mode1_glossary(
                action=action,
                profile=profile,
                existing_glossary=existing_glossary,
                draft_in=draft_in,
                expected_sha256=expected_sha256,
                feedback=feedback,
                approved_by=approved_by,
                approve_patch=approve_patch,
                wait=wait,
                out=out,
            ),
        )
        return

    clean_pid = project.strip()
    if not clean_pid:
        _run_stateless_action(
            ctx,
            lambda _opts: _validate_non_blank(project, flag="--project"),
        )
        return

    run_cli_action(
        ctx,
        lambda c: _run_mode2_glossary(
            c,
            project=clean_pid,
            action=action,
            mode=mode,
            profile=profile,
            existing_glossary=existing_glossary,
            draft_in=draft_in,
            expected_sha256=expected_sha256,
            feedback=feedback,
            approved_by=approved_by,
            approve_patch=approve_patch,
            wait=wait,
            out=out,
        ),
    )


__all__ = [
    "ontology_glossary",
    "ontology_project",
    "ontology_spec",
]
