# SPDX-License-Identifier: Apache-2.0
"""MCP tool specs + dispatch (testable without stdio transport)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from erpforge.commands.deploy_cmd import deploy_or_rollback
from erpforge.commands.hipaa_audit_cmd import hipaa_audit
from erpforge.commands.logs_cmd import fetch_logs
from erpforge.commands.shell_cmd import run_shell
from erpforge.commands.staging import staging_action
from erpforge.commands.test_cmd import run_tests
from erpforge.errors import ErpforgeError

TOOL_NAMES = (
    "staging_create",
    "staging_refresh",
    "erp_test",
    "erp_logs",
    "erp_shell",
    "deploy_promote",
    "deploy_rollback",
    "hipaa_audit",
)


def _default_tenant() -> str:
    return os.environ.get("ERPFORGE_TENANT_YAML", "tenant.yaml")


def list_tool_specs() -> list[dict[str, Any]]:
    """JSON-schema-ish tool descriptors for registration / tests."""
    tenant = {
        "type": "string",
        "description": "Path to tenant.yaml",
        "default": _default_tenant(),
    }
    dry = {
        "type": "boolean",
        "description": "When true, no live AWS/GitHub mutations",
        "default": True,
    }
    return [
        {
            "name": "staging_create",
            "description": "Create neutralized staging via workflow_dispatch or script",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "dry_run": dry,
                    "repo": {"type": "string"},
                },
            },
        },
        {
            "name": "staging_refresh",
            "description": "Refresh staging from prod snapshot + neutralize PHI",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "dry_run": dry,
                    "repo": {"type": "string"},
                    "use_script": {"type": "boolean", "default": False},
                },
            },
        },
        {
            "name": "erp_test",
            "description": (
                "Run targeted Community module tests on staging/CI; "
                "returns structured JSON pass/fail summary"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "modules": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "environment": {
                        "type": "string",
                        "default": "staging",
                    },
                    "dry_run": dry,
                },
            },
        },
        {
            "name": "erp_logs",
            "description": (
                "Fetch application/Postgres logs. Production streams are always "
                "redacted for secrets, tokens, emails, phones, and PHI patterns."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "environment": {"type": "string", "default": "staging"},
                    "log_group": {"type": "string"},
                    "filter_pattern": {"type": "string"},
                    "limit": {"type": "integer", "default": 100},
                    "dry_run": dry,
                },
            },
        },
        {
            "name": "erp_shell",
            "description": (
                "Run an odoo-bin shell snippet on neutralized staging only. "
                "Hard-refused on production."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "code": {"type": "string"},
                    "environment": {"type": "string", "default": "staging"},
                    "dry_run": dry,
                },
                "required": ["code"],
            },
        },
        {
            "name": "deploy_promote",
            "description": (
                "Promote to production via GitHub Actions deploy-prod.yml "
                "workflow_dispatch (never bypasses PR/main review when "
                "allow_prod_write is false)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "image_uri": {"type": "string"},
                    "repo": {"type": "string"},
                    "dry_run": dry,
                },
            },
        },
        {
            "name": "deploy_rollback",
            "description": "Rollback production via workflow_dispatch",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "previous_image_uri": {"type": "string"},
                    "repo": {"type": "string"},
                    "dry_run": dry,
                },
            },
        },
        {
            "name": "hipaa_audit",
            "description": (
                "Evaluate AWS account/tenant against HIPAA checklist "
                "(KMS, RDS, S3, Secrets, SG/SSH, IMDSv2, CloudTrail)"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tenant_yaml": tenant,
                    "db_instance_id": {"type": "string"},
                    "instance_id": {"type": "string"},
                    "app_security_group_id": {"type": "string"},
                    "backup_bucket": {"type": "string"},
                    "kms_key_id": {"type": "string"},
                    "secret_id": {"type": "string"},
                    "dry_run": dry,
                    "output": {
                        "type": "string",
                        "enum": ["json", "table"],
                        "default": "json",
                    },
                },
            },
        },
    ]


def dispatch_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute a named tool; returns a JSON-serializable dict."""
    args = dict(arguments or {})
    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "staging_create": _staging_create,
        "staging_refresh": _staging_refresh,
        "erp_test": _erp_test,
        "erp_logs": _erp_logs,
        "erp_shell": _erp_shell,
        "deploy_promote": _deploy_promote,
        "deploy_rollback": _deploy_rollback,
        "hipaa_audit": _hipaa_audit,
    }
    if name not in handlers:
        return {"ok": False, "error": f"unknown tool: {name}"}
    try:
        return handlers[name](args)
    except ErpforgeError as exc:
        return {"ok": False, "error": str(exc), "type": type(exc).__name__}
    except (ValueError, FileNotFoundError, KeyError) as exc:
        return {"ok": False, "error": str(exc), "type": type(exc).__name__}


def _tenant(args: dict[str, Any]) -> str:
    return str(args.get("tenant_yaml") or _default_tenant())


def _dry(args: dict[str, Any]) -> bool:
    if "dry_run" not in args:
        return True
    return bool(args["dry_run"])


def _staging_create(args: dict[str, Any]) -> dict[str, Any]:
    return staging_action(
        tenant_yaml=_tenant(args),
        action="create",
        dry_run=_dry(args),
        repo=args.get("repo"),
    )


def _staging_refresh(args: dict[str, Any]) -> dict[str, Any]:
    return staging_action(
        tenant_yaml=_tenant(args),
        action="refresh",
        dry_run=_dry(args),
        repo=args.get("repo"),
        use_script=bool(args.get("use_script", False)),
    )


def _erp_test(args: dict[str, Any]) -> dict[str, Any]:
    modules = args.get("modules") or ["all"]
    if isinstance(modules, str):
        modules = [modules]
    summary = run_tests(
        tenant_yaml=_tenant(args),
        modules=list(modules),
        environment=str(args.get("environment") or "staging"),
        dry_run=_dry(args),
    )
    return summary.to_dict()


def _erp_logs(args: dict[str, Any]) -> dict[str, Any]:
    return fetch_logs(
        tenant_yaml=_tenant(args),
        environment=str(args.get("environment") or "staging"),
        log_group=args.get("log_group"),
        filter_pattern=args.get("filter_pattern"),
        limit=int(args.get("limit") or 100),
        dry_run=_dry(args),
    )


def _erp_shell(args: dict[str, Any]) -> dict[str, Any]:
    code = args.get("code")
    if not code:
        return {"ok": False, "error": "code is required"}
    return run_shell(
        tenant_yaml=_tenant(args),
        code=str(code),
        environment=str(args.get("environment") or "staging"),
        dry_run=_dry(args),
    )


def _deploy_promote(args: dict[str, Any]) -> dict[str, Any]:
    return deploy_or_rollback(
        tenant_yaml=_tenant(args),
        action="deploy",
        environment="production",
        dry_run=_dry(args),
        repo=args.get("repo"),
        image_uri=args.get("image_uri"),
    )


def _deploy_rollback(args: dict[str, Any]) -> dict[str, Any]:
    return deploy_or_rollback(
        tenant_yaml=_tenant(args),
        action="rollback",
        environment="production",
        dry_run=_dry(args),
        repo=args.get("repo"),
        previous_image_uri=args.get("previous_image_uri"),
    )


def _hipaa_audit(args: dict[str, Any]) -> dict[str, Any]:
    return hipaa_audit(
        tenant_yaml=args.get("tenant_yaml"),
        db_instance_id=args.get("db_instance_id"),
        instance_id=args.get("instance_id"),
        app_security_group_id=args.get("app_security_group_id"),
        backup_bucket=args.get("backup_bucket"),
        kms_key_id=args.get("kms_key_id"),
        secret_id=args.get("secret_id"),
        dry_run=_dry(args),
        output=str(args.get("output") or "json"),
    )


def tools_as_json() -> str:
    return json.dumps(list_tool_specs(), indent=2)
