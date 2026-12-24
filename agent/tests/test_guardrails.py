# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import pytest

from erpforge.commands.deploy_cmd import refuse_direct_prod_write
from erpforge.commands.logs_cmd import fetch_logs
from erpforge.commands.shell_cmd import run_shell
from erpforge.errors import GuardrailViolation
from erpforge.guardrails import assert_shell_allowed
from erpforge.redaction import REDACTED, redact_text
from erpforge.tenant import AgentGuardrails, load_tenant


def test_shell_refused_on_production(hipaa_tenant_yaml: Path) -> None:
    with pytest.raises(GuardrailViolation, match="production"):
        run_shell(
            tenant_yaml=str(hipaa_tenant_yaml),
            code="print(env)",
            environment="production",
            dry_run=True,
        )


def test_shell_allowed_on_staging_dry_run(hipaa_tenant_yaml: Path) -> None:
    result = run_shell(
        tenant_yaml=str(hipaa_tenant_yaml),
        code="print(1)",
        environment="staging",
        dry_run=True,
    )
    assert result["ok"] is True
    assert result["dry_run"] is True


def test_shell_refused_when_staging_disabled(
    hipaa_tenant_yaml: Path, tmp_path: Path
) -> None:
    import yaml

    data = yaml.safe_load(hipaa_tenant_yaml.read_text(encoding="utf-8"))
    data["spec"]["agent_guardrails"]["allow_staging_shell"] = False
    path = tmp_path / "noshell.yaml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    with pytest.raises(GuardrailViolation, match="allow_staging_shell"):
        run_shell(
            tenant_yaml=str(path),
            code="print(1)",
            environment="staging",
            dry_run=True,
        )


def test_allow_prod_write_false_blocks_direct(hipaa_tenant_yaml: Path) -> None:
    with pytest.raises(GuardrailViolation, match="allow_prod_write"):
        refuse_direct_prod_write(tenant_yaml=str(hipaa_tenant_yaml), action="apply")


def test_assert_shell_allowed_helpers() -> None:
    g = AgentGuardrails(allow_staging_shell=True)
    assert_shell_allowed(environment="staging", guardrails=g)
    with pytest.raises(GuardrailViolation):
        assert_shell_allowed(environment="prod", guardrails=g)


def test_log_redaction_strips_pii_and_secrets() -> None:
    raw = "\n".join(
        [
            "user email=alice@example.com called",
            "phone +1-415-555-0100 contacted",
            "ssn 123-45-6789 on file",
            "password=SuperSecret123",
            "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaaa.bbbb",
            "aws key AKIAIOSFODNN7EXAMPLE present",
            "token=abc123xyz",
        ]
    )
    out = redact_text(raw)
    assert "alice@example.com" not in out
    assert "415-555-0100" not in out
    assert "123-45-6789" not in out
    assert "SuperSecret123" not in out
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in out
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    assert "abc123xyz" not in out
    assert REDACTED in out


def test_prod_logs_always_redacted(hipaa_tenant_yaml: Path) -> None:
    sample = [
        "ERROR login failed for bob@clinic.example",
        "password=hunter2",
        "patient phone 212-555-0199",
    ]
    result = fetch_logs(
        tenant_yaml=str(hipaa_tenant_yaml),
        environment="production",
        dry_run=True,
        sample_lines=sample,
    )
    assert result["redacted"] is True
    blob = "\n".join(result["lines"])
    assert "bob@clinic.example" not in blob
    assert "hunter2" not in blob
    assert "212-555-0199" not in blob


def test_tenant_guardrail_defaults(hipaa_tenant_yaml: Path) -> None:
    tenant = load_tenant(hipaa_tenant_yaml)
    assert tenant.guardrails.allow_prod_write is False
    assert tenant.guardrails.allow_prod_phi_read is False
    assert tenant.guardrails.allow_staging_shell is True
