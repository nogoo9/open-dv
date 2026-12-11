"""CLI command implementations for `opendv ontology ground` and `opendv ontology fibo-sync`."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer

from opendv.cli._client import CliClient
from opendv.cli._output import CliGlobalOptions, read_text_arg
from opendv.cli.commands_core import run_cli_action
from opendv.cli.commands_model import _run_stateless_action
from opendv.models import (
    ErrorCode,
    FiboSyncReq,
    FiboSyncResp,
    GroundingRequest,
    GroundingResponse,
    OntologyGroundReq,
    OpenDVError,
)
from opendv.models.grounding import GroundingPolicy
from opendv.models.grounding_packets import RerankPacketBundle, RerankResultBundle
from opendv.models.wire_dtos_vault import ProfileBundle

_VALID_KNOWLEDGE_SOURCES = frozenset({"auto", "fibo", "glossary"})


def format_grounding_response(resp: GroundingResponse | RerankPacketBundle) -> str:
    """Render GroundingResponse or RerankPacketBundle as clean plain text (zero ANSI)."""
    if isinstance(resp, RerankPacketBundle):
        total_cols = sum(len(b.packets) for b in resp.batches)
        return (
            f"rerank_packets batches={len(resp.batches)} packed_columns={total_cols} "
            f"request_sha256={resp.request_sha256}"
        )
    lines = [
        f"source={resp.knowledge_source_id} version={resp.knowledge_source_version} "
        f"mode={resp.mode_used}",
    ]
    if resp.tables or not resp.documents:
        rows: list[tuple[str, str, str, str]] = [
            ("Column", "Status", "Top Match", "Confidence / CI"),
        ]
        for tbl in resp.tables:
            for col in tbl.columns:
                col_label = f"{tbl.table_name}.{col.column_name}"
                if col.choices:
                    top = col.choices[0]
                    ci = top.confidence
                    match_txt = f"{top.label} ({top.suggested_predicate})"
                    ci_txt = f"{ci.point:.3f} [{ci.lower:.3f}, {ci.upper:.3f}]"
                else:
                    match_txt = col.no_match_category or "-"
                    ci_txt = f"null={col.no_match_probability:.3f}"
                rows.append((col_label, col.status, match_txt, ci_txt))

        widths = [max(len(r[i]) for r in rows) for i in range(4)]
        header = " | ".join(rows[0][i].ljust(widths[i]) for i in range(4))
        sep = "-+-".join("-" * widths[i] for i in range(4))
        lines.append(header)
        lines.append(sep)
        for row in rows[1:]:
            lines.append(" | ".join(row[i].ljust(widths[i]) for i in range(4)))
    for doc in resp.documents:
        lines.append(f"document={doc.doc_id} file={doc.filename} status={doc.readiness_status}")
        for m in doc.mentions:
            top_lbl = m.choices[0].label if m.choices else "-"
            lines.append(
                f"  mention: {m.surface_form} | {m.status} | {top_lbl} "
                f"| p{m.citation.page_number}"
            )
        for t in doc.embedded_tables:
            top_lbl = t.concept_choices[0].label if t.concept_choices else "-"
            hdr_txt = ", ".join(t.headers[:4]) or "-"
            lines.append(
                f"  table: {t.table_caption or hdr_txt} | {t.status} | {top_lbl} "
                f"| p{t.citation.page_number}"
            )
    if resp.enrichment_metrics is not None:
        em = resp.enrichment_metrics
        lines.append(
            f"enrichment_metrics docs_indexed={em.docs_indexed} "
            f"blocks_scanned={em.blocks_scanned} "
            f"blocks_returned={em.blocks_returned} "
            f"blocks_dropped_pii={em.blocks_dropped_pii} "
            f"pages_skipped_unapproved_scan={em.pages_skipped_unapproved_scan}"
        )
    return "\n".join(lines)


def format_fibo_sync_response(resp: FiboSyncResp) -> str:
    """Render FiboSyncResp as a concise plain-text summary."""
    parts: list[str] = []
    if resp.installed_pack_path:
        parts.append(
            f"installed_pack={resp.installed_pack_path} tag={resp.upstream_tag or '-'} "
            f"sha256={resp.pack_sha256 or '-'}"
        )
    elif resp.pack_sha256:
        parts.append(f"pack_sha256={resp.pack_sha256}")

    if resp.drift_report is not None:
        rep = resp.drift_report
        counts = Counter(item.tier for item in rep.items)
        parts.append(
            f"project={rep.project_id} "
            f"sha256={rep.pack_sha256_orig or 'none'}->{rep.pack_sha256_new} "
            f"items={len(rep.items)} "
            f"(deprecated_with_replacement={counts['deprecated_with_replacement']}, "
            f"removed_or_split={counts['removed_or_split']}, "
            f"pack_sha256_mismatch={counts['pack_sha256_mismatch']}) "
            f"repin_deltas_applied={rep.repin_deltas_applied}"
        )
        for item in rep.items:
            repl = f" -> {item.replacement_uri}" if item.replacement_uri else ""
            parts.append(
                f"  - [{item.tier}] {item.target_kind}:{item.target_id} "
                f"{item.old_standard_uri}{repl} ({item.detail})"
            )
    return "\n".join(parts) if parts else "fibo-sync completed."


def parse_approved_scan_pages(items: Sequence[str] | None) -> dict[str, list[int]]:
    """Parse repeatable `<doc_id_or_filename>:<p1,p2>` options into sorted unique page lists."""
    if not items:
        return {}
    approved: dict[str, list[int]] = {}
    for raw in items:
        if ":" not in raw:
            raise OpenDVError(
                f"Invalid --approved-scan-pages '{raw}'; expected '<doc_id_or_filename>:<p1,p2>'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        raw_key, raw_pages = raw.rsplit(":", 1)
        doc_key = raw_key.strip()
        if not doc_key:
            raise OpenDVError(
                f"Blank document key in --approved-scan-pages '{raw}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        parts = [p.strip() for p in raw_pages.split(",")]
        if not parts or any(not p for p in parts):
            raise OpenDVError(
                f"Invalid page list in --approved-scan-pages '{raw}'; expected positive integers.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        pages = approved.setdefault(doc_key, [])
        for part in parts:
            if not (part.isascii() and part.isdigit()):
                raise OpenDVError(
                    f"Invalid page number '{part}' in --approved-scan-pages '{raw}'; "
                    "expected positive integer.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            page = int(part)
            if page <= 0:
                raise OpenDVError(
                    f"Invalid page number '{part}' in --approved-scan-pages '{raw}'; "
                    "page numbers must be >= 1.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            if page not in pages:
                pages.append(page)
    return {k: sorted(v) for k, v in approved.items()}


def _validate_ground_flags(
    *,
    project: str | None,
    input_path: str | None,
    profile: Path | None,
    knowledge_source: str,
    fibo_pack: str | None,
    glossary: str | None,
    emit_rerank_packets: Path | None,
    rerank_results: Path | None,
    doc: list[str] | None = None,
    query_terms: list[str] | None = None,
) -> None:
    if query_terms is not None:
        if project is not None or emit_rerank_packets is not None or rerank_results is not None:
            raise OpenDVError(
                "--query-terms cannot be combined with "
                "--project, --emit-rerank-packets, or --rerank-results.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if not query_terms or any(not t.strip() for t in query_terms):
            raise OpenDVError(
                "--query-terms cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    if doc is not None:
        if project is not None:
            raise OpenDVError(
                "--doc cannot be combined with --project.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if emit_rerank_packets is not None or rerank_results is not None:
            raise OpenDVError(
                "--doc cannot be combined with --emit-rerank-packets or --rerank-results.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if not doc or any(not item.strip() for item in doc):
            raise OpenDVError(
                "--doc cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    if sum(x is not None for x in (project, input_path, profile)) > 1:
        raise OpenDVError(
            "Specify at most one of --project, --input, or --profile.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if project is None and input_path is None and profile is None and not doc:
        raise OpenDVError(
            "Specify --project, --input, --profile, or --doc.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if project is not None and not project.strip():
        raise OpenDVError(
            "--project cannot be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if emit_rerank_packets is not None and rerank_results is not None:
        raise OpenDVError(
            "--emit-rerank-packets and --rerank-results are mutually exclusive.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if project is not None and (emit_rerank_packets is not None or rerank_results is not None):
        raise OpenDVError(
            "--emit-rerank-packets and --rerank-results cannot be used with --project.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if knowledge_source not in _VALID_KNOWLEDGE_SOURCES:
        raise OpenDVError(
            f"Invalid --knowledge-source '{knowledge_source}'; expected auto, fibo, or glossary.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if fibo_pack is not None and glossary is not None:
        raise OpenDVError(
            "Specify at most one of --fibo-pack or --glossary.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if knowledge_source == "fibo" and glossary is not None:
        raise OpenDVError(
            "--glossary cannot be used when --knowledge-source is 'fibo'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if knowledge_source == "glossary" and project is None and glossary is None:
        raise OpenDVError(
            "--glossary is required with --knowledge-source glossary when --project is omitted.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )


def _write_ground_file(path: Path, model: Any) -> None:
    from opendv.service.os_platform import atomic_write_text

    atomic_write_text(Path(path).resolve(), model.model_dump_json(indent=2) + "\n")


def ontology_ground(
    ctx: typer.Context,
    project: Annotated[
        str | None,
        typer.Option(
            "--project",
            help="Project identifier (mutually exclusive with --input and --profile).",
        ),
    ] = None,
    input_path: Annotated[
        str | None,
        typer.Option(
            "--input",
            help="Path to GroundingRequest JSON (mutually exclusive with --project/--profile).",
        ),
    ] = None,
    profile: Annotated[
        Path | None,
        typer.Option(
            "--profile",
            help="Path to ProfileBundle JSON (Mode-1 stateless; exclusive of --project/--input).",
        ),
    ] = None,
    knowledge_source: Annotated[
        str | None,
        typer.Option(
            "--knowledge-source",
            help=(
                "Knowledge source: auto, fibo, or glossary "
                "(inferred as glossary when --glossary is set)."
            ),
        ),
    ] = None,
    fibo_pack: Annotated[
        str | None,
        typer.Option("--fibo-pack", help="Path to custom FIBO Pack v2 JSON file."),
    ] = None,
    glossary: Annotated[
        str | None,
        typer.Option(
            "--glossary",
            help="Path to pinned YAML glossary file.",
        ),
    ] = None,
    mode: Annotated[
        str | None,
        typer.Option("--mode", help="Execution mode: agentic or deterministic_only."),
    ] = None,
    skip_reason: Annotated[
        str | None,
        typer.Option("--skip-reason", help="Required rationale when --mode deterministic_only."),
    ] = None,
    doc: Annotated[
        list[str] | None,
        typer.Option(
            "--doc",
            help="Repeatable local document path (.pdf, .docx, .md, .txt) for document grounding.",
        ),
    ] = None,
    approved_scan_pages: Annotated[
        list[str] | None,
        typer.Option(
            "--approved-scan-pages",
            help="Repeatable approved scanned pages '<doc_id_or_filename>:<p1,p2>'.",
        ),
    ] = None,
    emit_rerank_packets: Annotated[
        Path | None,
        typer.Option(
            "--emit-rerank-packets",
            help="Emit packed MultiTableRerankBatch JSON and exit without LLM calls.",
        ),
    ] = None,
    rerank_results: Annotated[
        Path | None,
        typer.Option(
            "--rerank-results",
            help="Finalize Mode-1 grounding from RerankResultBundle JSON.",
        ),
    ] = None,
    query_terms: Annotated[
        list[str] | None,
        typer.Option(
            "--query-terms",
            help="Repeatable Mode-1 search terms appended to document retrieval anchors.",
        ),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Write GroundingResponse JSON to file."),
    ] = None,
) -> None:
    """Ground table columns or unstructured documents against FIBO Pack v2 or a YAML glossary."""
    eff_ks = (
        knowledge_source
        if knowledge_source is not None
        else ("glossary" if glossary is not None and fibo_pack is None else "auto")
    )
    use_stateless = (
        profile is not None or emit_rerank_packets is not None or rerank_results is not None
    )
    if use_stateless:

        def _run_stateless(opts: CliGlobalOptions) -> Any:
            from opendv.service.workflows.ontology_stateless import ground_stateless

            _validate_ground_flags(
                project=project,
                input_path=input_path,
                profile=profile,
                knowledge_source=eff_ks,
                fibo_pack=fibo_pack,
                glossary=glossary,
                emit_rerank_packets=emit_rerank_packets,
                rerank_results=rerank_results,
                doc=doc,
                query_terms=query_terms,
            )
            parsed_approved = parse_approved_scan_pages(approved_scan_pages)
            if opts.api_url:
                raise OpenDVError(
                    "Mode-1 `--profile`, `--emit-rerank-packets`, and `--rerank-results` "
                    "are local-only and do not support --api-url / OPENDV_API_URL.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            policy: GroundingPolicy | None = None
            if mode is not None or skip_reason is not None:
                policy = GroundingPolicy(
                    mode=mode or "agentic",  # type: ignore[arg-type]
                    skip_reason=skip_reason,
                )
            elif (
                profile is not None
                and emit_rerank_packets is None
                and rerank_results is None
            ):
                policy = GroundingPolicy(
                    mode="deterministic_only",
                    skip_reason="mode1_stateless_cli",
                )
            target_obj: ProfileBundle | GroundingRequest
            if profile is not None:
                target_obj = ProfileBundle.model_validate_json(
                    read_text_arg(str(profile), label="--profile")
                )
            else:
                assert input_path is not None
                target_obj = GroundingRequest.model_validate_json(
                    read_text_arg(input_path, label="--input")
                )
            rerank_bundle: RerankResultBundle | None = None
            if rerank_results is not None:
                rerank_bundle = RerankResultBundle.model_validate_json(
                    read_text_arg(str(rerank_results), label="--rerank-results")
                )
            glossary_bytes = (
                read_text_arg(glossary, label="--glossary").encode("utf-8")
                if glossary is not None
                else None
            )
            res = asyncio.run(
                ground_stateless(
                    target_obj,
                    knowledge_source=cast(Literal["auto", "fibo", "glossary"], eff_ks),
                    glossary_bytes=glossary_bytes,
                    fibo_pack_path=Path(fibo_pack) if fibo_pack is not None else None,
                    policy=policy,
                    emit_rerank_packets=emit_rerank_packets is not None,
                    rerank_results=rerank_bundle,
                    doc_paths=list(doc or ()),
                    approved_scan_pages=parsed_approved,
                    extra_query_terms=list(query_terms or ()),
                )
            )
            if emit_rerank_packets is not None and isinstance(res, RerankPacketBundle):
                _write_ground_file(emit_rerank_packets, res)
            if out is not None and isinstance(res, GroundingResponse):
                _write_ground_file(out, res)
            return res

        _run_stateless_action(ctx, _run_stateless, plain_formatter=format_grounding_response)
        return

    def _run(client: CliClient) -> Any:
        _validate_ground_flags(
            project=project,
            input_path=input_path,
            profile=profile,
            knowledge_source=eff_ks,
            fibo_pack=fibo_pack,
            glossary=glossary,
            emit_rerank_packets=emit_rerank_packets,
            rerank_results=rerank_results,
            doc=doc,
            query_terms=query_terms,
        )
        parsed_approved = parse_approved_scan_pages(approved_scan_pages)
        ground_req: GroundingRequest | None = None
        if input_path is not None:
            raw_json = read_text_arg(input_path, label="--input")
            ground_req = GroundingRequest.model_validate_json(raw_json)

        policy: GroundingPolicy | None = None
        if mode is not None or skip_reason is not None:
            policy = GroundingPolicy(
                mode=mode or "agentic",  # type: ignore[arg-type]
                skip_reason=skip_reason,
            )

        req_kwargs: dict[str, Any] = {
            "request": ground_req,
            "doc_paths": list(doc or ()),
            "project_id": project,
            "fibo_pack": fibo_pack,
            "glossary_path": glossary,
            "policy": policy,
            "approved_scan_pages": parsed_approved,
        }
        if knowledge_source is not None:
            req_kwargs["knowledge_source"] = knowledge_source
        elif glossary is not None and fibo_pack is None:
            req_kwargs["knowledge_source"] = "glossary"
        req = OntologyGroundReq(**req_kwargs)
        res = client.ground_ontology(req)
        if out is not None:
            _write_ground_file(out, res)
        return res

    run_cli_action(ctx, _run, plain_formatter=format_grounding_response)


def ontology_fibo_sync(
    ctx: typer.Context,
    pack_file: Annotated[
        str | None,
        typer.Option("--pack-file", help="Path to Pack v2 JSON file to verify and install."),
    ] = None,
    tag: Annotated[
        str | None,
        typer.Option(
            "--tag", help="Optional pack tag label for install or --check-project."
        ),
    ] = None,
    check_project: Annotated[
        str | None,
        typer.Option("--check-project", help="Audit committed FIBO mappings in project_id."),
    ] = None,
    apply_repin: Annotated[
        bool,
        typer.Option(
            "--apply-repin",
            help="Apply non-breaking replacement repins (requires --check-project).",
        ),
    ] = False,
) -> None:
    """Install/verify a FIBO Pack v2 file locally and audit/repin project drift."""

    def _run(client: CliClient) -> Any:
        if client.is_remote:
            raise OpenDVError(
                "`opendv ontology fibo-sync` is local-only and does not support "
                "--api-url / OPENDV_API_URL.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if pack_file is not None and not pack_file.strip():
            raise OpenDVError(
                "--pack-file cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if check_project is not None and not check_project.strip():
            raise OpenDVError(
                "--check-project cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if not pack_file and not check_project:
            raise OpenDVError(
                "Specify at least one of --pack-file or --check-project.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if apply_repin and not check_project:
            raise OpenDVError(
                "--apply-repin requires --check-project.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return client.fibo_sync(
            FiboSyncReq(
                pack_file=pack_file,
                tag=tag,
                check_project_id=check_project,
                apply_repin=apply_repin,
            )
        )

    run_cli_action(ctx, _run, plain_formatter=format_fibo_sync_response)


__all__ = [
    "format_fibo_sync_response",
    "format_grounding_response",
    "ontology_fibo_sync",
    "ontology_ground",
    "parse_approved_scan_pages",
]
