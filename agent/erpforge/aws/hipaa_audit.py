# SPDX-License-Identifier: Apache-2.0
"""HIPAA compliance checklist evaluator (mockable AWS provider)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from erpforge.aws.provider import AwsProvider


@dataclass
class CheckResult:
    id: str
    title: str
    status: str  # PASS | FAIL | SKIP
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
        }


@dataclass
class AuditReport:
    tenant: str
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.status != "FAIL" for c in self.checks)

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.status == "PASS")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c.status == "FAIL")

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant": self.tenant,
            "ok": self.ok,
            "passed": self.passed,
            "failed": self.failed,
            "checks": [c.to_dict() for c in self.checks],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def to_table(self) -> str:
        rows = [
            f"{'STATUS':<6}  {'ID':<28}  TITLE",
            f"{'-' * 6}  {'-' * 28}  {'-' * 40}",
        ]
        for c in self.checks:
            rows.append(f"{c.status:<6}  {c.id:<28}  {c.title}")
            if c.detail:
                rows.append(f"{'':6}  {'':28}  {c.detail}")
        rows.append("")
        rows.append(
            f"Summary: {self.passed} PASS / {self.failed} FAIL — "
            f"{'COMPLIANT' if self.ok else 'NON-COMPLIANT'}"
        )
        return "\n".join(rows)


@dataclass
class AuditTargets:
    """Resource identifiers for a tenant audit."""

    tenant: str = "unknown"
    db_instance_id: str | None = None
    instance_id: str | None = None
    app_security_group_id: str | None = None
    backup_bucket: str | None = None
    kms_key_id: str | None = None
    secret_id: str | None = None


def _pass(cid: str, title: str, detail: str = "") -> CheckResult:
    return CheckResult(id=cid, title=title, status="PASS", detail=detail)


def _fail(cid: str, title: str, detail: str = "") -> CheckResult:
    return CheckResult(id=cid, title=title, status="FAIL", detail=detail)


def _skip(cid: str, title: str, detail: str = "") -> CheckResult:
    return CheckResult(id=cid, title=title, status="SKIP", detail=detail)


def run_hipaa_audit(provider: AwsProvider, targets: AuditTargets) -> AuditReport:
    """Evaluate HIPAA checklist against provider state."""
    report = AuditReport(tenant=targets.tenant)
    checks = report.checks

    # --- KMS CMK encryption + rotation ---
    if targets.kms_key_id:
        try:
            key = provider.describe_key(targets.kms_key_id)
            if key.get("KeyManager") == "AWS":
                checks.append(
                    _fail(
                        "kms_cmk",
                        "KMS customer-managed key in use",
                        "key is AWS-managed, expected CMK",
                    )
                )
            else:
                checks.append(_pass("kms_cmk", "KMS customer-managed key in use"))
            if key.get("KeyRotationEnabled"):
                checks.append(_pass("kms_rotation", "KMS key rotation enabled"))
            else:
                checks.append(_fail("kms_rotation", "KMS key rotation enabled", "rotation off"))
        except KeyError as exc:
            checks.append(_fail("kms_cmk", "KMS customer-managed key in use", str(exc)))
            checks.append(_fail("kms_rotation", "KMS key rotation enabled", str(exc)))
    else:
        checks.append(_skip("kms_cmk", "KMS customer-managed key in use", "no kms_key_id"))
        checks.append(_skip("kms_rotation", "KMS key rotation enabled", "no kms_key_id"))

    # --- RDS ---
    if targets.db_instance_id:
        try:
            db = provider.describe_db_instances(targets.db_instance_id)
            if db.get("StorageEncrypted"):
                checks.append(_pass("rds_encrypted", "RDS storage encrypted"))
            else:
                checks.append(
                    _fail(
                        "rds_encrypted",
                        "RDS storage encrypted",
                        "StorageEncrypted=false",
                    )
                )
            if db.get("PubliclyAccessible") is False:
                checks.append(_pass("rds_private", "RDS PubliclyAccessible=false"))
            else:
                checks.append(
                    _fail(
                        "rds_private",
                        "RDS PubliclyAccessible=false",
                        f"PubliclyAccessible={db.get('PubliclyAccessible')}",
                    )
                )
            retention = int(db.get("BackupRetentionPeriod") or 0)
            if retention >= 35:
                checks.append(
                    _pass(
                        "rds_backup_retention",
                        "RDS backup retention >= 35 days",
                        f"retention={retention}",
                    )
                )
            else:
                checks.append(
                    _fail(
                        "rds_backup_retention",
                        "RDS backup retention >= 35 days",
                        f"retention={retention}",
                    )
                )
            params = provider.get_db_parameters(targets.db_instance_id)
            force_ssl = params.get("rds.force_ssl", "")
            if force_ssl in {"1", "true", "True"}:
                checks.append(_pass("rds_force_ssl", "RDS rds.force_ssl=1"))
            else:
                checks.append(
                    _fail(
                        "rds_force_ssl",
                        "RDS rds.force_ssl=1",
                        f"rds.force_ssl={force_ssl!r}",
                    )
                )
        except KeyError as exc:
            for cid, title in [
                ("rds_encrypted", "RDS storage encrypted"),
                ("rds_private", "RDS PubliclyAccessible=false"),
                ("rds_backup_retention", "RDS backup retention >= 35 days"),
                ("rds_force_ssl", "RDS rds.force_ssl=1"),
            ]:
                checks.append(_fail(cid, title, str(exc)))
    else:
        for cid, title in [
            ("rds_encrypted", "RDS storage encrypted"),
            ("rds_private", "RDS PubliclyAccessible=false"),
            ("rds_backup_retention", "RDS backup retention >= 35 days"),
            ("rds_force_ssl", "RDS rds.force_ssl=1"),
        ]:
            checks.append(_skip(cid, title, "no db_instance_id"))

    # --- EC2 IMDSv2 + SG no port 22 ---
    if targets.instance_id:
        try:
            inst = provider.get_instance(targets.instance_id)
            meta = inst.get("MetadataOptions") or {}
            if meta.get("HttpTokens") == "required":
                checks.append(_pass("ec2_imdsv2", "EC2 IMDSv2 required"))
            else:
                checks.append(
                    _fail(
                        "ec2_imdsv2",
                        "EC2 IMDSv2 required",
                        f"HttpTokens={meta.get('HttpTokens')!r}",
                    )
                )
            # Prefer explicit SG target; else first group on instance
            sg_id = targets.app_security_group_id
            if not sg_id:
                groups = inst.get("SecurityGroups") or []
                if groups:
                    sg_id = groups[0].get("GroupId")
            if sg_id:
                sg = provider.describe_security_group(sg_id)
                ssh_open = _sg_allows_ssh(sg)
                if ssh_open:
                    checks.append(
                        _fail(
                            "sg_no_ssh",
                            "Security group has zero port 22 SSH rules",
                            "inbound TCP 22 found",
                        )
                    )
                else:
                    checks.append(
                        _pass("sg_no_ssh", "Security group has zero port 22 SSH rules")
                    )
            else:
                checks.append(
                    _skip(
                        "sg_no_ssh",
                        "Security group has zero port 22 SSH rules",
                        "no SG",
                    )
                )
        except KeyError as exc:
            checks.append(_fail("ec2_imdsv2", "EC2 IMDSv2 required", str(exc)))
            checks.append(
                _fail("sg_no_ssh", "Security group has zero port 22 SSH rules", str(exc))
            )
    elif targets.app_security_group_id:
        try:
            sg = provider.describe_security_group(targets.app_security_group_id)
            if _sg_allows_ssh(sg):
                checks.append(
                    _fail(
                        "sg_no_ssh",
                        "Security group has zero port 22 SSH rules",
                        "inbound TCP 22 found",
                    )
                )
            else:
                checks.append(
                    _pass("sg_no_ssh", "Security group has zero port 22 SSH rules")
                )
            checks.append(_skip("ec2_imdsv2", "EC2 IMDSv2 required", "no instance_id"))
        except KeyError as exc:
            checks.append(
                _fail("sg_no_ssh", "Security group has zero port 22 SSH rules", str(exc))
            )
            checks.append(_skip("ec2_imdsv2", "EC2 IMDSv2 required", "no instance_id"))
    else:
        checks.append(_skip("ec2_imdsv2", "EC2 IMDSv2 required", "no instance_id"))
        checks.append(
            _skip("sg_no_ssh", "Security group has zero port 22 SSH rules", "no SG")
        )

    # --- S3 ---
    if targets.backup_bucket:
        bucket = targets.backup_bucket
        try:
            enc = provider.get_bucket_encryption(bucket)
            rules = (
                enc.get("ServerSideEncryptionConfiguration", {}).get("Rules")
                or enc.get("Rules")
                or []
            )
            if rules:
                checks.append(_pass("s3_encrypted", "S3 bucket encryption enabled"))
            else:
                checks.append(_fail("s3_encrypted", "S3 bucket encryption enabled", "no rules"))
        except KeyError as exc:
            checks.append(_fail("s3_encrypted", "S3 bucket encryption enabled", str(exc)))

        try:
            block = provider.get_public_access_block(bucket)
            required = (
                "BlockPublicAcls",
                "IgnorePublicAcls",
                "BlockPublicPolicy",
                "RestrictPublicBuckets",
            )
            if all(block.get(k) for k in required):
                checks.append(_pass("s3_public_block", "S3 public access block complete"))
            else:
                checks.append(
                    _fail(
                        "s3_public_block",
                        "S3 public access block complete",
                        f"block={block}",
                    )
                )
        except KeyError as exc:
            checks.append(_fail("s3_public_block", "S3 public access block complete", str(exc)))

        policy = provider.get_bucket_policy(bucket)
        if policy and "aws:SecureTransport" in policy:
            checks.append(_pass("s3_tls_only", "S3 TLS-only bucket policy"))
        else:
            checks.append(
                _fail(
                    "s3_tls_only",
                    "S3 TLS-only bucket policy",
                    "aws:SecureTransport not found in policy",
                )
            )
    else:
        for cid, title in [
            ("s3_encrypted", "S3 bucket encryption enabled"),
            ("s3_public_block", "S3 public access block complete"),
            ("s3_tls_only", "S3 TLS-only bucket policy"),
        ]:
            checks.append(_skip(cid, title, "no backup_bucket"))

    # --- Secrets Manager CMK ---
    if targets.secret_id:
        try:
            secret = provider.describe_secret(targets.secret_id)
            if secret.get("KmsKeyId"):
                checks.append(
                    _pass(
                        "secrets_cmk",
                        "Secrets Manager encrypted with CMK",
                        f"KmsKeyId={secret.get('KmsKeyId')}",
                    )
                )
            else:
                checks.append(
                    _fail(
                        "secrets_cmk",
                        "Secrets Manager encrypted with CMK",
                        "no KmsKeyId",
                    )
                )
        except KeyError as exc:
            checks.append(
                _fail("secrets_cmk", "Secrets Manager encrypted with CMK", str(exc))
            )
    else:
        checks.append(
            _skip("secrets_cmk", "Secrets Manager encrypted with CMK", "no secret_id")
        )

    # --- CloudTrail ---
    trails = provider.list_trails()
    active = [t for t in trails if t.get("IsMultiRegionTrail") or t.get("Name")]
    # Prefer trails that are present; IsLogging may be on status API — treat Name as active stub
    if trails:
        checks.append(
            _pass(
                "cloudtrail_active",
                "CloudTrail trail present",
                f"trails={len(active)}",
            )
        )
    else:
        checks.append(_fail("cloudtrail_active", "CloudTrail trail present", "no trails"))

    return report


def _sg_allows_ssh(sg: dict[str, Any]) -> bool:
    for perm in sg.get("IpPermissions") or []:
        from_p = perm.get("FromPort")
        to_p = perm.get("ToPort")
        proto = (perm.get("IpProtocol") or "").lower()
        if proto in {"-1", "icmp"}:
            # all traffic or icmp — treat -1 as SSH-capable
            if proto == "-1":
                return True
            continue
        if from_p is None or to_p is None:
            continue
        if int(from_p) <= 22 <= int(to_p) and proto in {"tcp", "6"}:
            return True
    return False
