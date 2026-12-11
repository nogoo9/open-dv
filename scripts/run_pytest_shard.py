"""Deterministic file-level pytest shard runner with 0-skip enforcement."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

_SUMMARY_SKIPPED_RE = re.compile(r"\b(\d+)\s+skipped\b")


def collect_test_files(tests_dir: Path) -> list[Path]:
    """Collect sorted test_*.py files under tests_dir excluding tests/live/**."""
    root = tests_dir.resolve()
    if not root.is_dir():
        return []
    collected: list[Path] = []
    for path in root.rglob("test_*.py"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if rel_parts and rel_parts[0] == "live":
            continue
        collected.append(path)
    return sorted(collected, key=lambda item: item.relative_to(root).as_posix())


def select_shard_files(
    files: list[Path],
    *,
    shard_index: int,
    shard_total: int,
) -> list[Path]:
    """Partition sorted test files deterministically by modulo striping."""
    if shard_total < 1:
        raise ValueError(f"--shard-total must be >= 1, got {shard_total}")
    if shard_index < 1 or shard_index > shard_total:
        raise ValueError(
            f"--shard-index must be between 1 and {shard_total}, got {shard_index}"
        )
    return [path for idx, path in enumerate(files) if idx % shard_total == shard_index - 1]


def count_reported_skips(output_text: str) -> int:
    """Detect any skipped tests reported by pytest summary or -rs output."""
    max_skips = 0
    for line in output_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("SKIPPED "):
            max_skips = max(max_skips, 1)
        is_framed_summary = stripped.startswith("=") and stripped.endswith("=")
        has_duration_summary = re.search(r"\bin\s+\d+(?:\.\d+)?s\b", stripped) is not None
        if is_framed_summary or has_duration_summary:
            match = _SUMMARY_SKIPPED_RE.search(stripped)
            if match is not None:
                max_skips = max(max_skips, int(match.group(1)))
    return max_skips


def run_shard(
    *,
    shard_index: int,
    shard_total: int,
    tests_dir: Path,
    popen: Callable[..., Any] = subprocess.Popen,
) -> int:
    """Execute one deterministic pytest file shard and enforce zero skipped tests."""
    all_files = collect_test_files(tests_dir)
    selected = select_shard_files(all_files, shard_index=shard_index, shard_total=shard_total)
    if not selected:
        print(
            f"Pytest shard {shard_index}/{shard_total} selected 0 test files under {tests_dir}",
            file=sys.stderr,
        )
        return 1

    print(
        f"Running pytest shard {shard_index}/{shard_total} "
        f"({len(selected)}/{len(all_files)} test files)...",
        flush=True,
    )
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        *[str(path) for path in selected],
        "-m",
        "not live_provider",
        "-o",
        "addopts=",
        "-q",
        "-rs",
    ]
    proc = popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    captured_lines: list[str] = []
    if proc.stdout is not None:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            captured_lines.append(line)
    returncode = int(proc.wait())
    output_text = "".join(captured_lines)

    skipped = count_reported_skips(output_text)
    if skipped > 0:
        print(
            f"0-skip gate failed on shard {shard_index}/{shard_total}: "
            f"{skipped} skipped test(s) detected.",
            file=sys.stderr,
        )
        return 1
    if returncode != 0:
        print(
            f"Pytest shard {shard_index}/{shard_total} exited with code {returncode}.",
            file=sys.stderr,
        )
        return returncode
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for pytest shard execution."""
    parser = argparse.ArgumentParser(description="Run a deterministic non-live pytest shard.")
    parser.add_argument("--shard-index", type=int, required=True, help="1-based shard index")
    parser.add_argument("--shard-total", type=int, required=True, help="Total shard count")
    parser.add_argument(
        "--tests-dir",
        type=Path,
        default=Path("tests"),
        help="Root directory containing test modules",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for sharded non-live pytest execution."""
    args = parse_args(argv)
    try:
        return run_shard(
            shard_index=args.shard_index,
            shard_total=args.shard_total,
            tests_dir=args.tests_dir,
        )
    except ValueError as exc:
        print(f"Invalid shard arguments: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
