# Architecture

<!-- SPDX-License-Identifier: Apache-2.0 -->

This document describes the Phase 4 reference architecture for
**ErpForge** (`erpforge`): a cost-aware, agent-native AWS footprint for ERP
Community deployments compatible with Odoo Community 18/19/20, plus a local
CLI/MCP control plane (`erpforge` / `erpforge-mcp`) and shared-host
multi-tenant packing.

## Design goals

1. **Dedicated-first.** One client → one database → one app host by default.
2. **ARM64 / Graviton.** `t4g` EC2 and `db.t4g` RDS for price/performance.
3. **Zero SSH.** Operators and GitOps use AWS Systems Manager only.
4. **No expensive per-tenant networking.** Skip NAT Gateways and Interface VPC
   Endpoints; use a public-subnet app host + optional S3 Gateway Endpoint.
5. **Secrets never in git.** Credentials live in AWS Secrets Manager.
6. **Agent-ready.** Tenant intent lives in YAML; GitHub Actions assume a
   short-lived OIDC role (no static AWS keys).
7. **HIPAA as an overlay.** Standard profile is lean; HIPAA adds KMS CMK,
   CloudTrail, extended retention, and guardrail outputs.
8. **Staging never retains PHI.** Deterministic SQL + filestore neutralization
   with Mailpit trap and crons disabled.

## Network topology

```mermaid
flowchart LR
  IGW[Internet Gateway]
  PUB1[Public subnet AZ-a]
  PUB2[Public subnet AZ-b]
  PRIV1[Private subnet AZ-a]
  PRIV2[Private subnet AZ-b]
  S3GW[S3 Gateway Endpoint<br/>$0/mo optional]

  IGW --- PUB1
  IGW --- PUB2
  PUB1 --- EC2[EC2 app host]
  PRIV1 --- RDS[(RDS PostgreSQL)]
  PRIV2 --- RDS
  VPC --- S3GW
```

| Component | Placement | Notes |
| --- | --- | --- |
| EC2 app host | Public subnet | Elastic / public IP; SG allows `80`/`443` inbound only |
| RDS PostgreSQL | Private subnets (multi-AZ optional) | `publicly_accessible = false`; SG allows `5432` from app SG only |
| S3 backups | Regional | Private bucket, TLS-only policy |
| Secrets Manager | Regional | DB + admin master password |
| SSM | Regional | Session Manager + SendCommand over HTTPS |

### What we deliberately omit

| Omitted | Why |
| --- | --- |
| NAT Gateway | ~$32+/mo + data; app host uses IGW for egress |
| Interface VPC Endpoints (SSM, Secrets, Logs, …) | ~$7/endpoint/AZ/mo; HTTPS egress via IGW is enough |
| Bastion / SSH (port 22) | Replaced by SSM Session Manager / SendCommand |

## Compute & storage

### EC2

- Instance family: `t4g` (default `t4g.medium`, configurable).
- Root + filestore volumes: encrypted gp3.
- IMDSv2 enforced: `http_tokens = "required"`.
- IAM instance profile scoped to SSM, CloudWatch Logs, tenant Secrets, tenant S3.

### RDS PostgreSQL

- `db.t4g.*`, storage encryption, `rds.force_ssl = 1`, configurable backup
  retention (default **35** days for HIPAA), deletion protection recommended.

### S3 backup bucket

- Versioning, encryption, full public access block, TLS-only bucket policy,
  lifecycle for noncurrent versions.

## Application runtime

1. **Caddy** — automatic TLS, reverse proxy to HTTP + longpolling.
2. **ERP Community container** — multi-arch image from `runtime/docker/`.
3. **Filestore volume** — bind-mounted encrypted EBS.
4. Optional **Mailpit** Compose profile for non-production mail capture.

## Agent control plane (Phase 3)

```mermaid
flowchart LR
  Agent[Coding agent / Cursor]
  CLI[erpforge CLI]
  MCP[erpforge-mcp]
  GHA[GitHub Actions OIDC]
  Guard[agent_guardrails]
  Redact[prod log redaction]

  Agent --> CLI
  Agent --> MCP
  CLI --> Guard
  MCP --> Guard
  CLI -->|logs| Redact
  MCP -->|erp_logs| Redact
  CLI -->|deploy / staging| GHA
  MCP -->|deploy_promote / staging_*| GHA
  Guard -->|refuse prod shell / writes / PHI| Agent
```

| Surface | Identity (trademark-safe) | Role |
| --- | --- | --- |
| CLI binary / package | `erpforge` | Scaffold, validate, ops, hipaa-audit |
| MCP server | `erpforge-mcp` / server name `erpforge` | Cursor tool bridge |
| Cursor rules | `erpforge-*.mdc` | Staging-first + HIPAA coaching |

Guardrails are read from `spec.agent_guardrails` and enforced in Python for both
CLI and MCP (not prompt-only):

- `allow_prod_write: false` — no direct unreviewed prod mutation; promote via
  `workflow_dispatch` after PR/main review
- `allow_prod_phi_read: false` — refuse unredacted prod PHI access
- `allow_staging_shell: true` — shell allowed only on neutralized staging;
  **production shell is always refused**
- Production log streams are **always** redacted (secrets, tokens, emails,
  phones, SSNs, common PHI patterns) before return to any caller

Setup: [`docs/cursor-mcp.md`](cursor-mcp.md). Package: [`agent/`](../agent/).

## Identity & deploy path (Phase 2+)

```mermaid
sequenceDiagram
  participant Dev as Developer / Agent
  participant GHA as GitHub Actions
  participant OIDC as GitHub OIDC IdP
  participant IAM as Tenant deploy role
  participant SSM as SSM SendCommand
  participant Host as EC2 app host
  participant RDS as RDS

  Dev->>GHA: workflow_dispatch / PR / schedule
  GHA->>OIDC: request ID token
  OIDC->>IAM: AssumeRoleWithWebIdentity
  IAM->>GHA: short-lived credentials
  GHA->>RDS: pre-deploy snapshot (prod)
  GHA->>SSM: deploy container / module upgrade
  SSM->>Host: pull image, compose up, -u modules
  GHA->>Host: HTTP /web/health probe
```

Reusable workflows (client repos call these via `workflow_call`):

| Workflow | Purpose |
| --- | --- |
| `deploy-prod.yml` | Validate manifest → OIDC → build/push ARM64 → RDS snapshot → SSM deploy → healthcheck → rollback hook |
| `deploy-staging.yml` | Snapshot + filestore refresh → `runtime/neutralize` → Mailpit/crons off → deploy → module tests → PR summary |
| `nightly-verify.yml` | Backup/restore drill + HIPAA guardrail stub; pair with `erpforge hipaa-audit` |

Helper scripts under `runtime/scripts/` keep logic shellcheck-clean and
`DRY_RUN=1`-testable without AWS credentials.

Platform CI itself still **does not** call AWS — validation is `actionlint`,
`shellcheck`, `ruff`/`pytest` (Postgres service), OpenTofu, Checkov, Docker.

## Staging PHI neutralization

Production → staging copies must not retain PHI. Phase 2 implements:

1. **SQL neutralization** — ephemeral salted pseudonymization for partner/user
   PII, mail bodies, OAuth/payment/IAP secrets; Mailpit rewrite; cron disable;
   `database.is_neutralized=true` + staging ribbon; extensible
   `staging.neutralize.extra_rules` for vertical/PHI tables.
2. **Filestore scrubbing** — replace business-record attachments with
   deterministic placeholders; preserve static web assets; sync
   `ir_attachment` checksum/size.

See `runtime/neutralize/README.md`.

## Shared-host mode (Phase 4)

One Graviton host (`t4g.large` default / `t4g.xlarge` optional) packs 4–8 small
**non-HIPAA** tenants (demos, sandboxes, internal DBs):

| Concern | Approach |
| --- | --- |
| Network isolation | Per-tenant Docker network; Caddy joins each; tenants never share a backend network |
| Database | Shared private RDS (`force_ssl`, not publicly accessible) **or** local Postgres containers with dedicated roles |
| Filestore | Per-tenant Docker volume |
| Backups | Separate encrypted, versioned, private, TLS-only S3 bucket per tenant |
| TLS | Caddy automatic HTTPS per tenant domain |
| HIPAA | **Rejected** in Terraform (`profile` validation) and `erpforge validate` |

Renderer: `runtime/shared_tenant` + `runtime/scripts/shared-tenant.sh` driven by
`examples/shared-host.yaml`.

## Module map

| Module | Responsibility |
| --- | --- |
| `vpc-baseline` | VPC, subnets, IGW, SGs, optional S3 gateway endpoint |
| `tenant-dedicated` | EC2, RDS, S3, Secrets, IAM, optional GitHub OIDC |
| `hipaa-overlay` | KMS CMK, CloudTrail, audit log groups, guardrail outputs |
| `shared-host` | Shared Graviton host, optional shared RDS, per-tenant S3 + IAM |

## Non-goals (still)

- Live `terraform apply` orchestration from this repo's CI (client repos own apply).
- Live AWS calls inside platform CI (`hipaa-audit` uses a mockable provider;
  `--apply` uses boto3 only outside CI).
- Running PHI / HIPAA workloads on shared-host (hard-rejected).
