# SPDX-License-Identifier: Apache-2.0
"""Hard guardrail enforcement for CLI and MCP (not prompt-only)."""

from __future__ import annotations

from typing import Literal

from erpforge.errors import GuardrailViolation
from erpforge.tenant import AgentGuardrails, TenantManifest

Environment = Literal["production", "staging", "dev"]


def normalize_environment(value: str | None) -> Environment:
    """Map common aliases to production | staging | dev."""
    raw = (value or "staging").strip().lower()
    if raw in {"prod", "production"}:
        return "production"
    if raw in {"stage", "staging"}:
        return "staging"
    if raw in {"dev", "development"}:
        return "dev"
    raise GuardrailViolation(
        f"unknown environment '{value}'; expected production, staging, or dev"
    )


def assert_shell_allowed(
    *,
    environment: str,
    guardrails: AgentGuardrails,
) -> None:
    """Refuse shell against production; respect allow_staging_shell."""
    env = normalize_environment(environment)
    if env == "production":
        raise GuardrailViolation(
            "shell is hard-refused on production — use neutralized staging only"
        )
    if env == "staging" and not guardrails.allow_staging_shell:
        raise GuardrailViolation(
            "agent_guardrails.allow_staging_shell is false — shell refused"
        )


def assert_prod_write_allowed(
    *,
    environment: str,
    guardrails: AgentGuardrails,
    action: str = "write",
) -> None:
    """Refuse production writes when allow_prod_write is false."""
    env = normalize_environment(environment)
    if env == "production" and not guardrails.allow_prod_write:
        raise GuardrailViolation(
            f"production {action} refused: agent_guardrails.allow_prod_write is false "
            "(use GitHub Actions workflow_dispatch after human review)"
        )


def assert_prod_phi_read_allowed(
    *,
    environment: str,
    guardrails: AgentGuardrails,
    action: str = "phi_read",
) -> None:
    """Refuse production PHI reads when allow_prod_phi_read is false."""
    env = normalize_environment(environment)
    if env == "production" and not guardrails.allow_prod_phi_read:
        raise GuardrailViolation(
            f"production {action} refused: agent_guardrails.allow_prod_phi_read is false"
        )


def require_redaction_for_logs(environment: str) -> bool:
    """Production log streams must always be redacted before return."""
    return normalize_environment(environment) == "production"


def guardrails_from_tenant(tenant: TenantManifest) -> AgentGuardrails:
    return tenant.guardrails
