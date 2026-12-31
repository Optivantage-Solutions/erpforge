# Client standard scripts

Scripts for [the new client checklist](../../docs/new-client-checklist.md).
They work for any client: every client-specific value comes from a per-client
YAML config. [`example-client.yaml`](example-client.yaml) is the neutral
template. Keep real configs outside the repository.

| File | Purpose |
|---|---|
| `client_standard.py` | Validates a config and builds the script piped into `odoo shell` (`seed`, `audit`, `check`). |
| `odoo_seed.py` | Seed logic. Dry run by default, read-only. Fills only empty values, never overwrites, never sends mail. |
| `odoo_audit.py` | Read-only database audit, one PASS/FAIL line per check. |
| `host_audit.sh` | Read-only host and public checks: `odoo.conf`, Caddy block, daily backup, HTTPS, redirect, database manager, websocket upgrade and routing, runtime worker count, login page. |
| `check_upgrade_order.py` | Read-only pre-upgrade check: every changed module on disk must be part of the current upgrade. See [module releases](../../docs/module-releases.md). |
| `client_config.py` | Config loader. Rejects secret-looking keys and embeds logo and photo files. |

Requires Python 3 with PyYAML on the machine that builds the script. The
database side runs inside `odoo shell` and needs nothing extra.

## Examples

~~~bash
python3 client_standard.py check --config /private/example-client.yaml

# dry run (read-only)
python3 client_standard.py seed --config /private/example-client.yaml > /tmp/seed.py
# pipe /tmp/seed.py into: odoo shell -d <database> --no-http

# apply on a new database, or on a live one only after approval and a verified backup
python3 client_standard.py seed --config /private/example-client.yaml --apply --commit > /tmp/seed.py

python3 client_standard.py audit --config /private/example-client.yaml > /tmp/audit.py
~~~

Optional replacements, each off by default and enabled separately:
`--replace legal_name`, `--replace address`, `--replace logo`.

```bash
python3 -m unittest discover -s scripts/client-standard -p "test_*.py"
```

Seed actions: FILL, REPLACE, OK, SKIP, FALLBACK, PENDING, NO_VALUE, MISSING, ERROR, N/A.
Audit results: PASS, FAIL, WARN, PENDING, INFO.
