"""Event-loop-safe runner concurrency semaphores and bounded HTTP 429 backoff (Layer 3)."""

from __future__ import annotations

import asyncio
import math
import random
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from weakref import WeakKeyDictionary

MAX_SDK_CONCURRENCY = 12
MAX_SUBPROCESS_CONCURRENCY = 3
DEFAULT_MAX_RATE_LIMIT_RETRIES = 4
DEFAULT_BASE_BACKOFF_SECONDS = 0.5
DEFAULT_MAX_BACKOFF_SECONDS = 16.0

SleepFn = Callable[[float], Awaitable[None]]

_RATE_LIMIT_RE = re.compile(
    r"(?:http[/\s]*429|status(?:\s*code)?[\s:=]+429|error[\s:=]+429|\b429\b\s+too\s+many"
    r"|\btoo\s+many\s+requests\b|\brate[_\s-]?limit(?:ed|[_\s-]?exceeded)?\b"
    r"|\bresource[_\s-]?exhausted\b|\boverloaded_error\b|\bapi\s+is\s+overloaded\b"
    r"|\btemporarily\s+overloaded\b)",
    re.IGNORECASE,
)


def clamp_concurrency(requested: int, *, hard_max: int) -> int:
    """Validate >= 1 and clamp requested concurrency to hard_max."""
    if requested < 1:
        raise ValueError(f"max_concurrency must be >= 1, got {requested}")
    return min(requested, hard_max)


class LoopBoundSemaphore:
    """Per-event-loop asyncio.Semaphore safe across sequential asyncio.run() calls."""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError(f"Semaphore limit must be >= 1, got {limit}")
        self._limit = limit
        self._by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            WeakKeyDictionary()
        )

    @property
    def limit(self) -> int:
        return self._limit

    def _get(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._by_loop.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self._limit)
            self._by_loop[loop] = sem
        return sem

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        """Acquire the running loop's bounded semaphore slot for the duration of the block."""
        sem = self._get()
        await sem.acquire()
        try:
            yield
        finally:
            sem.release()


def _status_code_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        sc = getattr(resp, "status_code", None)
        if isinstance(sc, int) and not isinstance(sc, bool):
            return sc
    return None


def is_rate_limit_error(exc_or_msg: BaseException | str) -> bool:
    """Return True when an exception or CLI error string signals HTTP 429 / overload."""
    if isinstance(exc_or_msg, str):
        return bool(_RATE_LIMIT_RE.search(exc_or_msg))
    if isinstance(exc_or_msg, BaseExceptionGroup):
        return any(is_rate_limit_error(sub) for sub in exc_or_msg.exceptions)
    if _status_code_of(exc_or_msg) == 429:
        return True
    if "ratelimit" in type(exc_or_msg).__name__.lower():
        return True
    return bool(_RATE_LIMIT_RE.search(str(exc_or_msg)))


_RETRY_AFTER_TEXT_RE = re.compile(
    r"\bretry[-_\s]?after\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)\b",
    re.IGNORECASE,
)


def extract_retry_after_seconds(exc_or_msg: BaseException | str) -> float | None:
    """Extract numeric Retry-After seconds from an HTTP/SDK exception or CLI message."""
    if isinstance(exc_or_msg, str):
        match = _RETRY_AFTER_TEXT_RE.search(exc_or_msg)
        if match is None:
            return None
        parsed = float(match.group(1))
        return parsed if math.isfinite(parsed) and parsed >= 0 else None
    if isinstance(exc_or_msg, BaseExceptionGroup):
        for sub in exc_or_msg.exceptions:
            found = extract_retry_after_seconds(sub)
            if found is not None:
                return found
        return None
    resp: Any = getattr(exc_or_msg, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers is None:
        return extract_retry_after_seconds(str(exc_or_msg))
    raw = next((v for k, v in headers.items() if str(k).lower() == "retry-after"), None)
    if raw is None:
        return extract_retry_after_seconds(str(exc_or_msg))
    try:
        parsed = float(str(raw).strip())
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def compute_backoff_delay(
    attempt: int,
    *,
    base_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
    max_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
    retry_after_seconds: float | None = None,
) -> float:
    """Compute bounded jittered exponential backoff delay (honoring numeric Retry-After)."""
    eff_max = max(0.0, float(max_seconds))
    if retry_after_seconds is not None and math.isfinite(retry_after_seconds):
        return max(0.0, min(eff_max, float(retry_after_seconds)))
    cap = min(eff_max, max(0.0, float(base_seconds)) * float(2 ** max(0, attempt)))
    return float(cap * (0.5 + 0.5 * random.random()))


class RunnerConcurrencyControl:
    """Shared semaphore and adaptive HTTP 429 backoff state for harness runners."""

    def __init__(
        self,
        *,
        max_concurrency: int,
        hard_max: int,
        max_rate_limit_retries: int = DEFAULT_MAX_RATE_LIMIT_RETRIES,
        backoff_base_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
        backoff_max_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
        sleep_fn: SleepFn | None = None,
    ) -> None:
        self.max_concurrency = clamp_concurrency(max_concurrency, hard_max=hard_max)
        self.semaphore = LoopBoundSemaphore(self.max_concurrency)
        self.max_rate_limit_retries = max(0, max_rate_limit_retries)
        self.backoff_base_seconds = max(0.0, float(backoff_base_seconds))
        self.backoff_max_seconds = max(0.0, float(backoff_max_seconds))
        self._sleep_fn = sleep_fn

    def acquire(self) -> Any:
        """Return async context manager acquiring one bounded runner slot."""
        return self.semaphore.acquire()

    def backoff_delay(self, attempt: int, exc_or_msg: BaseException | str | None = None) -> float:
        """Compute bounded backoff delay for attempt, honoring Retry-After if present."""
        ra = extract_retry_after_seconds(exc_or_msg) if exc_or_msg is not None else None
        return compute_backoff_delay(
            attempt,
            base_seconds=self.backoff_base_seconds,
            max_seconds=self.backoff_max_seconds,
            retry_after_seconds=ra,
        )

    async def sleep(self, delay: float, *, fallback: SleepFn | None = None) -> None:
        """Sleep via injected sleep_fn or fallback/asyncio.sleep resolved at call time."""
        fn = self._sleep_fn or fallback or asyncio.sleep
        await fn(delay)


__all__ = [
    "DEFAULT_BASE_BACKOFF_SECONDS",
    "DEFAULT_MAX_BACKOFF_SECONDS",
    "DEFAULT_MAX_RATE_LIMIT_RETRIES",
    "MAX_SDK_CONCURRENCY",
    "MAX_SUBPROCESS_CONCURRENCY",
    "LoopBoundSemaphore",
    "RunnerConcurrencyControl",
    "SleepFn",
    "clamp_concurrency",
    "compute_backoff_delay",
    "extract_retry_after_seconds",
    "is_rate_limit_error",
]
