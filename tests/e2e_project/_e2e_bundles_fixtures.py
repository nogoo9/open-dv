"""Pure-stdlib `.opendv.zip` v2 builders/tamperers and deterministic fixture creators."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pypdf
from PIL import Image
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

if TYPE_CHECKING:
    from tests.e2e_project.conftest import E2EProjectWorkspace


def artifact_envelope_dict(
    kind: str,
    key: str,
    payload: Any,
    *,
    revision_id: str | None = None,
    wave_id: str | None = "wave-1",
    is_active: bool = True,
) -> dict[str, Any]:
    """Build a canonical v2 ArtifactEnvelope dict with JCS SHA-256."""
    digest = jcs_sha256(payload)
    return {
        "revision_id": revision_id or f"{kind}:{key}:{digest[:12]}",
        "kind": kind,
        "key": key,
        "wave_id": wave_id,
        "parent_rev_id": None,
        "content_sha256": digest,
        "payload": payload,
        "input_provenance": None,
        "attachment_ref": None,
        "metadata": {"actor": "system", "reason": "fixture"},
        "is_active": is_active,
        "created_at": datetime.now(tz=UTC).isoformat(),
    }


def _canonical_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _canonical_json(obj[k])
            for k in sorted(obj.keys(), key=lambda s: str(s).encode("utf-16be"))
        }
    if isinstance(obj, list):
        return [_canonical_json(x) for x in obj]
    return obj


def jcs_bytes(obj: Any) -> bytes:
    """Serialize `obj` to compact UTF-16BE key-sorted JSON UTF-8 bytes."""
    return json.dumps(
        _canonical_json(obj), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def jcs_sha256(obj: Any) -> str:
    """Compute SHA-256 hex digest over canonical JSON bytes."""
    return hashlib.sha256(jcs_bytes(obj)).hexdigest()


def build_minimal_bundle_v2(
    out_path: Path,
    *,
    project_id: str = "demo-proj",
    domain_namespace: str = "ibor",
    mode: str = "core_project_state",
    source_os: str | None = None,
    extra_entries: Mapping[str, bytes] | None = None,
    extra_json_entries: Mapping[str, Any] | None = None,
    include_target_manifest: bool = False,
    target_manifest_override: Any = None,
    manifest_overrides: Mapping[str, Any] | None = None,
) -> Path:
    """Build a valid `.opendv.zip` v2 archive using pure stdlib `zipfile` + SHA-256."""
    ts = datetime.now(tz=UTC).isoformat()
    entries: dict[str, bytes] = {
        "project.json": jcs_bytes(
            {
                "project_id": project_id,
                "domain_namespace": domain_namespace,
                "active_ontology_rev_id": None,
                "open_wave_id": "wave-1",
                "latest_sealed_wave_id": None,
                "active_vault_ir_rev_id": None,
                "settings_snapshot": {},
                "sources": [],
                "revision_keys": [],
            }
        )
        + b"\n",
        "sources.json": b"[]\n",
        "waves.json": jcs_bytes(
            [
                {
                    "wave_id": "wave-1",
                    "wave_number": 1,
                    "status": "OPEN",
                    "certification_status": None,
                    "ontology_rev_id": None,
                    "active_vault_ir_rev_id": None,
                    "evolution_lock_rev_id": None,
                    "frozen_source_consent": None,
                    "sealed_at": None,
                    "created_at": ts,
                    "updated_at": ts,
                }
            ]
        )
        + b"\n",
        "wave_pinned_revisions.json": b"[]\n",
        "source_digests.json": b"{}\n",
    }
    if include_target_manifest or target_manifest_override is not None:
        tm_obj = (
            target_manifest_override
            if target_manifest_override is not None
            else {
                "target_id": "duckdb_local",
                "last_compiled_wave": 1,
                "last_materialized_wave": 1,
                "verification_tier": "RUNTIME_VERIFIED",
                "certification_status": "CERTIFIED",
                "physical_aliases": {},
                "eval_receipts": [],
                "generated_files": [f"{project_id}.duckdb"],
            }
        )
        entries["targets/duckdb_local/target_manifest.json"] = (
            tm_obj if isinstance(tm_obj, bytes) else jcs_bytes(tm_obj) + b"\n"
        )
    if extra_json_entries:
        for k, v in extra_json_entries.items():
            entries[k] = jcs_bytes(v) + b"\n"
    if extra_entries:
        entries.update(extra_entries)

    manifest_entries = {
        rel: {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "uncompressed_bytes": len(raw),
        }
        for rel, raw in sorted(entries.items())
    }
    manifest_obj: dict[str, Any] = {
        "bundle_version": "2.0",
        "mode": mode,
        "project_id": project_id,
        "created_at": ts,
        "source_os": source_os or ("nt" if os.name == "nt" else "posix"),
        "entries": manifest_entries,
    }
    if manifest_overrides:
        manifest_obj.update(manifest_overrides)
    entries["manifest.json"] = jcs_bytes(manifest_obj) + b"\n"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, raw in sorted(entries.items()):
            zf.writestr(rel, raw)
    return out_path


def tamper_zip_bytes(
    src_zip: Path,
    dst_zip: Path,
    *,
    replace_entries: Mapping[str, bytes] | None = None,
    add_raw_entries: Sequence[tuple[zipfile.ZipInfo | str, bytes]] = (),
    drop_entries: Sequence[str] = (),
    compress_type: int = zipfile.ZIP_DEFLATED,
) -> Path:
    """Copy `src_zip` to `dst_zip` while replacing, dropping, or injecting raw `ZipInfo` entries."""
    dropped = set(drop_entries)
    replacements = dict(replace_entries or {})
    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    with (
        zipfile.ZipFile(src_zip, "r") as src,
        zipfile.ZipFile(dst_zip, "w", compression=compress_type) as dst,
    ):
        for info in src.infolist():
            if info.filename in dropped:
                continue
            raw = replacements.get(info.filename, src.read(info.filename))
            dst.writestr(info.filename, raw, compress_type=compress_type)
        for entry, raw in add_raw_entries:
            if isinstance(entry, zipfile.ZipInfo):
                dst.writestr(entry, raw)
            else:
                dst.writestr(entry, raw, compress_type=compress_type)
    return dst_zip


def create_csv_fixture(
    path: Path,
    *,
    include_pii: bool = False,
    extra_col: str | None = None,
    rows: Sequence[Sequence[str]] | None = None,
) -> Path:
    """Create a deterministic account CSV fixture with optional PII or drift columns."""
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = ["account_id", "account_name", "status"]
    if include_pii:
        headers.extend(["customer_email", "ssn"])
    if extra_col:
        headers.append(extra_col)
    if rows is None:
        base_rows = [
            ["ACC-001", "Alpha Custody", "OPEN"],
            ["ACC-002", "Beta Trust", "ACTIVE"],
        ]
        if include_pii:
            base_rows[0].extend(["alice@example.com", "123-45-6789"])
            base_rows[1].extend(["bob@example.com", "987-65-4321"])
        if extra_col:
            base_rows[0].append("DRIFT_1")
            base_rows[1].append("DRIFT_2")
        rows = base_rows
    lines = [",".join(headers), *(",".join(r) for r in rows)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def create_digital_pdf(
    path: Path,
    pages: Sequence[str] = (
        "Page 1: Custody Agreement and Account Governance.",
        "Page 2: Proxy Voting Policy and Fee Schedule.",
    ),
) -> Path:
    """Create a deterministic multi-page digital PDF containing selectable text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    writer = pypdf.PdfWriter()
    for page_text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = resources
        lines = page_text.splitlines() or [page_text]
        ops = ["BT", "/F1 12 Tf", "72 720 Td", "16 TL"]
        for idx, line in enumerate(lines):
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj" if idx == 0 else f"T* ({esc}) Tj")
        ops.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1"))
        page[NameObject("/Contents")] = ArrayObject([writer._add_object(stream)])
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def create_scanned_pdf(path: Path, *, num_pages: int = 2) -> Path:
    """Create a deterministic multi-page image-only scanned PDF with zero text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), color=(235, 235, 235))
    compressed = zlib.compress(img.tobytes())
    writer = pypdf.PdfWriter()
    for _ in range(num_pages):
        img_xobj = DecodedStreamObject()
        img_xobj.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(64),
                NameObject("/Height"): NumberObject(64),
                NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                NameObject("/BitsPerComponent"): NumberObject(8),
                NameObject("/Filter"): NameObject("/FlateDecode"),
                NameObject("/Length"): NumberObject(len(compressed)),
            }
        )
        img_xobj._data = compressed
        page = writer.add_blank_page(width=612, height=792)
        img_ref = writer._add_object(img_xobj)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): img_ref})}
        )
        content = DecodedStreamObject()
        content.set_data(b"q 400 0 0 300 100 400 cm /Im0 Do Q")
        page[NameObject("/Contents")] = ArrayObject([writer._add_object(content)])
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def copy_public_am_file(
    ws: E2EProjectWorkspace,
    filename: str,
    *,
    dest_name: str | None = None,
) -> Path:
    """Copy a checked-in `data/public_am/<filename>` asset into `ws.workspace`."""
    repo_root = Path(__file__).resolve().parents[2]
    src = repo_root / "data" / "public_am" / filename
    if not src.is_file():
        raise FileNotFoundError(f"Public AM fixture missing: {src}")
    dst = ws.workspace / "public_am" / (dest_name or filename)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def build_account_ontology_yaml(
    *,
    version: str = "1.0.0",
    extra_concept: str | None = None,
    source_id: str | None = None,
    table_id: str | None = None,
) -> str:
    """Build a minimal valid GraphA YAML string for `create_csv_fixture` accounts."""
    import yaml

    concepts: list[dict[str, Any]] = [
        {
            "concept_uri": "urn:ibor:Account",
            "concept_name": "Account",
            "description": "Client investment account.",
            "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
            "attributes": [
                {
                    "name": "account_id",
                    "logical_type": "UTF8_STRING",
                    "sql_type_hint": "VARCHAR",
                    "is_business_key": True,
                    "is_pii": False,
                    "nullable": False,
                },
                {
                    "name": "account_name",
                    "logical_type": "UTF8_STRING",
                    "sql_type_hint": "VARCHAR",
                    "is_business_key": False,
                    "is_pii": False,
                    "nullable": False,
                },
                {
                    "name": "status",
                    "logical_type": "UTF8_STRING",
                    "sql_type_hint": "VARCHAR",
                    "is_business_key": False,
                    "is_pii": False,
                    "nullable": False,
                },
            ],
            **(
                {
                    "table_bindings": [
                        {
                            "source_id": source_id,
                            "table_id": table_id,
                            "col_name": col_name,
                            "attribute_name": col_name,
                        }
                        for col_name in ("account_id", "account_name", "status")
                    ]
                }
                if source_id and table_id
                else {}
            ),
        }
    ]
    if extra_concept:
        concepts.append(
            {
                "concept_uri": f"urn:ibor:{extra_concept}",
                "concept_name": extra_concept,
                "description": f"Added concept {extra_concept}.",
                "key_authority_tier": "TIER_2_ENTERPRISE_SOR",
                "attributes": [
                    {
                        "name": f"{extra_concept.lower()}_id",
                        "logical_type": "UTF8_STRING",
                        "sql_type_hint": "VARCHAR",
                        "is_business_key": True,
                        "is_pii": False,
                        "nullable": False,
                    }
                ],
            }
        )
    return yaml.safe_dump(
        {"ontology_version": version, "domain_namespace": "ibor", "concepts": concepts},
        sort_keys=False,
    )


def build_account_draft_ir_dict(
    project_id: str,
    source_id: str,
    table_id: str,
    *,
    wave_number: int = 1,
    ontology_version: str = "1.0.0",
    hold_question: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a plain-dict `DraftVaultIR` covering `create_csv_fixture` columns."""
    return {
        "ir_version": "2.0",
        "project_id": project_id,
        "ontology_version": ontology_version,
        "wave_number": wave_number,
        "hubs": [
            {
                "hub_name": "hub_account",
                "key_tier": "TIER_1_GLOBAL_STANDARD",
                "business_keys": [
                    {
                        "table_id": table_id,
                        "col_name": "account_id",
                        "source_id": source_id,
                        "key_tier": "TIER_1_GLOBAL_STANDARD",
                        "bkcc_value": "IBOR",
                    }
                ],
                "source_bindings": [
                    {
                        "source_id": source_id,
                        "table_id": table_id,
                        "col_mappings": {"account_id": "account_id"},
                    }
                ],
            }
        ],
        "satellites": [
            {
                "sat_name": "sat_account_core",
                "sat_kind": "STANDARD",
                "parent_name": "hub_account",
                "source_bindings": [
                    {
                        "source_id": source_id,
                        "table_id": table_id,
                        "col_mappings": {"account_name": "account_name", "status": "status"},
                    }
                ],
                "attributes": [
                    {
                        "name": "account_name",
                        "logical_type": "UTF8_STRING",
                        "nullable": False,
                        "is_pii": False,
                    },
                    {
                        "name": "status",
                        "logical_type": "UTF8_STRING",
                        "nullable": False,
                        "is_pii": False,
                    },
                ],
            }
        ],
        "column_triage": [
            {
                "table_id": table_id,
                "col_name": "account_id",
                "disposition": "MODELED",
                "target_ref": "hub_account",
                "rationale": "Business key",
            },
            {
                "table_id": table_id,
                "col_name": "account_name",
                "disposition": "MODELED",
                "target_ref": "sat_account_core",
                "rationale": "Descriptive attribute",
            },
            {
                "table_id": table_id,
                "col_name": "status",
                "disposition": "MODELED",
                "target_ref": "sat_account_core",
                "rationale": "Status attribute",
            },
        ],
        "pending_clarifications": [hold_question] if hold_question is not None else [],
    }
