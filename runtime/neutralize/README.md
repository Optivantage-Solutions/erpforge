# Staging PHI Neutralization

<!-- SPDX-License-Identifier: Apache-2.0 -->

Phase 2 delivers a **production-ready, deterministic** SQL + filestore
neutralization engine for staging refreshes. Compatible with Odoo Community
18/19/20 database and filestore layouts.

## Why both SQL and filestore?

Neutralizing database columns is necessary but **not sufficient**. Attachment
binaries on disk (and in backup tarballs) can contain PHI even after row-level
scrubbing. Always run:

1. `neutralize_sql` — salted pseudonymization + Mailpit/cron/secret hardening.
2. `scrub_filestore` — replace on-disk PHI attachments with tiny placeholders.

## CLI

```bash
# Dry-run (default) — plans without mutating
python -m neutralize sql --database-url "$DATABASE_URL" --dry-run
python -m neutralize filestore --filestore-root /var/lib/erp/filestore --dry-run

# Apply
python -m neutralize sql --database-url "$DATABASE_URL" --apply \
  --staging-url https://staging.example.com \
  --tenant-yaml examples/tenant.yaml

python -m neutralize filestore --filestore-root /var/lib/erp/filestore \
  --database-url "$DATABASE_URL" --apply

# Combined
python -m neutralize all --database-url "$DATABASE_URL" \
  --filestore-root /var/lib/erp/filestore --apply
```

Both modes emit a JSON audit report on stdout. The ephemeral run salt is never
printed — only a short fingerprint for correlation.

## What gets neutralized

| Area | Behavior |
| --- | --- |
| `res_partner` | Names, emails, phones, addresses, notes, VAT/SSN-like refs |
| `res_users` | Non-admin logins hashed; passwords reset; TOTP cleared |
| `mail_message` / `mail_mail` | Subjects + bodies pseudonymized |
| `ir_mail_server` | Disabled + rewritten to Mailpit `mailpit:1025` |
| `fetchmail_server` | Disabled |
| `ir_cron` | Non-essential crons disabled |
| OAuth / payments / IAP / config secrets | Scrubbed or deactivated |
| Staging markers | `web.base.url`, `database.is_neutralized=true`, ribbon banner |
| Filestore | Business attachments → placeholder blobs; static assets preserved |
| `neutralize.extra_rules` | Custom table/column scrub hooks from `tenant.yaml` |

## Dry-run vs apply

| Mode | SQL | Filestore |
| --- | --- | --- |
| `--dry-run` (default) | Counts/plans; rolls back | Inventories; no writes |
| `--apply` | Commits deterministic UPDATEs | Replaces binaries + syncs `ir_attachment` |

## Tests

```bash
cd runtime/neutralize
pip install -e ".[dev]"
# Unit + integration (requires PostgreSQL; CI provides postgres:16 service)
export NEUTRALIZE_DATABASE_URL=postgresql://erp:erp@127.0.0.1:5432/erp
python -m pytest tests/ -q
```
