# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

from erpforge.mcp.server import create_server
from erpforge.mcp.tools import TOOL_NAMES, dispatch_tool, list_tool_specs


def test_tool_registration_names() -> None:
    specs = list_tool_specs()
    names = {s["name"] for s in specs}
    assert set(TOOL_NAMES) == names
    for spec in specs:
        assert "inputSchema" in spec
        assert spec["inputSchema"]["type"] == "object"


def test_mcp_server_registers_tools() -> None:
    server = create_server()
    assert hasattr(server, "_tool_manager")
    tools = server._tool_manager.list_tools()  # noqa: SLF001
    registered = {t.name for t in tools}
    for name in TOOL_NAMES:
        assert name in registered, f"missing tool {name}"


def test_dispatch_shell_guardrail(hipaa_tenant_yaml: Path) -> None:
    result = dispatch_tool(
        "erp_shell",
        {
            "tenant_yaml": str(hipaa_tenant_yaml),
            "code": "print(1)",
            "environment": "production",
            "dry_run": True,
        },
    )
    assert result["ok"] is False
    assert "production" in result["error"].lower() or result.get("type") == "GuardrailViolation"


def test_dispatch_staging_and_test_dry_run(hipaa_tenant_yaml: Path) -> None:
    create = dispatch_tool(
        "staging_create",
        {"tenant_yaml": str(hipaa_tenant_yaml), "dry_run": True},
    )
    assert create["ok"] is True
    assert create["dry_run"] is True

    test = dispatch_tool(
        "erp_test",
        {
            "tenant_yaml": str(hipaa_tenant_yaml),
            "modules": ["base"],
            "dry_run": True,
        },
    )
    assert test["ok"] is True
    assert test["passed"] >= 1


def test_dispatch_deploy_promote_dry_run(hipaa_tenant_yaml: Path) -> None:
    result = dispatch_tool(
        "deploy_promote",
        {
            "tenant_yaml": str(hipaa_tenant_yaml),
            "image_uri": "example.com/erp:sha",
            "dry_run": True,
        },
    )
    assert result["ok"] is True
    assert result["path"] == "workflow_dispatch"
    assert result["allow_prod_write"] is False


def test_dispatch_erp_logs_prod_redaction(hipaa_tenant_yaml: Path) -> None:
    # Use command path via fetch — dispatch doesn't take sample_lines;
    # staging dry-run sample is fine; separately covered in guardrail tests.
    result = dispatch_tool(
        "erp_logs",
        {
            "tenant_yaml": str(hipaa_tenant_yaml),
            "environment": "production",
            "dry_run": True,
        },
    )
    assert result["ok"] is True
    assert result["redacted"] is True


def test_unknown_tool() -> None:
    result = dispatch_tool("not_a_tool", {})
    assert result["ok"] is False
