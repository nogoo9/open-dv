"""Shared cross-platform fake `agy` CLI launcher and spec helpers for offline tests."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def write_fake_agy_wrapper(
    directory: Path,
    script_body: str,
    *,
    script_name: str = "fake_agy_impl.py",
) -> Path:
    """Write a Python script and cross-platform `agy` wrapper (`.cmd` on Windows, `.sh` on POSIX)."""
    directory.mkdir(parents=True, exist_ok=True)
    py_script = directory / script_name
    py_script.write_text(script_body, encoding="utf-8")
    if os.name == "nt":
        wrapper = directory / "fake_agy.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n',
            encoding="utf-8",
        )
        return wrapper
    wrapper = directory / "fake_agy.sh"
    wrapper.write_text(
        f'#!/usr/bin/env sh\n"{sys.executable}" "{py_script}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def update_fake_agy_spec(directory: Path, **updates: Any) -> Path:
    """Update fields in `fake_agy_spec.json` inside `directory` and return the spec path."""
    spec_path = directory / "fake_agy_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec.update(updates)
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return spec_path


__all__ = [
    "update_fake_agy_spec",
    "write_fake_agy_wrapper",
]
