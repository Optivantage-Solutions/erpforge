# SPDX-License-Identifier: Apache-2.0
"""Fetch/filter application & Postgres logs with mandatory prod redaction."""

from __future__ import annotations

from typing import Any

from erpforge.aws.provider import AwsProvider, MockAwsProvider
from erpforge.guardrails import (
    assert_prod_phi_read_allowed,
    normalize_environment,
    require_redaction_for_logs,
)
from erpforge.redaction import redact_text
from erpforge.tenant import load_tenant


def fetch_logs(
    *,
    tenant_yaml: str,
    environment: str = "staging",
    log_group: str | None = None,
    filter_pattern: str | None = None,
    limit: int = 100,
    dry_run: bool = True,
    provider: AwsProvider | None = None,
    sample_lines: list[str] | None = None,
) -> dict[str, Any]:
    """Return log lines; always redact when environment is production."""
    tenant = load_tenant(tenant_yaml)
    env = normalize_environment(environment)
    guardrails = tenant.guardrails

    # Unredacted PHI-shaped log access in prod requires allow_prod_phi_read.
    # We still allow redacted prod logs for ops debugging.
    must_redact = require_redaction_for_logs(env)
    if env == "production" and not must_redact:
        # unreachable — production always redacts; keep assert for PHI bypass attempts
        assert_prod_phi_read_allowed(
            environment=env,
            guardrails=guardrails,
            action="unredacted_logs",
        )

    group = log_group or f"/optivantage/{tenant.name}/{env}/app"

    if dry_run and sample_lines is None and provider is None:
        sample = [
            f"INFO boot tenant={tenant.name} env={env}",
            "INFO db connected",
        ]
        lines = sample
        source = "dry_run_sample"
    elif sample_lines is not None:
        lines = list(sample_lines)[:limit]
        source = "sample"
    else:
        aws = provider or MockAwsProvider()
        lines = aws.get_log_events(
            log_group=group,
            filter_pattern=filter_pattern,
            limit=limit,
        )
        source = "provider"

    if filter_pattern and source in {"dry_run_sample", "sample"}:
        lines = [ln for ln in lines if filter_pattern in ln]

    redacted = must_redact
    if redacted:
        # Refuse returning raw lines even if caller asks — code-enforced.
        if not guardrails.allow_prod_phi_read:
            text = redact_text("\n".join(lines))
            lines = text.splitlines()
        else:
            # Even when PHI read is allowed, still redact secrets/tokens by policy.
            text = redact_text("\n".join(lines))
            lines = text.splitlines()
            redacted = True

    return {
        "ok": True,
        "tenant": tenant.name,
        "environment": env,
        "log_group": group,
        "redacted": redacted,
        "lines": lines,
        "count": len(lines),
        "dry_run": dry_run,
        "source": source,
    }
