"""Stateless Layer-4 browsing helpers for local Mode-1 `opendv ontology docs` CLI."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from opendv.grounding.unstructured import (
    DocumentBlockIndex,
    list_index_sections,
    read_index_section,
    search_index_blocks,
)
from opendv.models.document_ir import ParsedDocumentIR
from opendv.models.enrichment import DocumentBrowseResp
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.service.workflows.grounding_stateless import _resolve_and_parse_doc

_MAX_IR_BYTES = 64 * 1024 * 1024


def _resolve_approved_for_doc(
    approved_scan_pages: Mapping[str, Collection[int]] | Sequence[int] | None,
    *,
    keys: Sequence[str],
) -> tuple[int, ...]:
    if approved_scan_pages is None:
        return ()
    if isinstance(approved_scan_pages, Mapping):
        pages: set[int] = set()
        for k in keys:
            pages.update(int(p) for p in approved_scan_pages.get(k, ()))
        return tuple(sorted(pages))
    return tuple(sorted({int(p) for p in approved_scan_pages}))


def browse_docs_stateless(
    *,
    action: Literal["sections", "search", "read"],
    doc_path: Path | None = None,
    ir_path: Path | None = None,
    approved_scan_pages: Mapping[str, Collection[int]] | Sequence[int] | None = None,
    query: str | None = None,
    section_key: str | None = None,
    limit: int = 8,
    cursor: str | None = None,
) -> DocumentBrowseResp:
    """List sections, search blocks, or read a section on one local doc or ParsedDocumentIR JSON."""
    if (doc_path is None) == (ir_path is None):
        raise OpenDVError(
            "Specify exactly one of --doc or --ir.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if limit < 1:
        raise OpenDVError(
            f"--limit must be >= 1, got {limit}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    if doc_path is not None:
        if not doc_path.is_file():
            raise OpenDVError(
                f"Document file not found: {doc_path}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        app_map: Mapping[str, Collection[int]] | None = (
            approved_scan_pages
            if isinstance(approved_scan_pages, Mapping)
            else (
                {str(doc_path): list(approved_scan_pages)}
                if approved_scan_pages is not None
                else None
            )
        )
        doc_id, fname, _sha, ir, approved, _ = _resolve_and_parse_doc(
            0, doc_path, app_map
        )
        approved_tuple = tuple(sorted(set(approved)))
    else:
        assert ir_path is not None
        if not ir_path.is_file():
            raise OpenDVError(
                f"ParsedDocumentIR file not found: {ir_path}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        raw_bytes = ir_path.read_bytes()
        if len(raw_bytes) > _MAX_IR_BYTES:
            raise OpenDVError(
                f"ParsedDocumentIR file exceeds {_MAX_IR_BYTES} bytes.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        try:
            ir = ParsedDocumentIR.model_validate_json(raw_bytes)
        except (ValidationError, ValueError) as exc:
            raise OpenDVError(
                f"Invalid ParsedDocumentIR JSON in '{ir_path}': {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        doc_id = f"doc-{ir.provenance.binary_sha256[:12]}"
        fname = Path(ir.provenance.source_uri_sanitized or ir_path.name).name or ir_path.name
        approved_tuple = _resolve_approved_for_doc(
            approved_scan_pages,
            keys=(doc_id, fname, str(ir_path)),
        )

    idx = DocumentBlockIndex.build(
        [(doc_id, fname, ir)],
        approved_scan_pages={doc_id: approved_tuple},
    )
    if action == "sections":
        return list_index_sections(idx, doc_ids=[doc_id], limit=limit, cursor=cursor)
    if action == "search":
        if not query or not query.strip():
            raise OpenDVError(
                "--query is required and cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return search_index_blocks(
            idx, query.strip(), doc_ids=[doc_id], limit=limit, cursor=cursor
        )
    if action == "read":
        if not section_key or not section_key.strip():
            raise OpenDVError(
                "--section is required and cannot be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return read_index_section(
            idx, section_key.strip(), doc_ids=[doc_id], limit=limit, cursor=cursor
        )
    raise OpenDVError(
        f"Unsupported docs browse action '{action}'.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


__all__ = ["browse_docs_stateless"]
