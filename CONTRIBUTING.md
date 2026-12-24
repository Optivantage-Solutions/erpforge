# Contributing to ErpForge

<!-- SPDX-License-Identifier: Apache-2.0 -->

Thanks for helping improve this open-source, agent-native AWS hosting platform
for ERP Community deployments (compatible with Odoo Community 18/19/20).

## Ground rules

1. Follow the [Code of Conduct](CODE_OF_CONDUCT.md).
2. Never commit secrets, AWS credentials, PHI, or real customer dumps.
3. Keep project identity **trademark-safe**: CLI/`erpforge`, MCP/`erpforge-mcp`,
   module prefixes, and sample domains must not use the trademarked product
   name as a brand label. Compatibility references in prose are fine.
4. HIPAA / PHI workloads stay on `mode: dedicated` + `profile: hipaa`. Do not
   add shared-host paths that accept `profile: hipaa`.
5. Platform CI must stay **zero-credential** (no live AWS calls in
   `.github/workflows/ci.yml`).

## Development setup

```bash
# Agent control plane
cd agent && pip install -e ".[dev]"
erpforge --help

# PHI neutralizer
cd runtime/neutralize && pip install -e ".[dev]"

# Shared-host tenant renderer
cd runtime/shared_tenant && pip install -e ".[dev]"

# OpenTofu examples (no AWS required for validate)
cd infra/terraform/examples/shared-host
tofu init -backend=false && tofu validate
```

## Tests & linters (local)

Match CI before opening a PR:

```bash
# Agent
cd agent && ruff check erpforge tests && pytest tests/ -q

# Neutralize (needs local Postgres for integration)
cd runtime/neutralize && ruff check neutralize tests && pytest tests/ -q

# Shared-tenant renderer
cd runtime/shared_tenant && ruff check shared_tenant tests && pytest tests/ -q

# Shell
shellcheck -x runtime/scripts/*.sh runtime/scripts/lib/*.sh

# Compose
docker compose -f runtime/docker/docker-compose.yml config >/dev/null
DOMAIN=ci.example.invalid ERP_DOMAIN=ci.example.invalid \
  DB_HOST=db.example.invalid DB_PASSWORD=ci-only \
  docker compose -f runtime/docker/docker-compose.aws.yml config >/dev/null
docker compose -f runtime/docker/shared-host/docker-compose.yml config >/dev/null

# Terraform
tofu fmt -check -recursive infra/terraform
```

## Pull requests

- Branch from `main`; keep PRs focused.
- Update docs when behavior or module surfaces change.
- Add/adjust pytest coverage for validation guardrails (especially
  `shared-host` + `hipaa` rejection and tenant rendering).
- Do not enable GitHub Actions secrets that break zero-credential CI.

## Security issues

See [SECURITY.md](SECURITY.md) — do not file public issues for vulnerabilities
or PHI exposure risks.

## License

By contributing, you agree your contributions are licensed under the Apache
License 2.0 (see [LICENSE](LICENSE)).
