"""Pytest fixtures and strict host isolation for opaque-box `tests/e2e_project/` tests."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.e2e_project._e2e_harness import (
    CliRunResult,
    open_rest_client,
    run_cli_fast,
    run_cli_subproc,
)

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
SRC_DIR: Path = REPO_ROOT / "src"
PUBLIC_AM_DIR: Path = REPO_ROOT / "data" / "public_am"
PUBLIC_PARSING_DIR: Path = REPO_ROOT / "tests" / "parsing" / "fixtures_public"
GOLDEN_BUNDLE_V2: Path = REPO_ROOT / "tests" / "golden_v2" / "am_core_bundle.core.opendv.zip"


def _snapshot_dir_mtimes(directory: Path | None) -> dict[str, float]:
    if directory is None or not directory.exists():
        return {}
    return {
        str(p.relative_to(directory)): p.stat().st_mtime
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def _build_pythonpath(existing: str | None) -> str:
    src_str = str(SRC_DIR)
    if not existing:
        return src_str
    parts = [p for p in existing.split(os.pathsep) if p]
    if src_str in parts:
        return existing
    return f"{src_str}{os.pathsep}{existing}"


@dataclass(frozen=True, slots=True)
class E2EProjectWorkspace:
    """Isolated per-test filesystem and environment boundary for opaque-box E2E tests."""

    root: Path
    workspace: Path
    opendv_home: Path
    user_state: Path
    state_dir: Path
    roaming_dir: Path
    host_home_opendv: Path
    host_localappdata_opendv: Path | None
    initial_home_mtimes: dict[str, float]
    initial_localappdata_mtimes: dict[str, float]

    def subprocess_env(
        self,
        extra: Mapping[str, str] | None = None,
        *,
        workspace_roots: Sequence[Path] | None = None,
        agy_bin: str | Path | None = None,
        include_api_url: bool = False,
    ) -> dict[str, str]:
        """Return subprocess environment isolated from host user state and keyrings."""
        roots = (
            (self.workspace, self.root, REPO_ROOT)
            if workspace_roots is None
            else tuple(workspace_roots)
        )
        env = dict(os.environ)
        if not include_api_url:
            env.pop("OPENDV_API_URL", None)
        env.update(
            {
                "OPENDV_HOME": str(self.opendv_home),
                "LOCALAPPDATA": str(self.user_state),
                "APPDATA": str(self.roaming_dir),
                "USERPROFILE": str(self.user_state),
                "HOME": str(self.user_state),
                "XDG_STATE_HOME": str(self.user_state),
                "OPENDV_WORKSPACE_ROOTS": os.pathsep.join(str(p) for p in roots),
                "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
                "OPENDV_AGY_CLI_BIN": (
                    str(agy_bin)
                    if agy_bin is not None
                    else os.environ.get("OPENDV_AGY_CLI_BIN", "disabled")
                ),
                "PYTHONPATH": _build_pythonpath(env.get("PYTHONPATH")),
            }
        )
        if extra:
            env.update(extra)
        return env

    def project_dir(self, project_id: str) -> Path:
        """Return on-disk durable project directory `<OPENDV_HOME>/projects/<project_id>`."""
        return self.opendv_home / "projects" / project_id

    def project_sqlite(self, project_id: str) -> Path:
        """Return durable per-project SQLite file path."""
        return self.project_dir(project_id) / "project.sqlite"

    def runtime_sqlite(self) -> Path:
        """Return volatile workspace coordination SQLite file path."""
        return self.opendv_home / ".runtime" / "runtime.sqlite"

    def runtime_project_dir(self, project_id: str) -> Path:
        """Return volatile per-project runtime directory."""
        return self.opendv_home / ".runtime" / "projects" / project_id

    def assert_host_opendv_unmodified(self) -> None:
        """Verify host `~/.opendv` and `LOCALAPPDATA/opendv` mtimes were never modified."""
        assert _snapshot_dir_mtimes(self.host_home_opendv) == self.initial_home_mtimes, (
            f"Host {self.host_home_opendv} was modified during isolated E2E test"
        )
        assert (
            _snapshot_dir_mtimes(self.host_localappdata_opendv)
            == self.initial_localappdata_mtimes
        ), f"Host {self.host_localappdata_opendv} was modified during isolated E2E test"


@pytest.fixture
def e2e_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[E2EProjectWorkspace]:
    """Create a strictly host-isolated workspace and assert host user state is untouched."""
    host_home_opendv = Path.home() / ".opendv"
    raw_localappdata = os.environ.get("LOCALAPPDATA")
    host_localappdata_opendv = (
        Path(raw_localappdata) / "opendv" if raw_localappdata else None
    )
    initial_home_mtimes = _snapshot_dir_mtimes(host_home_opendv)
    initial_localappdata_mtimes = _snapshot_dir_mtimes(host_localappdata_opendv)

    workspace = tmp_path / "ws"
    opendv_home = workspace / ".opendv"
    user_state = tmp_path / "user_state"
    state_dir = user_state / "opendv"
    roaming_dir = user_state / "Roaming"
    for folder in (workspace, state_dir, roaming_dir):
        folder.mkdir(parents=True, exist_ok=True)

    ws_roots = os.pathsep.join((str(workspace), str(tmp_path), str(REPO_ROOT)))
    monkeypatch.setenv("OPENDV_HOME", str(opendv_home))
    monkeypatch.setenv("LOCALAPPDATA", str(user_state))
    monkeypatch.setenv("APPDATA", str(roaming_dir))
    monkeypatch.setenv("USERPROFILE", str(user_state))
    monkeypatch.setenv("HOME", str(user_state))
    monkeypatch.setenv("XDG_STATE_HOME", str(user_state))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", ws_roots)
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", "disabled")
    monkeypatch.delenv("OPENDV_API_URL", raising=False)
    monkeypatch.chdir(workspace)

    isolated = E2EProjectWorkspace(
        root=tmp_path,
        workspace=workspace,
        opendv_home=opendv_home,
        user_state=user_state,
        state_dir=state_dir,
        roaming_dir=roaming_dir,
        host_home_opendv=host_home_opendv,
        host_localappdata_opendv=host_localappdata_opendv,
        initial_home_mtimes=initial_home_mtimes,
        initial_localappdata_mtimes=initial_localappdata_mtimes,
    )
    yield isolated
    isolated.assert_host_opendv_unmodified()


@pytest.fixture
def rest_client(e2e_ws: E2EProjectWorkspace) -> Iterator[TestClient]:
    """Provide an in-process FastAPI TestClient with clean lifespan shutdown."""
    with open_rest_client(e2e_ws) as client:
        yield client


@pytest.fixture
def cli_subproc(e2e_ws: E2EProjectWorkspace) -> Callable[..., CliRunResult]:
    """Return a subprocess CLI runner bound to `e2e_ws`."""

    def _run(args: Sequence[str], **kwargs: object) -> CliRunResult:
        return run_cli_subproc(e2e_ws, args, **kwargs)  # type: ignore[arg-type]

    return _run


@pytest.fixture
def cli_fast(e2e_ws: E2EProjectWorkspace) -> Callable[..., CliRunResult]:
    """Return an in-process Typer CliRunner bound to `e2e_ws`."""

    def _run(args: Sequence[str], **kwargs: object) -> CliRunResult:
        return run_cli_fast(e2e_ws, args, **kwargs)  # type: ignore[arg-type]

    return _run
