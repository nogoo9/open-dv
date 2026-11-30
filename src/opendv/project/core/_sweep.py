"""Startup sweep for stale quarantine, staging, backup, and parse_spill directories."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Final

from opendv.models._security_guards import _is_reparse_or_symlink
from opendv.project._os.proc_fs import default_user_state_dir

DEFAULT_SWEEP_AGE_SECONDS: Final[float] = 3600.0
_PROJECT_SWEEP_PREFIXES: Final[tuple[str, ...]] = (
    ".trash-",
    ".staging-",
    ".backup-replace-",
)


def _sweep_dir(
    root: Path,
    *,
    prefixes: tuple[str, ...] | None,
    max_age_seconds: float,
    now_ts: float,
    removed: list[str],
) -> None:
    if not root.is_dir() or _is_reparse_or_symlink(root):
        return
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for entry in entries:
        if prefixes is not None and not entry.name.startswith(prefixes):
            continue
        if _is_reparse_or_symlink(entry):
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        if (now_ts - st.st_mtime) <= max_age_seconds:
            continue
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed.append(str(entry))
        except OSError:
            continue


def sweep_stale_workspace_dirs(
    *,
    projects_root: Path,
    runtime_projects_dir: Path,
    user_state_dir: Path | str | None = None,
    max_age_seconds: float = DEFAULT_SWEEP_AGE_SECONDS,
) -> list[str]:
    """Remove >1h stale `.trash-*`, `.staging-*`, `.backup-replace-*`, and `parse_spill` dirs."""
    now_ts = time.time()
    removed: list[str] = []
    _sweep_dir(
        projects_root,
        prefixes=_PROJECT_SWEEP_PREFIXES,
        max_age_seconds=max_age_seconds,
        now_ts=now_ts,
        removed=removed,
    )
    _sweep_dir(
        runtime_projects_dir,
        prefixes=(".trash-",),
        max_age_seconds=max_age_seconds,
        now_ts=now_ts,
        removed=removed,
    )
    resolved_state = (
        Path(user_state_dir) if user_state_dir is not None else default_user_state_dir()
    )
    spill_dir = resolved_state / "parse_spill"
    _sweep_dir(
        spill_dir,
        prefixes=None,
        max_age_seconds=max_age_seconds,
        now_ts=now_ts,
        removed=removed,
    )
    return removed


__all__ = ["DEFAULT_SWEEP_AGE_SECONDS", "sweep_stale_workspace_dirs"]
