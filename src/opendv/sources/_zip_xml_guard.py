"""Hardened ZIP, XML, UTF-16 XXE, and worksheet dimension guard for XLSX workbooks."""

from __future__ import annotations

import io
import re
import stat
import unicodedata

# nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
import xml.etree.ElementTree as ET
import zipfile
import zlib
from importlib import import_module
from pathlib import Path
from typing import Any, Final

from opendv.models.errors import ErrorCode, OpenDVError

MAX_XLSX_ARCHIVE_BYTES: Final[int] = 10 * 1024 * 1024
MAX_XLSX_XML_BYTES: Final[int] = 64 * 1024 * 1024
MAX_XLSX_COMPRESSION_RATIO: Final[float] = 100.0
MIN_RATIO_CHECK_BYTES: Final[int] = 64 * 1024
MAX_XLSX_CELLS: Final[int] = 50_000
MAX_XLSX_GRID_CELLS: Final[int] = 250_000
MAX_XLSX_ENTRIES: Final[int] = 2048
XLSX_STREAM_CHUNK: Final[int] = 64 * 1024
_NTFS_REPARSE_FLAG: Final[int] = 0x0400

_XML_ATTRS_RE_PART: Final[str] = r"""(?:[^<>"']|"[^<"]*"|'[^<']*')*"""
_XML_NS_PREFIX: Final[str] = r"(?:[A-Za-z_][\w.-]*:)?"
_XXE_RE: Final[re.Pattern[str]] = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SHEET_HINT_RE: Final[re.Pattern[str]] = re.compile(
    rf"<{_XML_NS_PREFIX}(?:worksheet|dimension|sheetdata|mergecells?|c)(?=[\s/>])",
    re.IGNORECASE,
)
_DIMENSION_REF_RE: Final[re.Pattern[str]] = re.compile(
    rf"""<{_XML_NS_PREFIX}dimension\b{_XML_ATTRS_RE_PART}\bref\s*=\s*['"]([^'"]+)['"]""",
    re.IGNORECASE,
)
_CELL_TAG_RE: Final[re.Pattern[str]] = re.compile(rf"<{_XML_NS_PREFIX}c(?:\s|>|/)", re.IGNORECASE)
_CELL_COORD_RE: Final[re.Pattern[str]] = re.compile(
    rf"""<{_XML_NS_PREFIX}c\b{_XML_ATTRS_RE_PART}\br\s*=\s*['"]\$?([A-Za-z]{{1,4}})\$?(\d+)['"]""",
    re.IGNORECASE,
)
_MERGE_CELL_REF_RE: Final[re.Pattern[str]] = re.compile(
    rf"""<{_XML_NS_PREFIX}mergeCell\b{_XML_ATTRS_RE_PART}\bref\s*=\s*['"]([^'"]+)['"]""",
    re.IGNORECASE,
)
_CELL_REF_RE: Final[re.Pattern[str]] = re.compile(r"^\$?([A-Za-z]{1,4})\$?(\d+)$")
_DRIVE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _parse_dimension_cells(ref_expr: str) -> int:
    cleaned = ref_expr.strip()
    if not cleaned:
        return 0
    parts = cleaned.split(":", 1)
    start_m = _CELL_REF_RE.fullmatch(parts[0].strip())
    if not start_m:
        return 0
    c1, r1 = _col_letters_to_index(start_m.group(1)), int(start_m.group(2))
    if len(parts) == 1:
        return 1
    end_m = _CELL_REF_RE.fullmatch(parts[1].strip())
    if not end_m:
        return 0
    c2, r2 = _col_letters_to_index(end_m.group(1)), int(end_m.group(2))
    if c2 < c1 or r2 < r1:
        return 0
    return (c2 - c1 + 1) * (r2 - r1 + 1)


def _check_member_safety(info: zipfile.ZipInfo, seen_keys: set[str], archive_name: str) -> None:
    member = info.filename
    orig = getattr(info, "orig_filename", member) or member
    bad_ctrl = any(ord(c) < 32 or ord(c) == 127 for c in member) or any(
        ord(c) < 32 or ord(c) == 127 for c in orig
    )
    if (
        not member
        or orig != member
        or "\\" in member
        or ":" in member
        or bad_ctrl
        or member.startswith("/")
        or _DRIVE_RE.match(member)
    ):
        raise OpenDVError(
            f"Unsafe archive entry path '{member}' in '{archive_name}'",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    unix_mode = (info.external_attr >> 16) & 0xFFFF
    if (info.external_attr & _NTFS_REPARSE_FLAG) or stat.S_ISLNK(unix_mode):
        raise OpenDVError(
            f"Symlink or reparse archive entry '{member}' rejected in '{archive_name}'",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    segments = [seg for seg in member.split("/") if seg] if info.is_dir() else member.split("/")
    if not segments or any(seg in ("", ".", "..") for seg in segments):
        raise OpenDVError(
            f"Path traversal entry '{member}' rejected in '{archive_name}'",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    norm_key = unicodedata.normalize("NFC", "/".join(segments)).casefold()
    if not info.is_dir():
        if norm_key in seen_keys:
            raise OpenDVError(
                f"Duplicate normalized entry '{member}' in '{archive_name}'",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )
        seen_keys.add(norm_key)


def _decode_xml_views(payload: bytes) -> list[str]:
    views: list[str] = []
    encodings = ["utf-8"]
    if payload.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in payload[:128]:
        encodings.extend(["utf-16", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
    for enc in encodings:
        try:
            views.append(payload.decode(enc, errors="ignore"))
        except LookupError:
            continue
    if b"\x00" in payload:
        views.append(payload.replace(b"\x00", b"").decode("latin-1", errors="ignore"))
    return views


def _scan_sheet_xml_stream(member: str, payload: bytes) -> None:
    parent_stack: list[str] = []
    row_child_cells = 0
    max_r = 0
    max_c = 0
    total_merge_cells = 0
    try:
        for event, elem in ET.iterparse(io.BytesIO(payload), events=("start", "end")):
            if event == "start":
                local = elem.tag.rsplit("}", 1)[-1].lower()
                if parent_stack and parent_stack[-1] == "row":
                    row_child_cells += 1
                    if row_child_cells > MAX_XLSX_CELLS:
                        raise OpenDVError(
                            f"Worksheet '{member}' row child count ({row_child_cells}) "
                            f"exceeds limit {MAX_XLSX_CELLS}",
                            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                        )
                    r_attr = elem.attrib.get("r")
                    if r_attr is not None:
                        coord_m = _CELL_REF_RE.fullmatch(r_attr.strip())
                        if coord_m:
                            c_idx = _col_letters_to_index(coord_m.group(1))
                            r_idx = int(coord_m.group(2))
                            max_c = max(max_c, c_idx)
                            max_r = max(max_r, r_idx)
                            if max_r > 0 and max_c > 0 and (max_r * max_c) > MAX_XLSX_GRID_CELLS:
                                raise OpenDVError(
                                    f"Worksheet '{member}' sparse grid bounds "
                                    f"({max_r}x{max_c}={max_r * max_c}) "
                                    f"exceed limit {MAX_XLSX_GRID_CELLS}",
                                    error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                                )
                elif local == "dimension":
                    ref_attr = elem.attrib.get("ref")
                    if ref_attr is not None:
                        dim_cells = _parse_dimension_cells(ref_attr)
                        if dim_cells > MAX_XLSX_CELLS:
                            raise OpenDVError(
                                f"Worksheet '{member}' dimension '{ref_attr}' ({dim_cells} cells) "
                                f"exceeds limit {MAX_XLSX_CELLS}",
                                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                            )
                elif local == "mergecell":
                    ref_attr = elem.attrib.get("ref")
                    if ref_attr is not None:
                        merge_cells = _parse_dimension_cells(ref_attr)
                        total_merge_cells += merge_cells
                        if (
                            merge_cells > MAX_XLSX_GRID_CELLS
                            or total_merge_cells > MAX_XLSX_GRID_CELLS
                        ):
                            raise OpenDVError(
                                f"Worksheet '{member}' mergeCell '{ref_attr}' "
                                f"({merge_cells} cells) exceeds limit {MAX_XLSX_GRID_CELLS}",
                                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                            )
                parent_stack.append(local)
            else:
                if parent_stack:
                    parent_stack.pop()
                elem.clear()
    except (ET.ParseError, ValueError):
        return


def _scan_xml_member(member: str, payload: bytes, archive_name: str) -> None:
    low_name = member.lower()
    stripped = payload.lstrip(b"\xef\xbb\xbf\xff\xfe\x00 \t\r\n")
    is_xml = low_name.endswith((".xml", ".rels", ".vml")) or stripped.startswith(b"<")
    if not is_xml:
        return

    views = _decode_xml_views(payload)
    for text in views:
        if _XXE_RE.search(text):
            raise OpenDVError(
                f"Forbidden XML DOCTYPE/ENTITY declaration in '{member}' ({archive_name})",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )

    is_sheet = low_name.startswith("xl/worksheets/") or any(
        _SHEET_HINT_RE.search(text) for text in views
    )
    if not is_sheet:
        return

    for text in views:
        for dim_match in _DIMENSION_REF_RE.finditer(text):
            dim_cells = _parse_dimension_cells(dim_match.group(1))
            if dim_cells > MAX_XLSX_CELLS:
                raise OpenDVError(
                    f"Worksheet '{member}' dimension '{dim_match.group(1)}' ({dim_cells} cells) "
                    f"exceeds limit {MAX_XLSX_CELLS}",
                    error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )

        cell_count = len(_CELL_TAG_RE.findall(text))
        if cell_count > MAX_XLSX_CELLS:
            raise OpenDVError(
                f"Worksheet '{member}' cell count ({cell_count}) exceeds limit {MAX_XLSX_CELLS}",
                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )

        max_r = 0
        max_c = 0
        for coord_m in _CELL_COORD_RE.finditer(text):
            c_idx = _col_letters_to_index(coord_m.group(1))
            r_idx = int(coord_m.group(2))
            if c_idx > max_c:
                max_c = c_idx
            if r_idx > max_r:
                max_r = r_idx
        if max_r > 0 and max_c > 0 and (max_r * max_c) > MAX_XLSX_GRID_CELLS:
            raise OpenDVError(
                f"Worksheet '{member}' sparse grid bounds ({max_r}x{max_c}={max_r * max_c}) "
                f"exceed limit {MAX_XLSX_GRID_CELLS}",
                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )

        total_merge_cells = 0
        for merge_m in _MERGE_CELL_REF_RE.finditer(text):
            merge_cells = _parse_dimension_cells(merge_m.group(1))
            total_merge_cells += merge_cells
            if merge_cells > MAX_XLSX_GRID_CELLS or total_merge_cells > MAX_XLSX_GRID_CELLS:
                raise OpenDVError(
                    f"Worksheet '{member}' mergeCell '{merge_m.group(1)}' ({merge_cells} cells) "
                    f"exceeds limit {MAX_XLSX_GRID_CELLS}",
                    error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )

    _scan_sheet_xml_stream(member, payload)


def validate_xlsx_source(source: Path | bytes, *, filename: str = "workbook.xlsx") -> bytes:
    """Validate an XLSX file or bytes against size, zip-bomb, traversal, XXE, & cell limits."""
    if isinstance(source, Path):
        archive_name = source.name or filename
        try:
            file_size = source.stat().st_size
        except OSError as err:
            raise OpenDVError(
                f"Cannot stat Excel file '{archive_name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err
        if file_size > MAX_XLSX_ARCHIVE_BYTES:
            raise OpenDVError(
                f"Excel workbook '{archive_name}' ({file_size} bytes) exceeds "
                f"{MAX_XLSX_ARCHIVE_BYTES} bytes",
                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        raw_bytes = source.read_bytes()
    else:
        archive_name = filename
        raw_bytes = bytes(source)
        if len(raw_bytes) > MAX_XLSX_ARCHIVE_BYTES:
            raise OpenDVError(
                f"Excel workbook '{archive_name}' ({len(raw_bytes)} bytes) exceeds "
                f"{MAX_XLSX_ARCHIVE_BYTES} bytes",
                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_XLSX_ENTRIES:
                raise OpenDVError(
                    f"Excel archive '{archive_name}' entry count ({len(infos)}) exceeds "
                    f"{MAX_XLSX_ENTRIES}",
                    error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                )
            seen_keys: set[str] = set()
            total_xml_bytes = 0
            for info in infos:
                _check_member_safety(info, seen_keys, archive_name)
                if info.is_dir():
                    continue
                if info.flag_bits & 0x1:
                    raise OpenDVError(
                        f"Encrypted member '{info.filename}' rejected in '{archive_name}'",
                        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    )
                chunks: list[bytes] = []
                entry_bytes = 0
                with zf.open(info, "r") as zfh:
                    while True:
                        chunk = zfh.read(XLSX_STREAM_CHUNK)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        entry_bytes += len(chunk)
                        total_xml_bytes += len(chunk)
                        if total_xml_bytes > MAX_XLSX_XML_BYTES:
                            raise OpenDVError(
                                f"Uncompressed XML in '{archive_name}' exceeds "
                                f"{MAX_XLSX_XML_BYTES} bytes",
                                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                            )
                        ratio = entry_bytes / max(1, info.compress_size)
                        if (
                            entry_bytes > MIN_RATIO_CHECK_BYTES
                            and ratio > MAX_XLSX_COMPRESSION_RATIO
                        ):
                            raise OpenDVError(
                                f"Compression ratio ({ratio:.1f}:1) on '{info.filename}' "
                                f"exceeds {MAX_XLSX_COMPRESSION_RATIO}:1",
                                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                            )
                _scan_xml_member(info.filename, b"".join(chunks), archive_name)
    except OpenDVError:
        raise
    except (zipfile.BadZipFile, zlib.error, RuntimeError, EOFError, OSError) as err:
        raise OpenDVError(
            f"Failed to read Excel file '{archive_name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err

    return raw_bytes


def get_xlsx_read_errors() -> tuple[type[BaseException], ...]:
    """Return openpyxl/zip/XML exception classes mapped to SYNTAX_INVALID_ARGUMENT."""
    from openpyxl.utils.exceptions import InvalidFileException  # type: ignore[import-untyped]

    errors: list[type[BaseException]] = [
        InvalidFileException,
        zipfile.BadZipFile,
        zlib.error,
        RuntimeError,
        OSError,
        EOFError,
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        ET.ParseError,
    ]
    try:
        lxml_etree = import_module("lxml.etree")
    except ImportError:
        lxml_etree = None
    if lxml_etree is not None:
        for attr in ("XMLSyntaxError", "LxmlError"):
            xml_err = getattr(lxml_etree, attr, None)
            if isinstance(xml_err, type) and issubclass(xml_err, BaseException):
                errors.append(xml_err)
    return tuple(errors)


def open_validated_xlsx_workbook(
    source: Path | bytes,
    *,
    filename: str = "workbook.xlsx",
    read_only: bool = True,
) -> Any:
    """Validate an XLSX source and open it via openpyxl with standardized error mapping."""
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    raw_bytes = validate_xlsx_source(source, filename=filename)
    try:
        return load_workbook(filename=io.BytesIO(raw_bytes), read_only=read_only, data_only=True)
    except get_xlsx_read_errors() as err:
        raise OpenDVError(
            f"Failed to read Excel file '{filename}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err


__all__ = [
    "MAX_XLSX_ARCHIVE_BYTES",
    "MAX_XLSX_CELLS",
    "MAX_XLSX_COMPRESSION_RATIO",
    "MAX_XLSX_ENTRIES",
    "MAX_XLSX_XML_BYTES",
    "get_xlsx_read_errors",
    "open_validated_xlsx_workbook",
    "validate_xlsx_source",
]
