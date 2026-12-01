"""Unstructured document candidate-path resolution & profiling for modeling_stateless."""

from __future__ import annotations

import os
import re
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from opendv.models.sources import DocumentMap
from opendv.service.parsing_svc import ParsingService, resolve_local_source_blob
from opendv.service.workflows._modeling_stateless_helpers import make_stateless_source_id

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_URI_WIN_DRIVE_RE = re.compile(r"^/?[A-Za-z]:[\\/]")


def _unresolved_doc_candidate_path(uri_str: str, ws_path: Path | None) -> Path | None:
    """Derive an unresolved local Path for plain paths or file:// URIs; None on bad/unsafe URIs."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in uri_str):
        return None
    raw = uri_str.strip()
    if not raw or "::" in raw:
        return None
    is_win_drive = bool(_WIN_DRIVE_RE.match(raw))
    if not is_win_drive and raw.startswith(("\\\\", "//")):
        return None
    if not is_win_drive and "://" in raw:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme.lower() != "file" or parsed.netloc:
            return None
        unquoted = urllib.parse.unquote(parsed.path)
        if not unquoted.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in unquoted):
            return None
        drive_m = _URI_WIN_DRIVE_RE.match(unquoted)
        rem = unquoted[drive_m.end() :] if drive_m else unquoted
        if ":" in rem or "|" in rem:
            return None
        try:
            decoded = urllib.request.url2pathname(unquoted)
        except (OSError, ValueError):
            return None
        if not _WIN_DRIVE_RE.match(decoded) and decoded.startswith(("\\\\", "//")):
            return None
        cand = Path(decoded)
    else:
        rem = raw[2:] if is_win_drive else raw
        if ":" in rem or "|" in rem:
            return None
        cand = Path(raw)
    if ".." in cand.parts:
        return None
    if not cand.is_absolute():
        cand = (ws_path if ws_path is not None else Path.cwd()) / cand
    return cand


def profile_stateless_doc_source(
    *,
    uri_str: str,
    explicit_source_id: str | None,
    idx: int,
    used_ids: set[str],
    workspace_root: Path | str | None,
    allowed_roots: Sequence[Path | str] | None,
    parsing_service: ParsingService | None,
) -> DocumentMap:
    """Profile one unstructured document entry into a DocumentMap for ProfileBundle."""
    ws_path = Path(workspace_root) if workspace_root is not None else None
    if parsing_service is not None:
        cand_opt = _unresolved_doc_candidate_path(uri_str, ws_path)
        doc_src: Path | str = (
            cand_opt
            if ws_path is not None and cand_opt is not None and "://" not in uri_str
            else uri_str
        )
        id_hint = os.fspath(cand_opt) if cand_opt is not None else uri_str
        sid = make_stateless_source_id(explicit_source_id, id_hint, idx, used_ids)
        dmap, _ = parsing_service.build_document_map(
            doc_src, doc_id=sid, filename=Path(id_hint).name or "document"
        )
        return dmap

    eff_roots: Sequence[Path | str] | None = allowed_roots
    if eff_roots is None and not os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip():
        cand_opt = _unresolved_doc_candidate_path(uri_str, ws_path)
        if cand_opt is not None:
            eff_roots = [Path(os.path.realpath(str(cand_opt.parent)))]
    blob = resolve_local_source_blob(
        uri_str, workspace_root=ws_path, allowed_roots=eff_roots
    )
    doc_svc = ParsingService(workspace_root=ws_path, allowed_roots=eff_roots)
    sid = make_stateless_source_id(explicit_source_id, str(blob.path), idx, used_ids)
    dmap, _ = doc_svc.build_document_map(blob, doc_id=sid, filename=blob.path.name)
    return dmap


__all__ = ["_unresolved_doc_candidate_path", "profile_stateless_doc_source"]
