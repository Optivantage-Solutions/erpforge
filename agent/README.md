<!-- SPDX-License-Identifier: Apache-2.0 -->

# erpforge — agent control plane

Trademark-safe CLI (`erpforge`) and local MCP server (`erpforge-mcp`) for
**ErpForge**. Compatible with Odoo Community 18/19/20; project identity names
intentionally avoid the trademarked ERP vendor name.

## Install

```bash
cd agent
pip install -e ".[dev]"
erpforge --help
```

## Commands

| Command | Purpose |
| --- | --- |
| `erpforge init` | Scaffold `tenant.yaml` (`--mode dedicated\|shared-host`), workflows, Cursor rules |
| `erpforge validate` | JSON Schema + HIPAA invariants + shared-host/HIPAA rejection |
| `erpforge staging-create` / `staging-refresh` | Trigger staging workflow or local script (`--dry-run`) |
| `erpforge test` | Targeted module tests → structured JSON summary |
| `erpforge logs` | Fetch/filter logs with mandatory prod PII/PHI/secret redaction |
| `erpforge shell` | Run `odoo-bin shell` snippets in **staging only** |
| `erpforge deploy` / `rollback` | GitHub Actions workflow dispatch (guardrail-gated) |
| `erpforge hipaa-audit` | Mockable AWS HIPAA checklist (JSON + table) |

## Guardrails

Read from `spec.agent_guardrails` in `tenant.yaml` (defaults):

- `allow_prod_write: false`
- `allow_prod_phi_read: false`
- `allow_staging_shell: true`

Enforced in code for both CLI and MCP — not prompt-only.

Additional hard rule: `mode: shared-host` cannot combine with `profile: hipaa`
(PHI must use `dedicated` + `hipaa-overlay`).

## MCP

```bash
erpforge-mcp   # stdio MCP server
```

See [`docs/cursor-mcp.md`](../docs/cursor-mcp.md) for a drop-in `.cursor/mcp.json`.
