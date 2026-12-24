# HIPAA Compliance Map

<!-- SPDX-License-Identifier: Apache-2.0 -->

This map documents how the **HIPAA profile** (`profile: hipaa`) aligns technical
controls with a **single-vendor AWS Business Associate Agreement (BAA)**
boundary. It is an engineering aid, not legal advice. Covered entities remain
responsible for policies, workforce training, BAAs, and risk analysis.

## Scope boundary

All in-scope services for PHI workloads in this blueprint are **AWS services
eligible for coverage under an AWS BAA** when configured for that account:

| Service | Role in stack | BAA-eligible intent |
| --- | --- | --- |
| **EC2** (`t4g` Graviton) | App host (Caddy + containers) | Yes — encrypted EBS, IMDSv2 |
| **RDS PostgreSQL** (`db.t4g.*`) | Primary application database | Yes — encryption, private, TLS |
| **S3** | DB + filestore backups | Yes — encryption, private, TLS-only |
| **KMS** | Customer-managed key (CMK) | Yes — auto-rotation |
| **Secrets Manager** | DB credentials, admin master password | Yes — CMK encryption under overlay |
| **Systems Manager Session Manager** | Operator access (zero SSH) | Yes — audited sessions |
| **CloudTrail** | API audit trail | Yes — encrypted log delivery |
| **CloudWatch Logs** | App + audit log groups | Yes — retention + encryption |

Services intentionally **not** required for Phase 1 PHI paths: NAT Gateway,
Interface VPC Endpoints, public RDS, bastion hosts, static IAM user keys for
deploy.

## Control mapping

### Encryption at rest

| Asset | Standard profile | HIPAA overlay |
| --- | --- | --- |
| EBS root + filestore | AWS-managed encryption | CMK from `hipaa-overlay` |
| RDS storage | Storage encryption enabled | CMK |
| S3 backups | SSE-S3 (AES256) | SSE-KMS with CMK |
| Secrets Manager | AWS-managed key | CMK |
| CloudWatch Log Groups | Default | CMK + retention ≥ 365 days |
| CloudTrail | N/A (optional) | Enabled; logs encrypted |

### Encryption in transit

- ALB/NLB not required in Phase 1; **Caddy** terminates TLS on the host (`443`).
- RDS parameter group: `rds.force_ssl = 1`.
- S3 bucket policy denies requests where `aws:SecureTransport` is `false`.
- SSM Session Manager tunnels over HTTPS; **no SSH (port 22)** in security groups.

### Access control

| Control | Implementation |
| --- | --- |
| No SSH | App SG omits port `22`; inbound only `80`/`443` |
| Least-privilege instance role | SSM + CloudWatch Logs + tenant Secrets + tenant S3 only |
| Deploy without static keys | Optional GitHub OIDC IAM role scoped to repo/branch |
| Network isolation | RDS in private subnets; SG allows `5432` from app SG only |
| IMDSv2 | `http_tokens = "required"` on the instance metadata options |

### Audit & monitoring

| Control | HIPAA overlay default |
| --- | --- |
| CloudTrail | Multi-region trail (module-configurable), log file validation |
| CloudWatch retention | Default **365** days (configurable upward) |
| S3 access logging | Target logging bucket / prefix for backup bucket |
| Guardrail outputs | Module outputs intended for Phase 3 `hipaa.audit` automation |

### Backup & retention

| Control | Default (HIPAA) |
| --- | --- |
| RDS automated backups | `backup_retention_days = 35` |
| Deletion protection | Configurable; examples set `true` for HIPAA |
| S3 versioning | Enabled |
| S3 lifecycle | Abort incomplete multipart; expire noncurrent versions (configurable) |

## Staging PHI neutralization contract

Copying production data into staging is a common breach vector. This platform
treats neutralization as a **hard contract** before staging is considered safe:

### 1. SQL neutralization

- Deterministic salted pseudonymization for PHI/PII columns (names, contact
  channels, identifiers, clinical free text, payment instruments, etc.).
- Mailpit rewrite, cron disable, OAuth/payment/IAP secret scrub, staging markers.
- Extensible via `staging.neutralize.extra_rules` in `tenant.yaml`.
- Idempotent and reportable (counts of rows touched + JSON audit report).
- Implemented in `runtime/neutralize/` (Phase 2).

### 2. Filestore attachment scrubbing

Database scrubbing alone is insufficient: attachment binaries on disk (and in
S3/EBS filestore mounts) can contain PHI even when DB rows are neutralized.

**Contract (implemented in Phase 2):**

1. Inventory filestore paths referenced by attachment metadata (and orphaned
   files under the filestore root).
2. In dry-run mode, report what would be deleted or replaced **without** mutating
   storage.
3. In apply mode, replace binaries with a non-PHI placeholder and update
   `ir_attachment` checksum/file_size/store_fname; preserve static web assets.
4. Emit a machine-readable report for audit evidence.

### 3. Staging environment expectations

| Expectation | Notes |
| --- | --- |
| No production secrets reuse | Staging uses distinct Secrets Manager entries |
| Mail capture | Optional Mailpit Compose profile — never real patient mail relays |
| Same network hygiene | Private RDS, TLS, no SSH |
| Evidence | Neutralize report retained with change tickets |

## Single-vendor BAA rationale

Keeping PHI compute, database, object storage, keys, secrets, audit logs, and
operator access on **AWS-only** services simplifies:

1. One BAA negotiation and shared-responsibility matrix.
2. Consistent KMS key policy and CloudTrail coverage.
3. Agent automation that can reason about a closed service set.

Third-party SaaS outside the AWS BAA must not process PHI unless a separate BAA
and architecture review are completed (out of scope for this blueprint).

## Phase 3 verification hooks

The `hipaa-overlay` module exports guardrail outputs (key ARN, trail ARN, log
group names, retention days, encryption flags). Phase 3 ships
`erpforge hipaa-audit` / MCP `hipaa_audit` to assert:

- CMK rotation enabled
- RDS / EBS / S3 / Secrets encryption with the tenant CMK
- CloudTrail present and logging
- SSH not open on the app security group (no port 22)
- RDS not publicly accessible + `rds.force_ssl=1` + backup retention ≥ 35
- EC2 IMDSv2 (`HttpTokens=required`)
- S3 public-access block + TLS-only bucket policy

The auditor uses a **mockable AWS provider** so CI runs with zero credentials.
Pass resource IDs and omit `--dry-run` / use `--apply` for live boto3 checks
outside CI. Nightly verify still documents the checklist stub for drills.
