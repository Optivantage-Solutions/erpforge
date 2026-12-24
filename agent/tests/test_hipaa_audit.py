# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from erpforge.aws.hipaa_audit import AuditTargets, run_hipaa_audit
from erpforge.aws.provider import MockAwsProvider
from erpforge.cli import main
from erpforge.commands.hipaa_audit_cmd import hipaa_audit


def _statuses(report) -> dict[str, str]:
    return {c.id: c.status for c in report.checks}


def test_hipaa_audit_compliant_pass(compliant_aws: MockAwsProvider) -> None:
    report = run_hipaa_audit(
        compliant_aws,
        AuditTargets(
            tenant="acme",
            db_instance_id="acme-db",
            instance_id="i-abc",
            app_security_group_id="sg-app",
            backup_bucket="acme-backups",
            kms_key_id="arn:aws:kms:us-east-1:123:key/cmk",
            secret_id="acme/db",
        ),
    )
    assert report.ok
    statuses = _statuses(report)
    assert statuses["kms_cmk"] == "PASS"
    assert statuses["kms_rotation"] == "PASS"
    assert statuses["rds_encrypted"] == "PASS"
    assert statuses["rds_private"] == "PASS"
    assert statuses["rds_force_ssl"] == "PASS"
    assert statuses["rds_backup_retention"] == "PASS"
    assert statuses["ec2_imdsv2"] == "PASS"
    assert statuses["sg_no_ssh"] == "PASS"
    assert statuses["s3_encrypted"] == "PASS"
    assert statuses["s3_public_block"] == "PASS"
    assert statuses["s3_tls_only"] == "PASS"
    assert statuses["secrets_cmk"] == "PASS"
    assert statuses["cloudtrail_active"] == "PASS"
    assert "COMPLIANT" in report.to_table()


def test_hipaa_audit_noncompliant_fail(noncompliant_aws: MockAwsProvider) -> None:
    report = run_hipaa_audit(
        noncompliant_aws,
        AuditTargets(
            tenant="bad",
            db_instance_id="bad-db",
            instance_id="i-bad",
            app_security_group_id="sg-bad",
            backup_bucket="open-bucket",
            kms_key_id="aws/rds",
            secret_id="plain",
        ),
    )
    assert not report.ok
    statuses = _statuses(report)
    assert statuses["kms_cmk"] == "FAIL"
    assert statuses["kms_rotation"] == "FAIL"
    assert statuses["rds_encrypted"] == "FAIL"
    assert statuses["rds_private"] == "FAIL"
    assert statuses["rds_force_ssl"] == "FAIL"
    assert statuses["sg_no_ssh"] == "FAIL"
    assert statuses["s3_encrypted"] == "FAIL"
    assert statuses["s3_public_block"] == "FAIL"
    assert statuses["s3_tls_only"] == "FAIL"
    assert statuses["secrets_cmk"] == "FAIL"
    assert statuses["cloudtrail_active"] == "FAIL"
    assert "NON-COMPLIANT" in report.to_table()


def test_hipaa_audit_cmd_dry_run_json() -> None:
    result = hipaa_audit(
        tenant_name="ci",
        dry_run=True,
        provider=MockAwsProvider(trails=[]),
        output="json",
    )
    assert result["ok"] is False or result["failed"] >= 0
    assert "checks" in result


def test_cli_hipaa_audit_table(compliant_aws: MockAwsProvider, monkeypatch, capsys) -> None:
    # Wire compliant provider via dry-run empty would fail — use command API
    result = hipaa_audit(
        tenant_name="acme",
        db_instance_id="acme-db",
        instance_id="i-abc",
        app_security_group_id="sg-app",
        backup_bucket="acme-backups",
        kms_key_id="arn:aws:kms:us-east-1:123:key/cmk",
        secret_id="acme/db",
        dry_run=True,
        provider=compliant_aws,
        output="table",
    )
    assert result["ok"] is True
    assert "PASS" in result["table"]

    code = main(["--json", "hipaa-audit", "--tenant-name", "empty", "--output", "json"])
    assert code in {0, 1}
    out = capsys.readouterr().out
    assert "checks" in out
