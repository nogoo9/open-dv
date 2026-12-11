"""Shared wheel and sdist verification for CI and tag releases."""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

EXPECTED_TIKTOKEN_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
BPE_REL_PATH = "opendv/_tiktoken_data/9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
REQUIRED_STATIC_FILES = (
    "api/static/index.html",
    "api/static/assets/tokens.css",
    "api/static/assets/elk-worker.js",
    "api/static/assets/guide/intro.json",
    "api/static/assets/guide/whitepaper.json",
    "api/static/assets/guide/glossary.json",
)
REQUIRED_GROUNDING_AND_PACK_FILES = (
    "grounding/kernel/iso_codes.json",
    "grounding/providers/fibo/fibo-core-pack.json",
    "grounding/providers/fibo/fibo_calibration.json",
    "grounding/providers/glossary/example_glossary.yaml",
    "agents/packs/dv2-modeling-guide.md",
)
_SKIP_DIR_NAMES = frozenset({"__pycache__", ".git"})
_SKIP_FILE_NAMES = frozenset({".DS_Store"})
_SKIP_SUFFIXES = (".pyc", ".pyo", ".pyd")
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_single_archive(pattern: str, label: str) -> Path:
    """Resolve an exact archive path or wildcard glob to a single file."""
    candidate = Path(pattern)
    if candidate.is_file():
        return candidate.resolve()

    raw_matches = glob.glob(pattern)
    resolved = sorted({Path(match).resolve() for match in raw_matches if Path(match).is_file()})
    if len(resolved) != 1:
        raise ValueError(
            f"Expected exactly 1 {label} file matching '{pattern}', found {len(resolved)}: "
            f"{[str(p) for p in resolved]}"
        )
    return resolved[0]


def _should_skip_rel(rel_parts: tuple[str, ...]) -> bool:
    if any(part in _SKIP_DIR_NAMES for part in rel_parts[:-1]):
        return True
    name = rel_parts[-1]
    return name in _SKIP_FILE_NAMES or name.endswith(_SKIP_SUFFIXES)


def _iter_tree_files(base_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(base_dir.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(base_dir).parts
        if _should_skip_rel(rel_parts):
            continue
        files.append(path)
    return files


def _verify_wheel_archive(
    wheel_path: Path,
    repo_root: Path,
    wheel_cfg: dict[str, object],
) -> None:
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())

        force_include = wheel_cfg.get("force-include")
        if isinstance(force_include, dict):
            for src_rel_str, dest_prefix in force_include.items():
                if not isinstance(src_rel_str, str) or not isinstance(dest_prefix, str):
                    continue
                src_path = repo_root / src_rel_str
                if src_path.is_dir():
                    for file_path in _iter_tree_files(src_path):
                        rel_posix = file_path.relative_to(src_path).as_posix()
                        expected = f"{dest_prefix.rstrip('/')}/{rel_posix}"
                        if expected not in names:
                            raise AssertionError(f"Missing wheel force-include entry: {expected}")
                elif src_path.is_file():
                    if dest_prefix not in names:
                        raise AssertionError(f"Missing wheel force-include file: {dest_prefix}")
                else:
                    raise AssertionError(f"Missing pyproject force-include source: {src_path}")

        for rel in REQUIRED_STATIC_FILES:
            target = f"opendv/{rel}"
            if target not in names:
                raise AssertionError(f"Missing static UI file in wheel: {target}")

        js_bundles = sorted(
            n for n in names if n.startswith("opendv/api/static/assets/") and n.endswith(".js")
        )
        if len(js_bundles) < 2:
            raise AssertionError(f"Expected >= 2 JS assets in wheel, got {js_bundles}")

        fonts = sorted(
            n
            for n in names
            if n.startswith("opendv/api/static/assets/fonts/") and n.endswith(".woff2")
        )
        if len(fonts) != 4:
            raise AssertionError(f"Expected 4 woff2 fonts in wheel, got {fonts}")

        if BPE_REL_PATH not in names:
            raise AssertionError(f"Missing bundled tiktoken BPE in wheel: {BPE_REL_PATH}")
        actual_sha = _sha256_bytes(zf.read(BPE_REL_PATH))
        if actual_sha != EXPECTED_TIKTOKEN_SHA256:
            raise AssertionError(
                f"Wheel tiktoken BPE SHA-256 mismatch: {actual_sha} != {EXPECTED_TIKTOKEN_SHA256}"
            )

        for rel in REQUIRED_GROUNDING_AND_PACK_FILES:
            target = f"opendv/{rel}"
            if target not in names:
                raise AssertionError(f"Missing package resource in wheel: {target}")

        packs = sorted(
            n
            for n in names
            if n.startswith("opendv/agents/packs/") and n.endswith("/SKILL.md")
        )
        if len(packs) != 6:
            raise AssertionError(f"Expected 6 SKILL.md packs in wheel, got {len(packs)}: {packs}")


def _verify_sdist_archive(
    sdist_path: Path,
    repo_root: Path,
    sdist_cfg: dict[str, object],
) -> None:
    with tarfile.open(sdist_path, "r:gz") as tf:
        members = tf.getmembers()
        file_names = {m.name for m in members if m.isfile()}
        prefixes = {name.split("/", 1)[0] for name in file_names if "/" in name}
        if len(prefixes) != 1:
            raise AssertionError(f"Expected single root prefix in sdist, got {sorted(prefixes)}")
        prefix = next(iter(prefixes))

        only_include = sdist_cfg.get("only-include")
        if isinstance(only_include, list):
            for entry in only_include:
                if not isinstance(entry, str):
                    continue
                disk_path = repo_root / entry
                if disk_path.is_dir():
                    for file_path in _iter_tree_files(disk_path):
                        rel_posix = file_path.relative_to(repo_root).as_posix()
                        expected = f"{prefix}/{rel_posix}"
                        if expected not in file_names:
                            raise AssertionError(f"Missing sdist only-include entry: {expected}")
                elif disk_path.is_file():
                    expected = f"{prefix}/{Path(entry).as_posix()}"
                    if expected not in file_names:
                        raise AssertionError(f"Missing sdist only-include file: {expected}")
                else:
                    raise AssertionError(f"Missing pyproject sdist include path: {disk_path}")

        src_prefix = f"{prefix}/src/opendv"
        for rel in (*REQUIRED_STATIC_FILES, *REQUIRED_GROUNDING_AND_PACK_FILES):
            expected = f"{src_prefix}/{rel}"
            if expected not in file_names:
                raise AssertionError(f"Missing resource in sdist: {expected}")

        js_bundles = sorted(
            n
            for n in file_names
            if n.startswith(f"{src_prefix}/api/static/assets/") and n.endswith(".js")
        )
        if len(js_bundles) < 2:
            raise AssertionError(f"Expected >= 2 JS assets in sdist, got {js_bundles}")

        fonts = sorted(
            n
            for n in file_names
            if n.startswith(f"{src_prefix}/api/static/assets/fonts/") and n.endswith(".woff2")
        )
        if len(fonts) != 4:
            raise AssertionError(f"Expected 4 woff2 fonts in sdist, got {fonts}")

        sdist_packs = sorted(
            n
            for n in file_names
            if n.startswith(f"{src_prefix}/agents/packs/") and n.endswith("/SKILL.md")
        )
        if len(sdist_packs) != 6:
            raise AssertionError(
                f"Expected 6 SKILL.md packs in sdist, got {len(sdist_packs)}: {sdist_packs}"
            )

        bpe_member_name = f"{prefix}/src/{BPE_REL_PATH}"
        if bpe_member_name not in file_names:
            raise AssertionError(f"Missing bundled tiktoken BPE in sdist: {bpe_member_name}")
        extracted = tf.extractfile(bpe_member_name)
        if extracted is None:
            raise AssertionError(f"Unable to read sdist member: {bpe_member_name}")
        actual_sha = _sha256_bytes(extracted.read())
        if actual_sha != EXPECTED_TIKTOKEN_SHA256:
            raise AssertionError(
                f"SDist tiktoken BPE SHA-256 mismatch: {actual_sha} != {EXPECTED_TIKTOKEN_SHA256}"
            )


def verify_archives(wheel_path: Path, sdist_path: Path, pyproject_path: Path) -> None:
    """Validate wheel and sdist contents against pyproject.toml and required assets."""
    config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    hatch_targets = config.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {})
    wheel_cfg = hatch_targets.get("wheel", {})
    sdist_cfg = hatch_targets.get("sdist", {})
    repo_root = pyproject_path.resolve().parent

    _verify_wheel_archive(wheel_path, repo_root, wheel_cfg)
    _verify_sdist_archive(sdist_path, repo_root, sdist_cfg)


def write_checksums(output_path: Path, artifacts: list[Path]) -> None:
    """Write canonical sorted SHA-256 checksums for built distribution archives."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"{_sha256_file(path)}  {path.name}"
        for path in sorted(artifacts, key=lambda item: item.name)
    ]
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _temp_base_dir() -> str | None:
    runner_temp = os.environ.get("RUNNER_TEMP", "").strip()
    if runner_temp:
        Path(runner_temp).mkdir(parents=True, exist_ok=True)
        return runner_temp
    return None


def _build_isolated_env(work_dir: Path, venv_bin: Path) -> dict[str, str]:
    env = dict(os.environ)
    tiktoken_dir = work_dir / "tiktoken_cache"
    tiktoken_dir.mkdir(parents=True, exist_ok=True)
    env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"
    env["OPENDV_HOME"] = str(work_dir / "opendv_home")
    env["XDG_STATE_HOME"] = str(work_dir / "state")
    env["LOCALAPPDATA"] = str(work_dir / "state")
    env["TIKTOKEN_CACHE_DIR"] = str(tiktoken_dir)
    env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = "127.0.0.1,localhost,::1"
    return env


def _create_isolated_venv(work_dir: Path, archive_path: Path) -> tuple[Path, Path, Path]:
    venv_dir = work_dir / "venv"
    subprocess.run(
        ["uv", "venv", str(venv_dir), "--python", sys.executable],
        check=True,
        cwd=work_dir,
    )
    win_py = venv_dir / "Scripts" / "python.exe"
    if win_py.is_file():
        venv_bin = venv_dir / "Scripts"
        venv_py = win_py
        opendv_exe = venv_bin / "opendv.exe"
    else:
        venv_bin = venv_dir / "bin"
        venv_py = venv_bin / "python"
        opendv_exe = venv_bin / "opendv"

    subprocess.run(
        ["uv", "pip", "install", "--python", str(venv_py), str(archive_path)],
        check=True,
        cwd=work_dir,
    )
    return venv_bin, venv_py, opendv_exe


def _run_cli_json(
    opendv_exe: Path,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
) -> dict[str, object]:
    proc = subprocess.run(
        [str(opendv_exe), "--json", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    parsed = json.loads(proc.stdout)
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        raise AssertionError(f"CLI command {args} returned invalid envelope: {proc.stdout}")
    return parsed


def _run_wheel_smoke_test(wheel_path: Path) -> None:
    with tempfile.TemporaryDirectory(
        prefix="opendv_wheel_smoke_",
        dir=_temp_base_dir(),
    ) as tmp_str:
        work_dir = Path(tmp_str)
        venv_bin, venv_py, opendv_exe = _create_isolated_venv(work_dir, wheel_path)
        env = _build_isolated_env(work_dir, venv_bin)

        subprocess.run([str(opendv_exe), "--help"], cwd=work_dir, env=env, check=True)
        _run_cli_json(opendv_exe, ["doctor"], cwd=work_dir, env=env)

        agents_resp = _run_cli_json(opendv_exe, ["agents", "list"], cwd=work_dir, env=env)
        agents_data = agents_resp.get("data")
        if not isinstance(agents_data, list) or len(agents_data) != 6:
            raise AssertionError(f"Expected 6 agents from wheel CLI, got {agents_data!r}")

        skills_resp = _run_cli_json(opendv_exe, ["skills", "list"], cwd=work_dir, env=env)
        skills_data = skills_resp.get("data")
        if not isinstance(skills_data, list) or len(skills_data) != 4:
            raise AssertionError(f"Expected 4 skills from wheel CLI, got {skills_data!r}")

        prefs_resp = _run_cli_json(
            opendv_exe,
            ["model", "spec", "--part", "preferences"],
            cwd=work_dir,
            env=env,
        )
        prefs_data = prefs_resp.get("data")
        if not isinstance(prefs_data, dict) or "preferences" not in prefs_data:
            raise AssertionError(f"Missing preferences spec from wheel CLI: {prefs_resp!r}")

        skill_resp = _run_cli_json(
            opendv_exe,
            ["model", "spec", "--part", "skill"],
            cwd=work_dir,
            env=env,
        )
        skill_data = skill_resp.get("data")
        if (
            not isinstance(skill_data, dict)
            or skill_data.get("skill_name") != "data-vault-2-modeling"
            or not skill_data.get("skill_markdown")
        ):
            raise AssertionError(f"Invalid skill spec from wheel CLI: {skill_resp!r}")

        probe_code = """
from pathlib import Path
import opendv
from opendv._tiktoken import (
    count_cl100k_tokens,
    load_bundled_cl100k_encoding,
    resolve_cl100k_encoding,
)
from opendv.grounding.providers.fibo import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboReferenceOntologyLoader
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource

root = Path(opendv.__file__).parent
for rel in (
    "api/static/index.html",
    "_tiktoken_data/9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
    "grounding/kernel/iso_codes.json",
    "grounding/providers/fibo/fibo-core-pack.json",
    "grounding/providers/fibo/fibo_calibration.json",
    "grounding/providers/glossary/example_glossary.yaml",
    "schemas/v2/openapi.json",
):
    assert (root / rel).is_file(), f"Missing installed wheel file: {rel}"

assert FiboKnowledgeSource().calibration_params is not None
assert len(FiboReferenceOntologyLoader().search_candidates("Legal Entity", limit=1)) == 1
assert GlossaryKnowledgeSource().metadata.source_id == "glossary"

def _fail(_name: str) -> object:
    raise OSError("offline test")

enc = resolve_cl100k_encoding(primary_loader=_fail)
bundled = load_bundled_cl100k_encoding()
assert enc.encode("Data Vault 2.0") == bundled.encode("Data Vault 2.0")
assert count_cl100k_tokens("Data Vault 2.0") > 0
"""
        subprocess.run([str(venv_py), "-c", probe_code], cwd=work_dir, env=env, check=True)
        _run_serve_http_smoke(venv_py, work_dir=work_dir, env=env)


def _fetch_http(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    timeout: float = 5.0,
) -> tuple[int, bytes]:
    with opener.open(url, timeout=timeout) as resp:
        return int(resp.status), resp.read()


def _run_serve_http_smoke(
    venv_py: Path,
    *,
    work_dir: Path,
    env: dict[str, str],
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        serve_port = int(sock.getsockname()[1])

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proc = subprocess.Popen(
        [
            str(venv_py),
            "-m",
            "opendv.cli.main",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(serve_port),
        ],
        cwd=work_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        base = f"http://127.0.0.1:{serve_port}"
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout_b, stderr_b = proc.communicate(timeout=5)
                err_msg = (
                    stderr_b.decode("utf-8", errors="replace")
                    or stdout_b.decode("utf-8", errors="replace")
                )
                raise RuntimeError(f"opendv serve exited early ({proc.returncode}): {err_msg}")
            try:
                status, _ = _fetch_http(opener, f"{base}/api/v1/health", timeout=2.0)
                if status == 200:
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.3)
        else:
            raise RuntimeError("opendv serve failed to become healthy within 25s")

        status, html_bytes = _fetch_http(opener, f"{base}/")
        html_text = html_bytes.decode("utf-8")
        if status != 200 or '<div id="root">' not in html_text:
            raise AssertionError("Served index.html missing root mount point")

        js_match = re.search(r'/assets/[^"\']+\.js', html_text)
        if js_match is None:
            raise AssertionError("Served index.html missing compiled JS asset reference")

        for rel_url, min_len in (
            ("/assets/tokens.css", 100),
            ("/assets/guide/intro.json", 20),
            ("/assets/guide/whitepaper.json", 20),
            ("/assets/guide/glossary.json", 20),
            (js_match.group(0), 100),
        ):
            asset_status, asset_bytes = _fetch_http(opener, f"{base}{rel_url}")
            if asset_status != 200 or len(asset_bytes) <= min_len:
                raise AssertionError(f"Asset smoke check failed for {rel_url}")

        doc_status, doc_bytes = _fetch_http(opener, f"{base}/api/v1/system/doctor")
        if doc_status != 200 or not isinstance(json.loads(doc_bytes.decode("utf-8")), dict):
            raise AssertionError("Doctor endpoint smoke check failed")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _run_sdist_smoke_test(sdist_path: Path) -> None:
    with tempfile.TemporaryDirectory(
        prefix="opendv_sdist_smoke_",
        dir=_temp_base_dir(),
    ) as tmp_str:
        work_dir = Path(tmp_str)
        venv_bin, venv_py, opendv_exe = _create_isolated_venv(work_dir, sdist_path)
        env = _build_isolated_env(work_dir, venv_bin)

        _run_cli_json(opendv_exe, ["doctor"], cwd=work_dir, env=env)
        probe_code = """
from pathlib import Path
import opendv
from opendv._tiktoken import resolve_cl100k_encoding

root = Path(opendv.__file__).parent
assert (root / "api/static/index.html").is_file(), "Missing api/static/index.html from sdist"

def _fail(_name: str) -> object:
    raise OSError("offline test")

assert resolve_cl100k_encoding(primary_loader=_fail).encode("Data Vault 2.0")
"""
        subprocess.run([str(venv_py), "-c", probe_code], cwd=work_dir, env=env, check=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for distribution verification."""
    parser = argparse.ArgumentParser(description="Verify built open-dv-py wheel and sdist.")
    parser.add_argument("--wheel", required=True, help="Wheel file path or wildcard glob")
    parser.add_argument("--sdist", required=True, help="SDist .tar.gz path or wildcard glob")
    parser.add_argument(
        "--sdist-smoke",
        action="store_true",
        help="Install and smoke-test the sdist in a fresh isolated venv",
    )
    parser.add_argument(
        "--twine-check",
        action="store_true",
        help="Run twine check on wheel and sdist archives",
    )
    parser.add_argument(
        "--write-checksums",
        type=Path,
        default=None,
        help="Write SHA256SUMS.txt for resolved wheel and sdist",
    )
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=_REPO_ROOT / "pyproject.toml",
        help="Path to pyproject.toml manifest",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run archive verification, optional twine check, isolated venv smoke tests, & checksums."""
    args = parse_args(argv)
    try:
        wheel_path = resolve_single_archive(args.wheel, "wheel")
        sdist_path = resolve_single_archive(args.sdist, "sdist")
        verify_archives(wheel_path, sdist_path, args.pyproject)

        if args.twine_check:
            subprocess.run(
                [sys.executable, "-m", "twine", "check", str(wheel_path), str(sdist_path)],
                check=True,
            )

        _run_wheel_smoke_test(wheel_path)
        if args.sdist_smoke:
            _run_sdist_smoke_test(sdist_path)

        if args.write_checksums is not None:
            write_checksums(args.write_checksums, [wheel_path, sdist_path])
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Distribution verification failed: {exc}", file=sys.stderr)
        return 1

    print(f"Verified distribution archives cleanly: {wheel_path.name}, {sdist_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
