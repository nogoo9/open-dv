"""Semgrep wrapper with pinned version and tag-scoped registry-outage resilience."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from collections.abc import Callable

_DEFAULT_BACKOFF_SECONDS: tuple[int, ...] = (5, 15)
_OUTAGE_STDERR_RE = re.compile(
    r"(?:ConnectionError|TimeoutError|ReadTimeout|ConnectTimeout|timed out|"
    r"Failed to download config|HTTP\s*(?:502|503|504)|"
    r"\b(?:502|503|504)\s+(?:Bad Gateway|Service Unavailable|Gateway Time-?out)\b|"
    r"Max retries exceeded|NameResolutionError|Temporary failure in name resolution|"
    r"Connection refused|Connection reset)",
    re.IGNORECASE,
)


def is_registry_outage_stderr(stderr_text: str) -> bool:
    """Return True only when stderr shows an explicit remote registry/network outage."""
    return _OUTAGE_STDERR_RE.search(stderr_text) is not None


def build_semgrep_command(semgrep_version: str) -> list[str]:
    """Construct pinned Semgrep OSS scan command across Python and TypeScript trees."""
    return [
        "uvx",
        "--from",
        f"semgrep=={semgrep_version}",
        "semgrep",
        "scan",
        "--config",
        "p/python",
        "--config",
        "p/security-audit",
        "--config",
        "p/typescript",
        "--error",
        "--metrics=off",
        "src/",
        "web/src/",
        "apps/opendv-website/src/",
    ]


def run_semgrep_with_resilience(
    *,
    semgrep_version: str,
    max_retries: int = 2,
    allow_registry_outage: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    """Execute pinned Semgrep scan with findings fail-closed and tag-only outage retries."""
    cmd = build_semgrep_command(semgrep_version)
    max_attempts = 1 + (max(0, max_retries) if allow_registry_outage else 0)

    for attempt in range(1, max_attempts + 1):
        result = runner(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.stdout:
            sys.stdout.write(result.stdout)
            sys.stdout.flush()
        if result.stderr:
            sys.stderr.write(result.stderr)
            sys.stderr.flush()

        if result.returncode == 0:
            return 0

        if result.returncode == 1:
            return 1

        if not allow_registry_outage:
            return int(result.returncode)

        if not is_registry_outage_stderr(result.stderr or ""):
            return int(result.returncode)

        if attempt < max_attempts:
            delay_idx = attempt - 1
            if delay_idx < len(_DEFAULT_BACKOFF_SECONDS):
                delay = _DEFAULT_BACKOFF_SECONDS[delay_idx]
            else:
                extra_power = delay_idx - len(_DEFAULT_BACKOFF_SECONDS) + 1
                delay = _DEFAULT_BACKOFF_SECONDS[-1] * (2**extra_power)
            print(
                f"Semgrep registry outage on attempt {attempt}/{max_attempts}; "
                f"retrying in {delay}s...",
                file=sys.stderr,
                flush=True,
            )
            sleeper(delay)

    print(
        f"::warning::Semgrep registry outage persisted across {max_attempts} attempt(s) on "
        "tag release; degrading gracefully.",
        flush=True,
    )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for Semgrep gate execution."""
    parser = argparse.ArgumentParser(description="Run pinned Semgrep security scan.")
    parser.add_argument(
        "--semgrep-version",
        default="1.189.0",
        help="Exact semgrep package version to run via uvx",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=2,
        help="Retries on tag release registry outage (default: 2)",
    )
    parser.add_argument(
        "--allow-registry-outage",
        action="store_true",
        help="Retry and emit warning on remote registry outage (for tag releases only)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for Semgrep security gate."""
    args = parse_args(argv)
    return run_semgrep_with_resilience(
        semgrep_version=args.semgrep_version,
        max_retries=args.max_retries,
        allow_registry_outage=args.allow_registry_outage,
    )


if __name__ == "__main__":
    raise SystemExit(main())
