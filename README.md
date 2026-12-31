# ErpForge

Standalone, open-source, **agent-native** AWS hosting platform for ERP Community
deployments. Compatible with **Odoo Community 18 / 19 / 20** (LGPLv3).

**Product:** ErpForge (`erpforge`)  
**Repository:** [`Optivantage-Solutions/erpforge`](https://github.com/Optivantage-Solutions/erpforge)  
**License:** Apache-2.0

![Status: Public Beta](https://img.shields.io/badge/status-public%20beta-orange)
![Version](https://img.shields.io/badge/version-v0.1.0--beta-blue)

> **Status: Public Beta (`v0.1.0-beta`).** ErpForge is an early public beta.
> APIs, CLI flags, Terraform module inputs, and manifest fields may change
> before `v1.0.0`. Try it in a sandbox AWS account first, and please report
> issues on GitHub.

> **Trademark disclaimer.** This project is an independent, community-driven
> hosting and infrastructure toolkit. It is **not affiliated with, endorsed by,
> or sponsored by Odoo S.A.** "Odoo" is a trademark of Odoo S.A. Compatibility
> statements refer only to the publicly available Odoo Community editions. The
> project name, CLI binary, Terraform module prefixes, and sample domains in
> this repository intentionally avoid the trademarked name.

## What this is

**Phase 4 completes** the platform surface on top of Phases 1–3:

| Phase | Delivered |
| --- | --- |
| **1** | Terraform (`vpc-baseline`, `tenant-dedicated`, `hipaa-overlay`), ARM64 Docker runtime, neutralize contract, zero-credential CI |
| **2** | Full PHI neutralization + filestore scrub, OIDC/SSM GitOps workflows, helper scripts |
| **3** | `erpforge` CLI + `erpforge-mcp`, hard guardrails, prod log redaction, `hipaa-audit`, Cursor rules |
| **4** | **Shared-host** multi-tenant packing, migration docs, OSS community files, public-release checklist |

Hosting modes:

- **Dedicated + HIPAA** — `tenant-dedicated` + `hipaa-overlay` (PHI only here)
- **Dedicated standard** — lean encrypted single-tenant stack
- **Shared host** — one Graviton host packing 4–8 small **non-HIPAA** tenants
  with isolated Docker networks, DB roles, filestores, and per-tenant S3 backups

## Architecture

```mermaid
flowchart TB
  subgraph Internet
    Users[Users / ACME]
    GH[GitHub Actions OIDC]
  end

  subgraph AWS["AWS Account (single-vendor BAA boundary)"]
    subgraph Public["Public subnet"]
      EC2["EC2 t4g Graviton<br/>Caddy + Docker runtime<br/>IMDSv2 · no SSH"]
    end
    subgraph Private["Private subnets (2 AZs)"]
      RDS["RDS PostgreSQL t4g<br/>encrypted · force_ssl · no public access"]
    end
    S3["S3 backups<br/>versioned · encrypted · TLS-only"]
    SM["Secrets Manager<br/>DB + admin credentials"]
    KMS["KMS CMK<br/>HIPAA overlay"]
    CT["CloudTrail + CloudWatch<br/>HIPAA overlay"]
    SSM["SSM SendCommand / Session Manager<br/>zero-SSH access"]
  end

  Users -->|443/80| EC2
  EC2 -->|5432 private| RDS
  EC2 --> S3
  EC2 --> SM
  EC2 --> SSM
  GH -->|OIDC role + SSM| EC2
  GH -->|OIDC role| RDS
  KMS -.->|encrypts| RDS
  KMS -.->|encrypts| S3
  KMS -.->|encrypts| SM
  KMS -.->|encrypts| CT
```

### Cost-aware networking

- **No per-tenant NAT Gateway** and **no per-tenant Interface VPC Endpoints**.
- App host in a **public subnet** with a strict security group (`80`/`443`
  inbound only; **no port 22**). Outbound HTTPS covers SSM, pulls, and APIs.
- RDS in **private subnets**, reachable only from the app security group.
- Optional **S3 Gateway Endpoint** (`$0/mo`) for backup traffic.

### Shared-host packing (Phase 4)

- Default host: `t4g.large` (8 GiB), configurable to `t4g.xlarge`
- Optional shared private RDS **or** per-tenant local Postgres containers
- Each tenant: isolated Docker network, dedicated DB role, filestore volume,
  Caddy HTTPS site, **private S3 backup bucket**
- Terraform + `erpforge validate` **reject** `profile: hipaa` on shared-host

## Repository layout

```
agent/                         erpforge CLI + MCP server + Cursor rules
docs/                          Architecture, HIPAA map, migration, release checklist
examples/                      tenant.yaml, tenant-shared.yaml, shared-host.yaml
infra/terraform/modules/       vpc-baseline, tenant-dedicated, hipaa-overlay, shared-host
infra/terraform/examples/      dedicated-standard, dedicated-hipaa, shared-host
runtime/docker/                Single-tenant Compose + shared-host edge/tenants
runtime/neutralize/            Deterministic SQL + filestore PHI scrubber
runtime/shared_tenant/         Render/add/remove shared-host tenant stacks
runtime/scripts/               SSM deploy, healthcheck, shared-tenant.sh, …
CONTRIBUTING.md                Contributor guide
SECURITY.md                    Responsible disclosure + HIPAA boundary
CODE_OF_CONDUCT.md             Community standards
.github/workflows/ci.yml       Zero-credential validation pipeline
.github/workflows/deploy-*.yml Reusable GitOps workflows (OIDC + SSM)
```

## Quick start (local validation — no AWS)

```bash
# OpenTofu / Terraform format + validate
cd infra/terraform/examples/shared-host
tofu init -backend=false && tofu validate

# Docker runtime (local Postgres + AWS/RDS overlay)
cd runtime/docker
docker compose config
DOMAIN=demo.example ERP_DOMAIN=demo.example DB_HOST=db.example DB_PASSWORD=x \
  docker compose -f docker-compose.aws.yml config
docker compose -f shared-host/docker-compose.yml config

# First live AWS sandbox (example deploy runbook)
# see docs/first-aws-deploy.md

# Shared-host tenant render (dry-run)
./runtime/scripts/shared-tenant.sh --dry-run --manifest examples/shared-host.yaml render

# Neutralize (unit + integration tests need local Postgres)
cd runtime/neutralize
pip install -e ".[dev]"
export NEUTRALIZE_DATABASE_URL=postgresql://erp:erp@127.0.0.1:5432/erp
python -m pytest tests/ -q

# Deploy helpers (dry-run, no AWS)
DRY_RUN=1 ./runtime/scripts/rds-snapshot.sh create --db-instance demo --commit deadbeef
DRY_RUN=1 ./runtime/scripts/ssm-deploy.sh --instance-id i-demo --image example.com/erp:tag

# Agent control plane (mocked AWS / dry-run)
cd agent && pip install -e ".[dev]"
erpforge validate --tenant-yaml ../examples/tenant.yaml --schema ../examples/tenant.schema.json
erpforge validate --tenant-yaml ../examples/tenant-shared.yaml --schema ../examples/tenant.schema.json
erpforge hipaa-audit --tenant-name demo --output table --dry-run
erpforge-mcp --list-tools
```

## Agent control plane

```bash
# Scaffold a dedicated HIPAA client repo
erpforge init --dest ./my-client --name acme-clinic --domain erp.acme.example.com

# Scaffold a shared-host (non-HIPAA) tenant blueprint
erpforge init --dest ./demo-alpha --name demo-alpha --domain alpha.shared.example.com \
  --mode shared-host --profile standard

# Guardrailed ops (defaults: dry-run)
erpforge staging-refresh --tenant-yaml tenant.yaml --dry-run
erpforge test --module base --json
erpforge logs --environment production   # always redacted
erpforge shell --environment staging --code 'print(env.cr)'
erpforge deploy --image-uri example.com/erp:sha --dry-run
erpforge hipaa-audit --db-instance-id acme-db --output json
```

Drop-in Cursor MCP config: [`docs/cursor-mcp.md`](docs/cursor-mcp.md).  
Ready-to-copy rules: [`agent/cursor-rules/`](agent/cursor-rules/).

## Calling reusable workflows from a client repo

```yaml
# .github/workflows/prod.yml  (in the client / tenant repo)
name: Prod
on:
  workflow_dispatch:
jobs:
  deploy:
    uses: Optivantage-Solutions/erpforge/.github/workflows/deploy-prod.yml@main
    with:
      tenant_yaml: tenant.yaml
      role_to_assume: arn:aws:iam::123456789012:role/optivantage-github-deploy
      instance_id: i-0123456789abcdef0
      db_instance_id: acme-clinic-erp
      image_uri: 123456789012.dkr.ecr.us-east-1.amazonaws.com/erp:sha-abc
      healthcheck_url: https://erp.acme-clinic.example.com
      previous_image_uri: 123456789012.dkr.ecr.us-east-1.amazonaws.com/erp:sha-prev
    permissions:
      id-token: write
      contents: read
      packages: write
```

Staging and nightly drills follow the same pattern with
`deploy-staging.yml` and `nightly-verify.yml`. All AWS authentication is
**GitHub OIDC** (`aws-actions/configure-aws-credentials` + `role-to-assume`);
host mutations go through **SSM SendCommand**.

## Tenant blueprint

| Manifest | Purpose |
| --- | --- |
| [`examples/tenant.yaml`](examples/tenant.yaml) | Dedicated HIPAA sample |
| [`examples/tenant-shared.yaml`](examples/tenant-shared.yaml) | Shared-host standard sample |
| [`examples/shared-host.yaml`](examples/shared-host.yaml) | Host packing list for `shared-tenant` |

| Field | Values |
| --- | --- |
| `mode` | `dedicated` \| `shared-host` |
| `profile` | `standard` \| `hipaa` (**not** with `shared-host`) |
| `odoo_version` | `18.0` \| `19.0` \| `20.0` |
| `staging.auto_destroy_after_days` | integer (1–90) |
| `staging.neutralize.extra_rules` | custom `{table,column,strategy}` PHI hooks |
| `agent_guardrails.allow_prod_write` | default `false` (code-enforced) |
| `agent_guardrails.allow_prod_phi_read` | default `false` (code-enforced) |
| `agent_guardrails.allow_staging_shell` | default `true` |

## Docs

| Doc | Topic |
| --- | --- |
| [`docs/architecture.md`](docs/architecture.md) | Reference architecture |
| [`docs/hipaa-compliance-map.md`](docs/hipaa-compliance-map.md) | HIPAA control mapping |
| [`docs/migration-from-odoosh.md`](docs/migration-from-odoosh.md) | Migrate Community DB + filestore |
| [`docs/module-releases.md`](docs/module-releases.md) | Module upgrade order and pre-upgrade check |
| [`docs/release-checklist.md`](docs/release-checklist.md) | Release checklist (public beta `v0.1.0-beta` → `v1.0.0`) |
| [`docs/cursor-mcp.md`](docs/cursor-mcp.md) | Cursor MCP setup |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | How to contribute |
| [`SECURITY.md`](SECURITY.md) | Vulnerability disclosure |

## HIPAA posture (summary)

When `profile: hipaa`, the stack enables a modular overlay: customer-managed KMS
with rotation, CloudTrail + long-retention CloudWatch logs, encrypted RDS/EBS/S3
and Secrets Manager, TLS everywhere, and **SSM-only** operator access (no SSH).
Staging refreshes always run PHI neutralization. Details:
[`docs/hipaa-compliance-map.md`](docs/hipaa-compliance-map.md).

**Hard rule:** HIPAA tenants must use `mode: dedicated` + `hipaa-overlay`.
Shared-host packing is standard-profile only.

## Release status

**Public Beta (`v0.1.0-beta`).** The first public release is the `v0.1.0-beta`
pre-release. Remaining [`docs/release-checklist.md`](docs/release-checklist.md)
items are tracked toward a stable `v1.0.0`.

## License

Copyright 2026 Optivantage Solutions. Licensed under the [Apache License 2.0](LICENSE).
