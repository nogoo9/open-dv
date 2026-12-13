"""Layer-4 workflow helpers for loading SQL/JSONL query logs and enriching SourceProfiles."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.sources import SourceProfile
from opendv.storage.query_log_miner import QueryLogMineResult, apply_query_log_hints

_JSONL_SQL_KEYS = ("sql", "query", "query_text", "statement")


def _parse_jsonl_entries(text: str, path: Path) -> list[str]:
    entries: list[str] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise OpenDVError(
                f"Invalid JSONL entry at {path}:{line_no}: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        if isinstance(obj, str):
            if obj.strip():
                entries.append(obj)
        elif isinstance(obj, dict):
            sql_val = next(
                (
                    val
                    for key in _JSONL_SQL_KEYS
                    if isinstance((val := obj.get(key)), str) and val.strip()
                ),
                None,
            )
            if sql_val is not None:
                entries.append(sql_val)
        else:
            raise OpenDVError(
                f"Unsupported JSONL value at {path}:{line_no}: expected object or string",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    return entries


def load_query_log_entries(paths: Sequence[str | Path]) -> list[str]:
    """Load read-only SQL query strings from `.sql` or `.jsonl` query-log files."""
    entries: list[str] = []
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_file():
            raise OpenDVError(
                f"Query log file not found: {path}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError) as exc:
            raise OpenDVError(
                f"Failed to decode UTF-8 query log file '{path}': {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        if path.suffix.lower() in {".jsonl", ".ndjson"}:
            entries.extend(_parse_jsonl_entries(text, path))
        elif text.strip():
            entries.append(text)
    return entries


def enrich_source_with_query_logs(
    profile: SourceProfile,
    query_logs: Sequence[str] | str | Sequence[Path],
    *,
    catalog_bundle: CatalogDescriptionBundle | None = None,
    dialect: str | None = None,
) -> tuple[SourceProfile, CatalogDescriptionBundle | None, QueryLogMineResult]:
    """Enrich a SourceProfile and optional CatalogDescriptionBundle from SQL query logs."""
    sql_inputs: Sequence[str] | str
    if isinstance(query_logs, str):
        sql_inputs = query_logs
    elif query_logs and all(isinstance(item, Path) for item in query_logs):
        sql_inputs = load_query_log_entries(query_logs)
    else:
        sql_inputs = [str(item) for item in query_logs]
    return apply_query_log_hints(
        profile,
        sql_inputs,
        catalog_bundle=catalog_bundle,
        dialect=dialect,
    )


__all__ = [
    "enrich_source_with_query_logs",
    "load_query_log_entries",
]
