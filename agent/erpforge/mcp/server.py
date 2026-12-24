# SPDX-License-Identifier: Apache-2.0
"""stdio MCP server exposing erpforge blueprint tools."""

from __future__ import annotations

import json
from typing import Any

from erpforge.mcp.tools import TOOL_NAMES, dispatch_tool, list_tool_specs


def create_server() -> Any:
    """Build an MCPServer with all blueprint tools registered."""
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "The 'mcp' package is required for erpforge-mcp. "
            "Install with: pip install 'erpforge[mcp]'"
        ) from exc

    server = MCPServer(
        name="erpforge",
        version="0.1.0b0",
        instructions=(
            "Agent-native control plane for ErpForge. "
            "Always prefer neutralized staging. Shell is hard-refused on "
            "production. Production logs are always redacted. Deploy/rollback "
            "go through GitHub Actions workflow_dispatch only."
        ),
    )

    @server.tool(
        name="staging_create",
        description="Create neutralized staging via workflow_dispatch or script",
    )
    def staging_create(
        tenant_yaml: str = "tenant.yaml",
        dry_run: bool = True,
        repo: str | None = None,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "staging_create",
            {"tenant_yaml": tenant_yaml, "dry_run": dry_run, "repo": repo},
        )

    @server.tool(
        name="staging_refresh",
        description="Refresh staging from prod snapshot + neutralize PHI",
    )
    def staging_refresh(
        tenant_yaml: str = "tenant.yaml",
        dry_run: bool = True,
        repo: str | None = None,
        use_script: bool = False,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "staging_refresh",
            {
                "tenant_yaml": tenant_yaml,
                "dry_run": dry_run,
                "repo": repo,
                "use_script": use_script,
            },
        )

    @server.tool(
        name="erp_test",
        description="Run targeted module tests; returns JSON pass/fail summary",
    )
    def erp_test(
        tenant_yaml: str = "tenant.yaml",
        modules: list[str] | None = None,
        environment: str = "staging",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "erp_test",
            {
                "tenant_yaml": tenant_yaml,
                "modules": modules or ["all"],
                "environment": environment,
                "dry_run": dry_run,
            },
        )

    @server.tool(
        name="erp_logs",
        description="Fetch logs with mandatory production PII/PHI/secret redaction",
    )
    def erp_logs(
        tenant_yaml: str = "tenant.yaml",
        environment: str = "staging",
        log_group: str | None = None,
        filter_pattern: str | None = None,
        limit: int = 100,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "erp_logs",
            {
                "tenant_yaml": tenant_yaml,
                "environment": environment,
                "log_group": log_group,
                "filter_pattern": filter_pattern,
                "limit": limit,
                "dry_run": dry_run,
            },
        )

    @server.tool(
        name="erp_shell",
        description="odoo-bin shell on neutralized staging only (hard-refused on prod)",
    )
    def erp_shell(
        code: str,
        tenant_yaml: str = "tenant.yaml",
        environment: str = "staging",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "erp_shell",
            {
                "tenant_yaml": tenant_yaml,
                "code": code,
                "environment": environment,
                "dry_run": dry_run,
            },
        )

    @server.tool(
        name="deploy_promote",
        description="Promote to production via GitHub Actions workflow_dispatch",
    )
    def deploy_promote(
        tenant_yaml: str = "tenant.yaml",
        image_uri: str | None = None,
        repo: str | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "deploy_promote",
            {
                "tenant_yaml": tenant_yaml,
                "image_uri": image_uri,
                "repo": repo,
                "dry_run": dry_run,
            },
        )

    @server.tool(
        name="deploy_rollback",
        description="Rollback production via GitHub Actions workflow_dispatch",
    )
    def deploy_rollback(
        tenant_yaml: str = "tenant.yaml",
        previous_image_uri: str | None = None,
        repo: str | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return dispatch_tool(
            "deploy_rollback",
            {
                "tenant_yaml": tenant_yaml,
                "previous_image_uri": previous_image_uri,
                "repo": repo,
                "dry_run": dry_run,
            },
        )

    @server.tool(
        name="hipaa_audit",
        description="Evaluate HIPAA checklist against AWS account/tenant (mockable)",
    )
    def hipaa_audit_tool(
        tenant_yaml: str | None = None,
        db_instance_id: str | None = None,
        instance_id: str | None = None,
        app_security_group_id: str | None = None,
        backup_bucket: str | None = None,
        kms_key_id: str | None = None,
        secret_id: str | None = None,
        dry_run: bool = True,
        output: str = "json",
    ) -> dict[str, Any]:
        return dispatch_tool(
            "hipaa_audit",
            {
                "tenant_yaml": tenant_yaml,
                "db_instance_id": db_instance_id,
                "instance_id": instance_id,
                "app_security_group_id": app_security_group_id,
                "backup_bucket": backup_bucket,
                "kms_key_id": kms_key_id,
                "secret_id": secret_id,
                "dry_run": dry_run,
                "output": output,
            },
        )

    return server


def main() -> None:
    """Entry point for `erpforge-mcp` (stdio transport)."""
    import sys

    if "--list-tools" in sys.argv:
        print(json.dumps({"tools": list_tool_specs(), "names": list(TOOL_NAMES)}, indent=2))
        return
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
