<!-- SPDX-License-Identifier: Apache-2.0 -->

# Cursor MCP setup (Phase 3)

Plug the local **ErpForge** (`erpforge-mcp`) MCP server into Cursor so coding agents can stage,
test, log, shell (staging only), promote, and run HIPAA audits without a
hosting panel.

## Install

From this repository:

```bash
cd agent
pip install -e ".[mcp]"
# or: pip install -e ".[dev]"
which erpforge-mcp
```

## Drop-in `.cursor/mcp.json`

```json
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
```

If `erpforge-mcp` is not on `PATH`, use the absolute path to the executable from
your virtualenv, for example:

```json
{
  "mcpServers": {
    "erpforge": {
      "command": "/path/to/venv/bin/erpforge-mcp",
      "args": [],
      "env": {
        "ERPFORGE_TENANT_YAML": "tenant.yaml"
      }
    }
  }
}
```

## Tools exposed

| Tool | Notes |
| --- | --- |
| `staging_create` | Workflow or script; prefer `--dry-run` / `dry_run: true` |
| `staging_refresh` | Snapshot → neutralize → deploy staging |
| `erp_test` | Structured JSON pass/fail summary |
| `erp_logs` | **Production always redacted** |
| `erp_shell` | **Hard-locked to staging** |
| `deploy_promote` | `deploy-prod.yml` workflow_dispatch only |
| `deploy_rollback` | Rollback via workflow_dispatch |
| `hipaa_audit` | Mockable AWS checklist (JSON/table) |

## Cursor rules

Copy ready-to-use rules from [`agent/cursor-rules/`](../agent/cursor-rules/)
into your client repo's `.cursor/rules/` (or run `erpforge init`).

List tools without starting stdio:

```bash
erpforge-mcp --list-tools
```
