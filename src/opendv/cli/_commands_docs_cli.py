"""Stateless Mode-1 CLI commands for `opendv ontology docs {sections, search, read}`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import typer

from opendv.cli._commands_grounding import parse_approved_scan_pages
from opendv.cli._output import CliGlobalOptions
from opendv.cli.commands_model import _run_stateless_action
from opendv.models import ErrorCode, OpenDVError
from opendv.models.enrichment import DocumentBrowseResp

docs_app = typer.Typer(
    name="docs",
    help="Statelessly list sections, search blocks, and read sections in local documents.",
    no_args_is_help=True,
)


def _parse_docs_scan_pages(items: list[str] | None) -> dict[str, list[int]] | list[int] | None:
    if not items:
        return None
    if all(":" not in raw for raw in items):
        pages: list[int] = []
        for raw in items:
            for part in raw.split(","):
                tok = part.strip()
                if not tok or not (tok.isascii() and tok.isdigit()) or int(tok) <= 0:
                    raise OpenDVError(
                        f"Invalid page number '{part}' in --approved-scan-pages '{raw}'.",
                        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    )
                if int(tok) not in pages:
                    pages.append(int(tok))
        return sorted(pages)
    if any(":" not in raw for raw in items):
        raise OpenDVError(
            "Do not mix bare page numbers and '<doc_id>:<pages>' entries in --approved-scan-pages.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return parse_approved_scan_pages(items)


def _format_browse_resp(resp: DocumentBrowseResp) -> str:
    lines = [
        f"action={resp.action} doc_ids={','.join(resp.doc_ids)} "
        f"readiness={resp.readiness_status} truncated={resp.truncated} "
        f"next_cursor={resp.next_cursor or '-'}"
    ]
    for sec in resp.sections:
        lines.append(
            f"  section={sec.section_key} p{sec.page_start}-{sec.page_end} "
            f"blocks={sec.block_count} title={sec.title}"
        )
    for hit in resp.hits:
        lines.append(
            f"  [{hit.doc_id}:p{hit.page_number}:{hit.block_id}] score={hit.score:.3f} "
            f"{hit.text_sanitized[:160]}"
        )
    return "\n".join(lines)


def _check_local_only(opts: CliGlobalOptions) -> None:
    if opts.api_url:
        raise OpenDVError(
            "`opendv ontology docs` is local-only and does not support "
            "--api-url / OPENDV_API_URL.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )


def _resolve_approved(items: list[str] | None) -> dict[str, list[int]] | Sequence[int] | None:
    return _parse_docs_scan_pages(items)


@docs_app.command("sections")
def docs_sections(
    ctx: typer.Context,
    doc: Annotated[
        Path | None,
        typer.Option("--doc", help="Local document path (.pdf, .docx, .md, .txt)."),
    ] = None,
    ir: Annotated[
        Path | None,
        typer.Option("--ir", help="Cached ParsedDocumentIR JSON from `opendv parse extract`."),
    ] = None,
    approved_scan_pages: Annotated[
        list[str] | None,
        typer.Option(
            "--approved-scan-pages",
            help="Approved scanned pages ('<p1,p2>' or '<doc>:<p1,p2>').",
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Maximum number of sections to return."),
    ] = 25,
    cursor: Annotated[
        str | None,
        typer.Option("--cursor", help="Zero-based offset cursor string (e.g., '0', '25')."),
    ] = None,
) -> None:
    """List PII-safe document sections from a local file or ParsedDocumentIR JSON."""

    def _run(opts: CliGlobalOptions) -> Any:
        _check_local_only(opts)
        from opendv.service.workflows.ontology_stateless import browse_docs_stateless

        return browse_docs_stateless(
            action="sections",
            doc_path=doc,
            ir_path=ir,
            approved_scan_pages=_resolve_approved(approved_scan_pages),
            limit=limit,
            cursor=cursor,
        )

    _run_stateless_action(ctx, _run, plain_formatter=_format_browse_resp)


@docs_app.command("search")
def docs_search(
    ctx: typer.Context,
    query: Annotated[
        str,
        typer.Option("--query", help="Plain-English search query across document blocks."),
    ],
    doc: Annotated[
        Path | None,
        typer.Option("--doc", help="Local document path (.pdf, .docx, .md, .txt)."),
    ] = None,
    ir: Annotated[
        Path | None,
        typer.Option("--ir", help="Cached ParsedDocumentIR JSON from `opendv parse extract`."),
    ] = None,
    approved_scan_pages: Annotated[
        list[str] | None,
        typer.Option(
            "--approved-scan-pages",
            help="Approved scanned pages ('<p1,p2>' or '<doc>:<p1,p2>').",
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Maximum number of matching blocks to return."),
    ] = 8,
    cursor: Annotated[
        str | None,
        typer.Option("--cursor", help="Zero-based offset cursor string (e.g., '0', '8')."),
    ] = None,
) -> None:
    """Search sanitized document blocks locally with Gate V4 span provenance."""

    def _run(opts: CliGlobalOptions) -> Any:
        _check_local_only(opts)
        from opendv.service.workflows.ontology_stateless import browse_docs_stateless

        return browse_docs_stateless(
            action="search",
            doc_path=doc,
            ir_path=ir,
            approved_scan_pages=_resolve_approved(approved_scan_pages),
            query=query,
            limit=limit,
            cursor=cursor,
        )

    _run_stateless_action(ctx, _run, plain_formatter=_format_browse_resp)


@docs_app.command("read")
def docs_read(
    ctx: typer.Context,
    section: Annotated[
        str,
        typer.Option("--section", help="Section key returned by `opendv ontology docs sections`."),
    ],
    doc: Annotated[
        Path | None,
        typer.Option("--doc", help="Local document path (.pdf, .docx, .md, .txt)."),
    ] = None,
    ir: Annotated[
        Path | None,
        typer.Option("--ir", help="Cached ParsedDocumentIR JSON from `opendv parse extract`."),
    ] = None,
    approved_scan_pages: Annotated[
        list[str] | None,
        typer.Option(
            "--approved-scan-pages",
            help="Approved scanned pages ('<p1,p2>' or '<doc>:<p1,p2>').",
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Maximum number of section blocks to return."),
    ] = 16,
    cursor: Annotated[
        str | None,
        typer.Option("--cursor", help="Zero-based offset cursor string (e.g., '0', '16')."),
    ] = None,
) -> None:
    """Read bounded PII-safe blocks from a document section with Gate V4 citations."""

    def _run(opts: CliGlobalOptions) -> Any:
        _check_local_only(opts)
        from opendv.service.workflows.ontology_stateless import browse_docs_stateless

        return browse_docs_stateless(
            action="read",
            doc_path=doc,
            ir_path=ir,
            approved_scan_pages=_resolve_approved(approved_scan_pages),
            section_key=section,
            limit=limit,
            cursor=cursor,
        )

    _run_stateless_action(ctx, _run, plain_formatter=_format_browse_resp)


__all__ = ["docs_app", "docs_read", "docs_search", "docs_sections"]
