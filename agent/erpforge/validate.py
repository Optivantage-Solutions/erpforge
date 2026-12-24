# SPDX-License-Identifier: Apache-2.0
"""tenant.yaml schema validation + HIPAA profile invariants."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from erpforge.errors import ConfigError
from erpforge.tenant import TenantManifest, default_schema_path, load_tenant

HIPAA_MIN_BACKUP_RETENTION = 35


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "checks": self.checks,
        }


def _load_schema(schema_path: Path | None) -> dict[str, Any]:
    path = schema_path or default_schema_path()
    if path is None or not path.is_file():
        raise ConfigError(
            "tenant schema not found; pass --schema or run from repo root "
            "(examples/tenant.schema.json)"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def validate_schema(
    tenant: TenantManifest,
    *,
    schema_path: Path | None = None,
) -> list[str]:
    schema = _load_schema(schema_path)
    validator = Draft202012Validator(schema)
    return sorted(
        f"{'/'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}"
        for err in validator.iter_errors(tenant.data)
    )


def validate_shared_host_invariants(
    tenant: TenantManifest,
) -> tuple[list[str], dict[str, bool]]:
    """Reject HIPAA on shared-host; HIPAA must use dedicated + hipaa-overlay."""
    errors: list[str] = []
    checks: dict[str, bool] = {}
    checks["shared_host_mode"] = tenant.is_shared_host
    if not tenant.is_shared_host:
        checks["shared_host_rejects_hipaa"] = True
        return errors, checks

    ok = not tenant.is_hipaa
    checks["shared_host_rejects_hipaa"] = ok
    if not ok:
        errors.append(
            "shared-host mode cannot use profile=hipaa; "
            "HIPAA tenants must use mode=dedicated with the hipaa-overlay module"
        )
    return errors, checks


def validate_hipaa_invariants(tenant: TenantManifest) -> tuple[list[str], dict[str, bool]]:
    """Enforce HIPAA profile invariants when profile == hipaa."""
    errors: list[str] = []
    checks: dict[str, bool] = {}
    if not tenant.is_hipaa:
        checks["hipaa_profile"] = False
        return errors, checks

    checks["hipaa_profile"] = True
    spec = tenant.spec
    db = spec.get("database") if isinstance(spec.get("database"), dict) else {}
    staging = tenant.staging
    guardrails = tenant.guardrails

    retention = db.get("backup_retention_days")
    ok_retention = isinstance(retention, int) and retention >= HIPAA_MIN_BACKUP_RETENTION
    checks["backup_retention_days_gte_35"] = ok_retention
    if not ok_retention:
        errors.append(
            f"HIPAA: database.backup_retention_days must be >= {HIPAA_MIN_BACKUP_RETENTION} "
            f"(got {retention!r})"
        )

    checks["allow_prod_write_false"] = guardrails.allow_prod_write is False
    if guardrails.allow_prod_write:
        errors.append("HIPAA: agent_guardrails.allow_prod_write must be false")

    checks["allow_prod_phi_read_false"] = guardrails.allow_prod_phi_read is False
    if guardrails.allow_prod_phi_read:
        errors.append("HIPAA: agent_guardrails.allow_prod_phi_read must be false")

    mail = staging.get("mail_capture") or staging.get("trap_email")
    ok_mail = mail == "mailpit"
    checks["trap_email_mailpit"] = ok_mail
    if not ok_mail:
        errors.append(
            "HIPAA: staging.mail_capture (trap_email) must be 'mailpit' "
            f"(got {mail!r})"
        )

    # disable_crons may live under staging or neutralize contract markers
    disable_crons = staging.get("disable_crons")
    if disable_crons is None:
        # Neutralize always disables crons; require neutralize_on_refresh as proxy
        # when explicit flag absent — still prefer explicit true when present.
        disable_crons = True if staging.get("neutralize_on_refresh") else None
    ok_crons = disable_crons is True
    checks["disable_crons_true"] = ok_crons
    if not ok_crons:
        errors.append(
            "HIPAA: staging.disable_crons must be true "
            "(or neutralize_on_refresh: true which implies cron disable)"
        )

    force_ssl = db.get("force_ssl")
    checks["force_ssl"] = force_ssl is True
    if force_ssl is not True:
        errors.append("HIPAA: database.force_ssl must be true")

    return errors, checks


def validate_tenant(
    path: str | Path,
    *,
    schema_path: Path | None = None,
) -> ValidationResult:
    tenant = load_tenant(path)
    schema_errors = validate_schema(tenant, schema_path=schema_path)
    shared_errors, shared_checks = validate_shared_host_invariants(tenant)
    hipaa_errors, hipaa_checks = validate_hipaa_invariants(tenant)
    checks = {**shared_checks, **hipaa_checks}
    errors = [*schema_errors, *shared_errors, *hipaa_errors]
    return ValidationResult(ok=not errors, errors=errors, checks=checks)
