"""Bounded streaming ZIP reader and XML entity/doctype guard for OOXML (.docx) inputs."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from opendv.models._security_guards import (
    ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    ARCHIVE_STREAM_CHUNK_BYTES,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    MAX_ARCHIVE_ENTRIES,
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    stream_zip_member_bounded,
    validate_zip_member_info,
)
from opendv.models.errors import ErrorCode, OpenDVError

DOCX_MAX_ARCHIVE_ENTRIES: Final[int] = MAX_ARCHIVE_ENTRIES
DOCX_MAX_INFLATED_BYTES: Final[int] = MAX_ARCHIVE_UNCOMPRESSED_BYTES
DOCX_MAX_INFLATION_RATIO: Final[float] = MAX_ARCHIVE_COMPRESSION_RATIO
DOCX_RATIO_MIN_ENTRY_BYTES: Final[int] = ARCHIVE_RATIO_MIN_ENTRY_BYTES
DOCX_STREAM_CHUNK_BYTES: Final[int] = ARCHIVE_STREAM_CHUNK_BYTES

_XML_PROLOG_HAZARD_RE: Final[re.Pattern[bytes]] = re.compile(
    rb"<!(?:DOCTYPE|ENTITY)\b",
    re.IGNORECASE,
)


def _archive_violation(reason: str) -> OpenDVError:
    return OpenDVError(reason, error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION)


def _size_limit_exceeded(reason: str) -> OpenDVError:
    return OpenDVError(reason, error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED)


def _has_xml_prolog_hazard(payload: bytes) -> bool:
    if _XML_PROLOG_HAZARD_RE.search(payload):
        return True
    if payload.startswith((b"\xff\xfe", b"\xfe\xff")):
        decoded = payload.decode("utf-16", errors="ignore").encode("utf-8", errors="ignore")
        if _XML_PROLOG_HAZARD_RE.search(decoded):
            return True
    if b"\x00" in payload:
        for encoding in ("utf-16-le", "utf-16-be"):
            decoded = payload.decode(encoding, errors="ignore").encode("utf-8", errors="ignore")
            if _XML_PROLOG_HAZARD_RE.search(decoded):
                return True
        if _XML_PROLOG_HAZARD_RE.search(payload.replace(b"\x00", b"")):
            return True
    return False


@dataclass(frozen=True, slots=True)
class BoundedZipReader:
    """Validate ZIP member metadata and stream inflated bytes under strict bounds."""

    max_entries: int = DOCX_MAX_ARCHIVE_ENTRIES
    max_uncompressed_bytes: int = DOCX_MAX_INFLATED_BYTES
    max_ratio: float = DOCX_MAX_INFLATION_RATIO
    ratio_min_entry_bytes: int = DOCX_RATIO_MIN_ENTRY_BYTES

    def validate_entry_info(
        self,
        info: zipfile.ZipInfo,
        seen_keys: set[str] | None = None,
    ) -> tuple[PurePosixPath, bool]:
        """Validate one ZipInfo header while permitting valid directory entries."""
        return validate_zip_member_info(
            info,
            seen_normalized=seen_keys,
            allow_dirs=True,
            reject_encrypted=True,
        )

    def read_validated(self, archive_path: Path) -> dict[str, bytes]:
        """Read and validate all archive file payloads in bounded streaming chunks."""
        try:
            disk_bytes = archive_path.stat().st_size
            zf = zipfile.ZipFile(archive_path, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise OpenDVError(
                f"Corrupt or encrypted archive '{archive_path.name}': {exc}",
                error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            ) from exc

        entries: dict[str, bytes] = {}
        with zf:
            infos = zf.infolist()
            if len(infos) > self.max_entries:
                raise _size_limit_exceeded(
                    f"Archive entry count {len(infos)} exceeds limit {self.max_entries}."
                )

            seen_keys: set[str] = set()
            total_inflated = 0
            for info in infos:
                rel_path, is_dir = self.validate_entry_info(info, seen_keys)
                if is_dir:
                    continue
                rel_name = rel_path.as_posix()
                buf = bytearray()
                _, entry_bytes = stream_zip_member_bounded(
                    zf,
                    info,
                    rel_posix=rel_name,
                    zip_disk_size=disk_bytes,
                    chunk_size=DOCX_STREAM_CHUNK_BYTES,
                    max_total_bytes=self.max_uncompressed_bytes,
                    total_so_far=total_inflated,
                    max_ratio=self.max_ratio,
                    ratio_min_entry_bytes=self.ratio_min_entry_bytes,
                    size_exceeded_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                    ratio_error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                    corrupt_error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                    on_chunk=buf.extend,
                )
                total_inflated += entry_bytes
                payload = bytes(buf)
                if rel_name.lower().endswith((".xml", ".rels")) and _has_xml_prolog_hazard(
                    payload
                ):
                    raise _archive_violation(
                        f"Disallowed XML DOCTYPE/ENTITY declaration in '{rel_name}'."
                    )
                entries[rel_name] = payload
        return entries


__all__ = [
    "DOCX_MAX_ARCHIVE_ENTRIES",
    "DOCX_MAX_INFLATED_BYTES",
    "DOCX_MAX_INFLATION_RATIO",
    "DOCX_RATIO_MIN_ENTRY_BYTES",
    "BoundedZipReader",
]
