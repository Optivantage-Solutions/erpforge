# SPDX-License-Identifier: Apache-2.0
"""hipaa-audit command wrapper."""

from __future__ import annotations

from typing import Any

from erpforge.aws.hipaa_audit import AuditTargets, run_hipaa_audit
from erpforge.aws.provider import AwsProvider, Boto3AwsProvider, MockAwsProvider
from erpforge.tenant import load_tenant


def hipaa_audit(
    *,
    tenant_yaml: str | None = None,
    tenant_name: str | None = None,
    db_instance_id: str | None = None,
    instance_id: str | None = None,
    app_security_group_id: str | None = None,
    backup_bucket: str | None = None,
    kms_key_id: str | None = None,
    secret_id: str | None = None,
    region: str | None = None,
    dry_run: bool = True,
    provider: AwsProvider | None = None,
    output: str = "json",
) -> dict[str, Any]:
    """Run HIPAA checklist; dry_run defaults to MockAwsProvider empty → FAIL/SKIP."""
    name = tenant_name or "unknown"
    if tenant_yaml:
        tenant = load_tenant(tenant_yaml)
        name = tenant.name

    targets = AuditTargets(
        tenant=name,
        db_instance_id=db_instance_id,
        instance_id=instance_id,
        app_security_group_id=app_security_group_id,
        backup_bucket=backup_bucket,
        kms_key_id=kms_key_id,
        secret_id=secret_id,
    )

    if provider is not None:
        aws = provider
    elif dry_run:
        aws = MockAwsProvider()
    else:
        aws = Boto3AwsProvider(region=region)

    report = run_hipaa_audit(aws, targets)
    payload = report.to_dict()
    payload["dry_run"] = dry_run
    payload["format"] = output
    if output == "table":
        payload["table"] = report.to_table()
    return payload
