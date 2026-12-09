"""Cross-platform real filesystem symlink and Windows directory junction helpers for tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def create_dir_link(link_path: Path, target_path: Path) -> Path:
    """Create a real directory junction (Windows) or directory symlink (POSIX)."""
    target_path.mkdir(parents=True, exist_ok=True)
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(target_path, link_path, target_is_directory=True)
    return link_path


__all__ = ["create_dir_link"]
