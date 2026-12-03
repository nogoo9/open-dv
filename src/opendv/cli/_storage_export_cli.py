"""CLI helper for `opendv storage export` and `storage compile --out`."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opendv.cli._client_workflows import esc_non_blank, proj_route
from opendv.models._security_guards import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    validate_containment,
    validate_zip_member_info,
)
from opendv.service import atomic_write_bytes

if TYPE_CHECKING:
    from opendv.cli._client import CliClient


def run_storage_export(
    client: CliClient,
    project_id: str,
    target_id: str,
    *,
    out_path: Path,
    as_zip: bool = False,
) -> dict[str, Any]:
    """Export compiled DDL/SQL/dbt artifacts for a target as files or a zip archive."""
    resolved_out = out_path.resolve()
    if not client.is_remote:
        if as_zip:
            saved = client.service().export_target_bundle(
                project_id, target_id, output_path=resolved_out
            )
            return {"output_path": str(saved), "target_id": target_id, "as_zip": True}
        files = client.service().copy_target_artifacts(project_id, target_id, resolved_out)
        return {
            "output_path": str(resolved_out),
            "target_id": target_id,
            "as_zip": False,
            "files": [f.model_dump(mode="json") for f in files],
        }

    escaped = esc_non_blank(target_id, "target_id")
    resp = client._http("GET", proj_route(project_id, f"/storage/targets/{escaped}/bundle"))
    if as_zip:
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(resolved_out, resp.content)
        return {"output_path": str(resolved_out), "target_id": target_id, "as_zip": True}

    resolved_out.mkdir(parents=True, exist_ok=True)
    reject_symlinks_on_path_and_ancestors(resolved_out)
    stops = build_stop_roots([resolved_out])
    written: list[str] = []
    with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
        for info in zf.infolist():
            posix, is_dir = validate_zip_member_info(info, allow_dirs=False)
            if is_dir:
                continue
            dest = validate_containment(resolved_out, resolved_out.joinpath(*posix.parts))
            dest.parent.mkdir(parents=True, exist_ok=True)
            reject_symlinks_on_path_and_ancestors(dest.parent, stop_roots=stops)
            atomic_write_bytes(dest, zf.read(info.filename))
            written.append(posix.as_posix())
    return {
        "output_path": str(resolved_out),
        "target_id": target_id,
        "as_zip": False,
        "file_count": len(written),
    }
