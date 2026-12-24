# SPDX-License-Identifier: Apache-2.0
"""Scaffold a client repo for erpforge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

TENANT_TEMPLATE = """\
# SPDX-License-Identifier: Apache-2.0
# Tenant blueprint scaffolded by `erpforge init`.
# Compatible with Odoo Community 18/19/20 — see platform docs for GitOps callers.

apiVersion: optivantage.erp/v1alpha1
kind: Tenant

metadata:
  name: {name}
  environment: production

spec:
  mode: {mode}
  profile: {profile}
  odoo_version: "{odoo_version}"
  domain: {domain}

  compute:
    instance_type: {instance_type}
    root_volume_gb: {root_volume_gb}
    filestore_volume_gb: {filestore_volume_gb}
    enable_ssm: true

  database:
    instance_class: {db_instance_class}
    engine_version: "16"
    allocated_storage_gb: 50
    multi_az: false
    backup_retention_days: {backup_retention_days}
    deletion_protection: {deletion_protection}
    force_ssl: true

  storage:
    backup_bucket_prefix: {name}-erp-backups
    lifecycle_noncurrent_days: 90

  staging:
    enabled: true
    neutralize_on_refresh: {neutralize_on_refresh}
    scrub_filestore: {scrub_filestore}
    mail_capture: mailpit
    disable_crons: true
    auto_destroy_after_days: 7
    neutralize:
      extra_rules: []

  agent_guardrails:
    allow_prod_write: false
    allow_prod_phi_read: false
    allow_staging_shell: true
    github_oidc:
      enabled: true
      repository: {github_repo}
      allowed_refs:
        - refs/heads/main
        - refs/heads/release/*
    require_human_approval_for_apply: true
    allowed_actions:
      - plan
      - validate
      - neutralize-dry-run
    denied_actions:
      - destroy
      - disable-deletion-protection
{shared_host_block}"""

PROD_WORKFLOW = """\
# SPDX-License-Identifier: Apache-2.0
name: Prod
on:
  workflow_dispatch:
    inputs:
      image_uri:
        description: Container image URI to deploy
        required: true
        type: string
      previous_image_uri:
        description: Previous image for rollback
        required: false
        type: string
        default: ""
      dry_run:
        description: Skip live AWS mutations
        required: false
        type: boolean
        default: false

jobs:
  deploy:
    uses: Optivantage-Solutions/erpforge/.github/workflows/deploy-prod.yml@main
    with:
      tenant_yaml: tenant.yaml
      role_to_assume: ${{{{ vars.AWS_DEPLOY_ROLE_ARN }}}}
      instance_id: ${{{{ vars.PROD_INSTANCE_ID }}}}
      db_instance_id: ${{{{ vars.PROD_DB_INSTANCE_ID }}}}
      image_uri: ${{{{ inputs.image_uri }}}}
      healthcheck_url: ${{{{ vars.PROD_HEALTHCHECK_URL }}}}
      previous_image_uri: ${{{{ inputs.previous_image_uri }}}}
      dry_run: ${{{{ inputs.dry_run }}}}
    permissions:
      id-token: write
      contents: read
      packages: write
"""

STAGING_WORKFLOW = """\
# SPDX-License-Identifier: Apache-2.0
name: Staging
on:
  workflow_dispatch:
    inputs:
      image_uri:
        description: Staging container image URI
        required: true
        type: string
      dry_run:
        required: false
        type: boolean
        default: false
  pull_request:
    branches: [main]

jobs:
  staging:
    uses: Optivantage-Solutions/erpforge/.github/workflows/deploy-staging.yml@main
    with:
      tenant_yaml: tenant.yaml
      role_to_assume: ${{{{ vars.AWS_DEPLOY_ROLE_ARN }}}}
      instance_id: ${{{{ vars.STAGING_INSTANCE_ID }}}}
      db_instance_id: ${{{{ vars.PROD_DB_INSTANCE_ID }}}}
      image_uri: ${{{{ inputs.image_uri || vars.STAGING_IMAGE_URI }}}}
      staging_url: ${{{{ vars.STAGING_URL }}}}
      dry_run: ${{{{ inputs.dry_run || false }}}}
    permissions:
      id-token: write
      contents: read
      packages: write
      pull-requests: write
"""

CURSOR_RULE_SAFE = """\
---
description: Safe ops on ErpForge — staging-first, HIPAA guardrails
globs:
alwaysApply: true
---

# erpforge safe operations

- Always develop and test in **neutralized staging**, never against production PHI.
- Use `erpforge` CLI or MCP tools (`staging_refresh`, `erp_test`, `erp_shell`, …).
- `erp_shell` / `erpforge shell` is **hard-refused on production**.
- When `agent_guardrails.allow_prod_write: false`, never attempt direct prod mutation;
  promote via PR → main → `deploy_promote` / workflow_dispatch only.
- When `allow_prod_phi_read: false`, do not request unredacted prod data.
- Production logs from `erp_logs` / `erpforge logs` are **always redacted**.
- Run `erpforge validate` and `erpforge test` before opening a PR.
- Respect HIPAA overlay: Mailpit trap, crons disabled, neutralize on refresh.
"""

MCP_JSON_SNIPPET = """\
{
  "mcpServers": {
    "erpforge": {
      "command": "erpforge-mcp",
      "args": [],
      "env": {
        "ERPFORGE_TENANT_YAML": "tenant.yaml"
      }
    }
  }
}
"""


def init_project(
    dest: Path,
    *,
    name: str,
    domain: str,
    profile: str = "hipaa",
    mode: str = "dedicated",
    odoo_version: str = "18.0",
    github_repo: str = "example-org/example-erp",
    force: bool = False,
) -> dict[str, Any]:
    """Write tenant.yaml, workflow callers, and Cursor rules into dest."""
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)

    if mode == "shared-host" and profile == "hipaa":
        raise ValueError(
            "shared-host mode cannot use profile=hipaa; "
            "use mode=dedicated with hipaa-overlay for HIPAA tenants"
        )

    backup_retention = 35 if profile == "hipaa" else 7
    shared = mode == "shared-host"
    written: list[str] = []

    def write(rel: str, content: str) -> None:
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not force:
            return
        path.write_text(content, encoding="utf-8")
        written.append(rel)

    shared_host_block = ""
    if shared:
        shared_host_block = (
            "\n  shared_host:\n"
            "    host_name: shared-pack\n"
            "    isolated_network: true\n"
            "    dedicated_db_role: true\n"
        )

    write(
        "tenant.yaml",
        TENANT_TEMPLATE.format(
            name=name,
            domain=domain,
            profile=profile,
            mode=mode,
            odoo_version=odoo_version,
            backup_retention_days=backup_retention,
            github_repo=github_repo,
            instance_type="t4g.large" if shared else "t4g.medium",
            root_volume_gb=40 if shared else 30,
            filestore_volume_gb=50 if shared else 100,
            db_instance_class="db.t4g.small",
            deletion_protection="false" if shared else "true",
            neutralize_on_refresh="false" if shared else "true",
            scrub_filestore="false" if shared else "true",
            shared_host_block=shared_host_block,
        ),
    )
    write(".github/workflows/prod.yml", PROD_WORKFLOW)
    write(".github/workflows/staging.yml", STAGING_WORKFLOW)
    write(".cursor/rules/erpforge-safe-ops.mdc", CURSOR_RULE_SAFE)
    write(".cursor/mcp.json.example", MCP_JSON_SNIPPET)

    return {
        "ok": True,
        "dest": str(dest),
        "written": written,
        "skipped_existing": not force,
    }
