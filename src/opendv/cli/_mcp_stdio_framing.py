"""Bounded stdio JSON-RPC line framing and top-level ID scanner for Open-DV MCP."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import AsyncIterator
from typing import BinaryIO

from opendv.cli._mcp_resources import MCP_MAX_INPUT_BYTES

_SCAN_IN_STR_RE = re.compile(rb'[\\"]')
_SCAN_NESTED_RE = re.compile(rb'[\\"{}\[\]]')
_WHITESPACE_BYTES = frozenset(b" \t\r\n")
_ID_DELIM_BYTES = frozenset(b" \t\r\n,}")


class _TopLevelIdScanner:
    """Streaming, O(1)-memory, string-aware JSON scanner for top-level (depth == 1) 'id'."""

    def __init__(self) -> None:
        self.depth = 0
        self.in_str = False
        self.esc = False
        self.st = "key"
        self.cap = ""
        self.ovf = False
        self.buf = bytearray()
        self.is_id = False
        self.req_id: str | int | None = None
        self.done = False

    def _push(self, seg: bytes) -> None:
        if not self.cap or self.ovf or not seg:
            return
        limit = 32 if self.cap == "key" else (4096 if self.cap == "str" else 64)
        if len(self.buf) + len(seg) > limit:
            self.ovf = True
        else:
            self.buf.extend(seg)

    def _end_prim(self) -> None:
        if self.cap == "prim" and not self.ovf:
            try:
                val = json.loads(bytes(self.buf).decode("ascii"))
                if isinstance(val, int) and not isinstance(val, bool):
                    self.req_id = val
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        self.cap = ""
        self.is_id = False

    def _end_str(self) -> None:
        self.in_str = False
        if self.depth != 1:
            return
        if self.cap == "key":
            if not self.ovf:
                try:
                    self.is_id = json.loads(b'"' + bytes(self.buf) + b'"') == "id"
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self.is_id = False
            self.st = "colon"
        else:
            if self.cap == "str" and not self.ovf:
                try:
                    val = json.loads(b'"' + bytes(self.buf) + b'"')
                    if isinstance(val, str):
                        self.req_id = val
                except (UnicodeDecodeError, json.JSONDecodeError):
                    pass
            self.is_id = False
            self.st = "comma"
        self.cap = ""

    def _step_str(self, data: bytes, pos: int) -> int:
        n = len(data)
        if self.esc:
            self._push(data[pos : pos + 1])
            self.esc = False
            pos += 1
        while pos < n:
            m = _SCAN_IN_STR_RE.search(data, pos)
            if m is None:
                self._push(data[pos:])
                return n
            idx = m.start()
            self._push(data[pos:idx])
            if data[idx] != 92:
                self._end_str()
                return idx + 1
            if idx + 1 < n:
                self._push(data[idx : idx + 2])
                pos = idx + 2
            else:
                self._push(b"\\")
                self.esc = True
                return n
        return pos

    def feed(self, data: bytes) -> None:
        pos, n = 0, len(data)
        while pos < n and not self.done:
            if self.in_str:
                pos = self._step_str(data, pos)
            elif self.depth >= 2:
                m = _SCAN_NESTED_RE.search(data, pos)
                if m is None:
                    return
                b, pos = data[m.start()], m.start() + 1
                if b == 34:
                    self.in_str = True
                elif b in (123, 91):
                    self.depth += 1
                elif b in (125, 93):
                    self.depth -= 1
                    if self.depth == 1:
                        self.is_id, self.st = False, "comma"
                    elif self.depth == 0:
                        self.done = True
                else:
                    self.done = True
            elif self.cap in ("prim", "skip"):
                while pos < n and data[pos] not in _ID_DELIM_BYTES:
                    self._push(data[pos : pos + 1])
                    pos += 1
                if pos < n:
                    self._end_prim()
                    self.st = "comma"
            else:
                while pos < n and data[pos] in _WHITESPACE_BYTES:
                    pos += 1
                if pos >= n:
                    return
                b = data[pos]
                if self.depth == 0:
                    if b == 123:
                        self.depth, self.st = 1, "key"
                        pos += 1
                    else:
                        self.done = True
                elif self.st == "key" and b == 34:
                    self.in_str, self.cap, self.ovf, self.is_id = True, "key", False, False
                    self.buf.clear()
                    pos += 1
                elif self.st == "colon" and b == 58:
                    self.st = "val"
                    pos += 1
                elif self.st == "val" and b == 34:
                    self.in_str, self.cap, self.ovf = True, ("str" if self.is_id else ""), False
                    self.buf.clear()
                    pos += 1
                elif self.st == "val" and b in (123, 91):
                    self.depth, self.is_id = 2, False
                    pos += 1
                elif self.st == "val" and b not in (125, 44):
                    self.cap, self.ovf = ("prim", False) if self.is_id else ("skip", True)
                    self.buf.clear()
                elif self.st == "comma" and b == 44:
                    self.st, self.is_id = "key", False
                    pos += 1
                elif self.st in ("key", "comma") and b == 125:
                    self.depth, self.done = 0, True
                    pos += 1
                else:
                    self.done = True

    def finish(self) -> str | int | None:
        if self.cap in ("prim", "skip"):
            self._end_prim()
        return self.req_id


def _read_bounded_stdin_line(buf: BinaryIO, max_bytes: int) -> str | None:
    chunk = buf.readline(max_bytes + 2)
    if chunk == b"":
        return None
    if len(chunk) <= max_bytes:
        return chunk.decode("utf-8", errors="replace")

    scanner = _TopLevelIdScanner()
    scanner.feed(chunk)
    total_bytes = len(chunk)
    if not chunk.endswith(b"\n"):
        while True:
            drain = buf.readline(65_536)
            if not drain:
                break
            total_bytes += len(drain)
            scanner.feed(drain)
            if drain.endswith(b"\n"):
                break

    req_id = scanner.finish()
    if req_id is not None:
        return (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {
                        "name": "__frame_too_large__",
                        "arguments": {"actual_bytes": total_bytes},
                    },
                }
            )
            + "\n"
        )
    return (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "notifications/oversized_frame",
                "params": {"actual_bytes": total_bytes},
            }
        )
        + "\n"
    )


class _BoundedLineStdin:
    """Async line reader enforcing MCP_MAX_INPUT_BYTES on raw stdio JSON-RPC frames."""

    def __init__(self, max_bytes: int = MCP_MAX_INPUT_BYTES) -> None:
        self._max_bytes = max_bytes

    def __aiter__(self) -> AsyncIterator[str]:
        return self

    async def __anext__(self) -> str:
        line = await asyncio.to_thread(
            _read_bounded_stdin_line, sys.stdin.buffer, self._max_bytes
        )
        if line is None:
            raise StopAsyncIteration
        return line


__all__ = ["_BoundedLineStdin", "_TopLevelIdScanner", "_read_bounded_stdin_line"]
