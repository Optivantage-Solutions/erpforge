# SPDX-License-Identifier: Apache-2.0
"""odoo-bin shell snippets — staging only (hard-refused on production)."""

from __future__ import annotations

from typing import Any

from erpforge.guardrails import assert_shell_allowed, normalize_environment
from erpforge.tenant import load_tenant


def run_shell(
    *,
    tenant_yaml: str,
    code: str,
    environment: str = "staging",
    dry_run: bool = True,
) -> dict[str, Any]:
    """Execute (or dry-run) an ERP shell snippet under hard guardrails."""
    tenant = load_tenant(tenant_yaml)
    env = normalize_environment(environment)
    assert_shell_allowed(environment=env, guardrails=tenant.guardrails)

    if not code.strip():
        return {
            "ok": False,
            "error": "empty shell snippet",
            "environment": env,
            "dry_run": dry_run,
        }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "environment": env,
            "tenant": tenant.name,
            "code": code,
            "message": (
                f"would run odoo-bin shell on neutralized {env} "
                f"for tenant {tenant.name}"
            ),
        }

    # Live shell would use SSM SendCommand — not exercised in CI.
    return {
        "ok": False,
        "dry_run": False,
        "environment": env,
        "tenant": tenant.name,
        "error": (
            "live shell requires SSM wiring outside CI; "
            "re-run with --dry-run or use deploy-staging workflow"
        ),
    }
