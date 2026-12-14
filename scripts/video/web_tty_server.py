"""Cross-platform FastAPI WebSocket bridge to a real local interactive PTY/ConPTY.

Serves `web_tty.html` and vendored `@xterm/xterm` assets from 127.0.0.1 and
bridges `/ws` frames directly to a live `powershell.exe` (Windows ConPTY via
`pywinpty`) or `bash` (macOS/Linux POSIX `pty`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
VIDEO_DIR = pathlib.Path(__file__).resolve().parent
HTML_PATH = VIDEO_DIR / "web_tty.html"
VENDOR_ROOT = REPO_ROOT / ".dev" / "web-tty-vendor" / "node_modules" / "@xterm"
DEFAULT_OUT_DIR = REPO_ROOT / ".dev" / "video-cache" / "tutorials"


class PtyBackend:
    """Thin cross-platform wrapper around a real interactive shell PTY."""

    def __init__(
        self,
        cwd: pathlib.Path,
        env: dict[str, str],
        cols: int,
        rows: int,
        shell: str | None = None,
    ) -> None:
        self.cwd = cwd
        self.env = env
        self.cols = cols
        self.rows = rows
        self.shell = shell
        self._closed = False
        self._win_proc: Any = None
        self._posix_proc: subprocess.Popen[bytes] | None = None
        self._posix_master_fd: int | None = None

    def start(self) -> None:
        if sys.platform == "win32":
            from winpty import PtyProcess  # type: ignore[import-untyped]

            cmd = [self.shell] if self.shell else ["powershell.exe", "-NoLogo", "-NoProfile"]
            self._win_proc = PtyProcess.spawn(
                cmd,
                cwd=str(self.cwd),
                env=self.env,
                dimensions=(self.rows, self.cols),
            )
            return

        import fcntl
        import pty
        import struct
        import termios

        master_fd, slave_fd = pty.openpty()
        winsize = struct.pack("HHHH", self.rows, self.cols, 0, 0)
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)

        cmd = [self.shell] if self.shell else ["bash", "--noprofile", "--norc"]
        self._posix_proc = subprocess.Popen(
            cmd,
            cwd=str(self.cwd),
            env=self.env,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            preexec_fn=os.setsid,
            close_fds=True,
        )
        os.close(slave_fd)
        self._posix_master_fd = master_fd

    def read_chunk(self, size: int = 4096) -> str:
        if self._closed:
            return ""
        if sys.platform == "win32":
            if self._win_proc is None:
                return ""
            data = self._win_proc.read(size)
            if isinstance(data, bytes):
                return data.decode("utf-8", errors="replace")
            return str(data)

        if self._posix_master_fd is None:
            return ""
        raw = os.read(self._posix_master_fd, size)
        return raw.decode("utf-8", errors="replace")

    def write(self, data: str) -> None:
        if self._closed or not data:
            return
        if sys.platform == "win32":
            if self._win_proc is not None:
                self._win_proc.write(data)
            return
        if self._posix_master_fd is not None:
            os.write(self._posix_master_fd, data.encode("utf-8"))

    def resize(self, cols: int, rows: int) -> None:
        if self._closed or cols <= 0 or rows <= 0:
            return
        self.cols = cols
        self.rows = rows
        if sys.platform == "win32":
            if self._win_proc is not None:
                self._win_proc.setwinsize(rows, cols)
            return
        if self._posix_master_fd is not None:
            import fcntl
            import struct
            import termios

            winsize = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(self._posix_master_fd, termios.TIOCSWINSZ, winsize)

    def terminate(self) -> None:
        if self._closed:
            return
        self._closed = True
        if sys.platform == "win32":
            if self._win_proc is not None:
                with suppress(OSError, RuntimeError, EOFError):
                    self._win_proc.terminate(force=True)
                self._win_proc = None
            return

        if self._posix_proc is not None:
            try:
                pgid = os.getpgid(self._posix_proc.pid)
                os.killpg(pgid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                with suppress(OSError, ProcessLookupError):
                    self._posix_proc.terminate()
            self._posix_proc = None
        if self._posix_master_fd is not None:
            with suppress(OSError):
                os.close(self._posix_master_fd)
            self._posix_master_fd = None


def build_pty_env(cwd: pathlib.Path) -> dict[str, str]:
    """Construct clean terminal environment with repo venv on PATH."""
    env = os.environ.copy()
    venv_bin = REPO_ROOT / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
    path_entries = [str(venv_bin)] if venv_bin.exists() else []
    existing_path = env.get("PATH", "")
    if existing_path:
        path_entries.append(existing_path)
    env["PATH"] = os.pathsep.join(path_entries)
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["OPENDV_PROJECT_ROOT"] = str(cwd)
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


_ALLOWED_VENDOR_ASSETS: dict[str, tuple[pathlib.Path, str]] = {
    "xterm/css/xterm.css": (
        VENDOR_ROOT / "xterm" / "css" / "xterm.css",
        "text/css; charset=utf-8",
    ),
    "xterm/lib/xterm.mjs": (
        VENDOR_ROOT / "xterm" / "lib" / "xterm.mjs",
        "application/javascript; charset=utf-8",
    ),
    "addon-fit/lib/addon-fit.mjs": (
        VENDOR_ROOT / "addon-fit" / "lib" / "addon-fit.mjs",
        "application/javascript; charset=utf-8",
    ),
}


def create_app(
    cwd: pathlib.Path,
    out_dir: pathlib.Path,
    cols: int = 132,
    rows: int = 38,
    shell: str | None = None,
) -> FastAPI:
    """Build the FastAPI application with lifecycle tracking for active PTYs."""
    active_ptys: set[PtyBackend] = set()
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_log_path = out_dir / "pty_raw.log"

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        for pty_proc in list(active_ptys):
            pty_proc.terminate()
            active_ptys.discard(pty_proc)

    app = FastAPI(title="Open-DV Real Web-TTY Server", lifespan=lifespan)

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"ok": True, "cwd": str(cwd), "platform": sys.platform})

    @app.get("/")
    async def index() -> FileResponse:
        if not HTML_PATH.exists():
            raise HTTPException(status_code=404, detail="Missing Web-TTY page")
        return FileResponse(HTML_PATH, media_type="text/html; charset=utf-8")

    @app.get("/vendor/{filepath:path}")
    async def vendor_asset(filepath: str) -> FileResponse:
        entry = _ALLOWED_VENDOR_ASSETS.get(filepath)
        if entry is None:
            raise HTTPException(status_code=404, detail="Unknown vendor asset")
        asset_path, media_type = entry
        if not asset_path.is_file():
            raise HTTPException(status_code=404, detail="Unknown vendor asset")
        return FileResponse(asset_path, media_type=media_type)

    @app.websocket("/ws")
    async def terminal_ws(ws: WebSocket) -> None:
        await ws.accept()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        env = build_pty_env(cwd)
        pty_proc = PtyBackend(cwd=cwd, env=env, cols=cols, rows=rows, shell=shell)
        pty_proc.start()
        active_ptys.add(pty_proc)
        session_t0 = time.monotonic()

        log_lock = threading.Lock()
        log_fp = raw_log_path.open("w", encoding="utf-8", errors="replace")

        def reader_thread() -> None:
            try:
                while True:
                    chunk = pty_proc.read_chunk(4096)
                    if not chunk:
                        break
                    elapsed = time.monotonic() - session_t0
                    with log_lock:
                        log_fp.write(f"\n--- [{elapsed:8.3f}s] ---\n{chunk}")
                        log_fp.flush()
                    loop.call_soon_threadsafe(queue.put_nowait, chunk)
            except (OSError, EOFError, RuntimeError):
                pass
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=reader_thread, name="pty-reader", daemon=True).start()

        async def sender_loop() -> None:
            while True:
                item = await queue.get()
                if item is None:
                    break
                await ws.send_text(json.dumps({"type": "output", "data": item}))

        async def receiver_loop() -> None:
            while True:
                raw_msg = await ws.receive_text()
                try:
                    msg = json.loads(raw_msg)
                except json.JSONDecodeError:
                    pty_proc.write(raw_msg)
                    continue
                msg_type = msg.get("type")
                if msg_type == "input":
                    pty_proc.write(str(msg.get("data", "")))
                elif msg_type == "resize":
                    new_cols = int(msg.get("cols", cols))
                    new_rows = int(msg.get("rows", rows))
                    pty_proc.resize(new_cols, new_rows)

        sender_task = asyncio.create_task(sender_loop())
        receiver_task = asyncio.create_task(receiver_loop())
        try:
            done, pending = await asyncio.wait(
                [sender_task, receiver_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        finally:
            pty_proc.terminate()
            active_ptys.discard(pty_proc)
            with log_lock, suppress(OSError):
                log_fp.close()

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the cross-platform Web-TTY server.")
    parser.add_argument("--cwd", type=pathlib.Path, required=True, help="Demo workspace directory.")
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=DEFAULT_OUT_DIR,
        help="Output directory for pty_raw.log.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--cols", type=int, default=132)
    parser.add_argument("--rows", type=int, default=38)
    parser.add_argument("--shell", default=None, help="Optional shell executable override.")
    args = parser.parse_args()

    cwd = args.cwd.resolve()
    cwd.mkdir(parents=True, exist_ok=True)
    app = create_app(
        cwd=cwd,
        out_dir=args.out_dir.resolve(),
        cols=args.cols,
        rows=args.rows,
        shell=args.shell,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
