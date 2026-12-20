"""Integration tests for `opendv skills`, `opendv model spec --part skill/--topic`, and MCP."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ResourceError
from typer.testing import CliRunner

from opendv.cli.main import app
from opendv.cli.mcp_stdio import create_mcp_stdio_server
from opendv.modeling._skill_refs import PUBLIC_SKILL_NAMES
from opendv.models import ErrorCode, ProblemDetails


def test_cli_model_spec_skill_and_topic() -> None:
    """`opendv --json model spec --part skill` and `--topic` return structured skill docs."""
    runner = CliRunner()

    res_skill = runner.invoke(app, ["--json", "model", "spec", "--part", "skill"])
    assert res_skill.exit_code == 0, res_skill.output
    env_skill = json.loads(res_skill.output)
    assert env_skill["ok"] is True
    data_skill = env_skill["data"]
    assert data_skill["part"] == "skill"
    assert data_skill["skill_name"] == "data-vault-2-modeling"
    assert "worked-examples.md" in data_skill["skill_references"]
    assert "# Data Vault 2.0 Reasoning & Modeling" in data_skill["skill_markdown"]
    assert data_skill["schemas"] == {}

    res_topic = runner.invoke(app, ["--json", "model", "spec", "--topic", "DV-DYN-004"])
    assert res_topic.exit_code == 0, res_topic.output
    env_topic = json.loads(res_topic.output)
    assert env_topic["data"]["part"] == "skill"
    assert env_topic["data"]["topic"] == "DV-DYN-004"
    assert "DV-DYN-004" in env_topic["data"]["topic_markdown"]

    res_scen = runner.invoke(app, ["--json", "model", "spec", "--topic", "scenario:b"])
    assert res_scen.exit_code == 0, res_scen.output
    assert json.loads(res_scen.output)["data"]["topic"] == "scenario:b"

    res_bad = runner.invoke(app, ["--json", "model", "spec", "--topic", "NO_SUCH_TOPIC"])
    assert res_bad.exit_code == 3
    err_env = json.loads(res_bad.output)
    assert err_env["ok"] is False
    assert err_env["error_code"] == ErrorCode.RESOURCE_NOT_FOUND


def test_cli_skills_list_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`opendv skills list` and `opendv skills export` validate inputs and fail closed."""
    runner = CliRunner()
    monkeypatch.chdir(tmp_path)

    res_list = runner.invoke(app, ["--json", "skills", "list"])
    assert res_list.exit_code == 0, res_list.output
    list_env = json.loads(res_list.output)
    assert [item["name"] for item in list_env["data"]] == list(PUBLIC_SKILL_NAMES)
    assert len(PUBLIC_SKILL_NAMES) == 8

    out_dir = tmp_path / "exported_skills"
    res_exp = runner.invoke(app, ["--json", "skills", "export", "--dir", str(out_dir)])
    assert res_exp.exit_code == 0, res_exp.output
    exp_data = json.loads(res_exp.output)["data"]
    assert exp_data["exported_skills"] == list(PUBLIC_SKILL_NAMES)
    assert (out_dir / "opendv-copilot" / "SKILL.md").is_file()
    assert (out_dir / "opendv-constraints" / "SKILL.md").is_file()
    assert (out_dir / "opendv-scoring" / "SKILL.md").is_file()
    assert (out_dir / "opendv-conformance" / "SKILL.md").is_file()
    assert (
        out_dir / "opendv-copilot" / "references" / "steward-holds-and-peeks.md"
    ).is_file()
    assert (
        out_dir / "opendv-copilot" / "references" / "result-presentation-templates.md"
    ).is_file()
    assert (out_dir / "data-vault-2-modeling" / "SKILL.md").is_file()
    assert (
        out_dir / "data-vault-2-modeling" / "references" / "worked-examples.md"
    ).is_file()
    assert (out_dir / "opendv-modeling" / "SKILL.md").is_file()

    # Without --force, overwrite is refused atomically
    res_dup = runner.invoke(app, ["--json", "skills", "export", "--dir", str(out_dir)])
    assert res_dup.exit_code == 2
    assert json.loads(res_dup.output)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # With --force and --skill filter, overwrite succeeds
    res_force = runner.invoke(
        app,
        [
            "--json",
            "skills",
            "export",
            "--dir",
            str(out_dir),
            "--skill",
            "data-vault-2-modeling",
            "--force",
        ],
    )
    assert res_force.exit_code == 0, res_force.output

    # --target claude writes into .claude/skills under cwd
    res_claude = runner.invoke(
        app,
        ["--json", "skills", "export", "--target", "claude", "--skill", "data-vault-2-modeling"],
    )
    assert res_claude.exit_code == 0, res_claude.output
    assert (tmp_path / ".claude" / "skills" / "data-vault-2-modeling" / "SKILL.md").is_file()


def test_cli_skills_export_rejects_symlink_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Export refuses symlinked/junction destinations cleanly."""
    from tests.helpers import create_dir_link, remove_dir_link

    _ = monkeypatch
    real_target = tmp_path / "real_dir"
    real_target.mkdir()
    link_dir = tmp_path / "link_dir"
    create_dir_link(link_dir, real_target)
    try:
        runner = CliRunner()
        res = runner.invoke(app, ["--json", "skills", "export", "--dir", str(link_dir)])
        assert res.exit_code != 0
        assert json.loads(res.output)["ok"] is False
    finally:
        remove_dir_link(link_dir)


def test_mcp_skills_resources_and_fail_closed_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`opendv mcp serve` exposes concrete + templated read-only opendv://skills/... URIs."""
    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "home"))
    state_root = tmp_path / "state"
    ws = tmp_path / "ws"
    ws.mkdir()

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            workspace_root=ws,
            state_dir=state_root,
        )
        resources = await srv.list_resources()
        uris = {str(r.uri) for r in resources}
        assert "opendv://skills/data-vault-2-modeling" in uris

        main_skill = list(await srv.read_resource("opendv://skills/data-vault-2-modeling"))
        assert "# Data Vault 2.0 Reasoning & Modeling" in main_skill[0].content

        ref_doc = list(
            await srv.read_resource(
                "opendv://skills/data-vault-2-modeling/references/scenarios-and-options.md"
            )
        )
        assert "Summary Decision Matrix" in ref_doc[0].content

        with pytest.raises(ResourceError) as exc_missing:
            await srv.read_resource("opendv://skills/not-a-skill")
        assert (
            ProblemDetails.model_validate_json(str(exc_missing.value)).error_code
            == ErrorCode.RESOURCE_NOT_FOUND
        )

        for bad_ref in ("..evil.md", "not-markdown.txt"):
            with pytest.raises(ResourceError) as exc_trav:
                await srv.read_resource(
                    f"opendv://skills/data-vault-2-modeling/references/{bad_ref}"
                )
            assert (
                ProblemDetails.model_validate_json(str(exc_trav.value)).error_code
                == ErrorCode.SYNTAX_INVALID_ARGUMENT
            )

    asyncio.run(_run())
