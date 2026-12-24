# SPDX-License-Identifier: Apache-2.0
"""Deterministic SQL neutralization for staging databases."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from .hashing import (
    generate_run_salt,
    hash_email,
    hash_login,
    hash_phone,
    hash_vat,
    staging_password_hash,
    tokenize,
)
from .rules import (
    DEFAULT_STRUCTURAL_ACTIONS,
    SENSITIVE_CONFIG_KEYS,
    STRATEGY_EMPTY,
    STRATEGY_HASH_EMAIL,
    STRATEGY_HASH_LOGIN,
    STRATEGY_HASH_PHONE,
    STRATEGY_HASH_VAT,
    STRATEGY_NULL,
    STRATEGY_PRESERVE_ADMIN_HASH_REST,
    STRATEGY_RESET_PASSWORD,
    STRATEGY_TOKENIZE,
    merge_targets,
)

# Public alias kept for Phase 1 contract compatibility.
DEFAULT_SQL_TARGETS = merge_targets()


@dataclass
class NeutralizeSqlResult:
    """Machine-readable report for audit evidence."""

    mode: str
    dry_run: bool
    database_url_redacted: str
    targets: list[dict[str, str]] = field(default_factory=list)
    planned_updates: int = 0
    applied_updates: int = 0
    run_salt_fingerprint: str = ""
    statements: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _redact_database_url(url: str) -> str:
    if not url:
        return ""
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        if "@" in rest:
            _, hostpart = rest.rsplit("@", 1)
            return f"{scheme}://***:***@{hostpart}"
    return "***"


def _salt_fingerprint(salt: str) -> str:
    # Never emit the raw salt — only a short fingerprint for audit correlation.
    return tokenize("fingerprint", salt, prefix="SALT")[-12:]


def _connect(database_url: str):
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - exercised when deps missing
        raise RuntimeError(
            "psycopg is required for SQL neutralize apply/dry-run against a live DB. "
            "Install with: pip install 'psycopg[binary]>=3.1'"
        ) from exc
    return psycopg.connect(database_url)


def _table_exists(cur, table: str) -> bool:
    cur.execute(
        """
        SELECT 1
          FROM information_schema.tables
         WHERE table_schema = 'public' AND table_name = %s
        """,
        (table,),
    )
    return cur.fetchone() is not None


def _column_exists(cur, table: str, column: str) -> bool:
    cur.execute(
        """
        SELECT 1
          FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name = %s
           AND column_name = %s
        """,
        (table, column),
    )
    return cur.fetchone() is not None


def _transform(strategy: str, value: Any, salt: str) -> Any:
    if strategy == STRATEGY_TOKENIZE:
        return tokenize(value, salt)
    if strategy == STRATEGY_HASH_EMAIL:
        return hash_email(value, salt)
    if strategy == STRATEGY_HASH_PHONE:
        return hash_phone(value, salt)
    if strategy == STRATEGY_HASH_LOGIN:
        return hash_login(value, salt)
    if strategy == STRATEGY_HASH_VAT:
        return hash_vat(value, salt)
    if strategy == STRATEGY_NULL:
        return None
    if strategy == STRATEGY_EMPTY:
        return ""
    if strategy == STRATEGY_RESET_PASSWORD:
        return staging_password_hash()
    raise ValueError(f"unsupported strategy: {strategy}")


def _apply_column_target(
    cur,
    target: dict[str, str],
    salt: str,
    *,
    dry_run: bool,
) -> tuple[int, list[str]]:
    table = target["table"]
    column = target["column"]
    strategy = target["strategy"]
    statements: list[str] = []

    if not _table_exists(cur, table) or not _column_exists(cur, table, column):
        statements.append(f"-- skip missing {table}.{column}")
        return 0, statements

    if strategy == STRATEGY_PRESERVE_ADMIN_HASH_REST:
        cur.execute(
            f'SELECT id, "{column}" FROM "{table}" '
            f"WHERE id <> 1 AND COALESCE(login, '') NOT IN ('admin', 'public')"
        )
        rows = cur.fetchall()
        count = 0
        for row_id, value in rows:
            new_value = hash_login(value, salt)
            statements.append(
                f'UPDATE "{table}" SET "{column}" = %s WHERE id = {row_id}'
            )
            if not dry_run:
                cur.execute(
                    f'UPDATE "{table}" SET "{column}" = %s WHERE id = %s',
                    (new_value, row_id),
                )
            count += 1
        # Partner email scrubbing is handled by res_partner targets.
        if _column_exists(cur, table, "totp_secret"):
            statements.append(f'UPDATE "{table}" SET totp_secret = NULL WHERE id <> 1')
            if not dry_run:
                cur.execute(f'UPDATE "{table}" SET totp_secret = NULL WHERE id <> 1')
        return count, statements

    if strategy == STRATEGY_RESET_PASSWORD:
        cur.execute(f'SELECT COUNT(*) FROM "{table}" WHERE id <> 1')
        count = int(cur.fetchone()[0])
        statements.append(
            f'UPDATE "{table}" SET "{column}" = <staging-password-hash> WHERE id <> 1'
        )
        if not dry_run and count:
            cur.execute(
                f'UPDATE "{table}" SET "{column}" = %s WHERE id <> 1',
                (staging_password_hash(),),
            )
        return count, statements

    cur.execute(f'SELECT id, "{column}" FROM "{table}"')
    rows = cur.fetchall()
    count = 0
    for row_id, value in rows:
        # Skip already-null when strategy is null to keep counts meaningful for PHI fields.
        if strategy == STRATEGY_NULL and value is None:
            continue
        new_value = _transform(strategy, value, salt)
        statements.append(f'UPDATE "{table}" SET "{column}" = %s WHERE id = {row_id}')
        if not dry_run:
            cur.execute(
                f'UPDATE "{table}" SET "{column}" = %s WHERE id = %s',
                (new_value, row_id),
            )
        count += 1
    return count, statements


def _scrub_mail_bodies(cur, table: str, salt: str, *, dry_run: bool) -> tuple[int, list[str]]:
    statements: list[str] = []
    if not _table_exists(cur, table):
        return 0, [f"-- skip missing {table}"]
    updates = 0
    for column, strategy in (
        ("body", STRATEGY_TOKENIZE),
        ("body_html", STRATEGY_TOKENIZE),
        ("subject", STRATEGY_TOKENIZE),
        ("email_from", STRATEGY_HASH_EMAIL),
        ("email_to", STRATEGY_HASH_EMAIL),
        ("reply_to", STRATEGY_HASH_EMAIL),
    ):
        if not _column_exists(cur, table, column):
            continue
        cur.execute(
            f'SELECT id, "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'
        )
        rows = cur.fetchall()
        for row_id, value in rows:
            new_value = _transform(strategy, value, salt)
            statements.append(f'UPDATE "{table}" SET "{column}" = %s WHERE id = {row_id}')
            if not dry_run:
                cur.execute(
                    f'UPDATE "{table}" SET "{column}" = %s WHERE id = %s',
                    (new_value, row_id),
                )
            updates += 1
    return updates, statements


def _disable_mail_servers(
    cur, table: str, *, dry_run: bool, mailpit: bool = False
) -> tuple[int, list[str]]:
    statements: list[str] = []
    if not _table_exists(cur, table):
        return 0, [f"-- skip missing {table}"]
    cur.execute(f'SELECT COUNT(*) FROM "{table}"')
    count = int(cur.fetchone()[0])
    sets: list[str] = []
    params: list[Any] = []
    if _column_exists(cur, table, "active"):
        sets.append("active = FALSE")
    if mailpit:
        if _column_exists(cur, table, "smtp_host"):
            sets.append("smtp_host = %s")
            params.append("mailpit")
        if _column_exists(cur, table, "smtp_port"):
            sets.append("smtp_port = %s")
            params.append(1025)
        if _column_exists(cur, table, "smtp_encryption"):
            sets.append("smtp_encryption = %s")
            params.append("none")
        if _column_exists(cur, table, "smtp_user"):
            sets.append("smtp_user = NULL")
        if _column_exists(cur, table, "smtp_pass"):
            sets.append("smtp_pass = NULL")
    if not sets:
        return 0, statements
    sql = f'UPDATE "{table}" SET {", ".join(sets)}'
    statements.append(sql if not params else sql + " -- mailpit rewrite")
    if not dry_run and count:
        cur.execute(sql, params)
    return count, statements


def _disable_nonessential_crons(cur, *, dry_run: bool) -> tuple[int, list[str]]:
    statements: list[str] = []
    if not _table_exists(cur, "ir_cron"):
        return 0, ["-- skip missing ir_cron"]
    if not _column_exists(cur, "ir_cron", "active"):
        return 0, statements

    # Keep only a tiny allowlist of identity/bootstrap crons if present; disable the rest.
    allow = ("Base: Auto-vacuum", "Base: Auto-vacuum records")
    name_col = (
        "cron_name"
        if _column_exists(cur, "ir_cron", "cron_name")
        else ("name" if _column_exists(cur, "ir_cron", "name") else None)
    )
    if name_col:
        cur.execute(
            f"SELECT COUNT(*) FROM ir_cron WHERE active IS TRUE "
            f"AND COALESCE({name_col}, '') <> ALL(%s)",
            (list(allow),),
        )
        count = int(cur.fetchone()[0])
        sql = (
            f"UPDATE ir_cron SET active = FALSE WHERE active IS TRUE "
            f"AND COALESCE({name_col}, '') <> ALL(%s)"
        )
        statements.append(sql)
        if not dry_run and count:
            cur.execute(sql, (list(allow),))
        return count, statements

    cur.execute("SELECT COUNT(*) FROM ir_cron WHERE active IS TRUE")
    count = int(cur.fetchone()[0])
    statements.append("UPDATE ir_cron SET active = FALSE")
    if not dry_run and count:
        cur.execute("UPDATE ir_cron SET active = FALSE")
    return count, statements


def _upsert_config(cur, key: str, value: str, *, dry_run: bool) -> tuple[int, list[str]]:
    statements: list[str] = []
    if not _table_exists(cur, "ir_config_parameter"):
        return 0, ["-- skip missing ir_config_parameter"]
    statements.append(f"UPSERT ir_config_parameter key={key}")
    if dry_run:
        return 1, statements
    cur.execute("SELECT id FROM ir_config_parameter WHERE key = %s", (key,))
    row = cur.fetchone()
    if row:
        cur.execute(
            "UPDATE ir_config_parameter SET value = %s WHERE key = %s",
            (value, key),
        )
    else:
        # Minimal insert — set create_uid/write_uid when those columns exist.
        cols = ["key", "value"]
        cur.execute(
            """
            SELECT column_name FROM information_schema.columns
             WHERE table_schema='public' AND table_name='ir_config_parameter'
            """
        )
        existing = {r[0] for r in cur.fetchall()}
        values: list[Any] = [key, value]
        if "create_uid" in existing:
            cols.append("create_uid")
            values.append(1)
        if "write_uid" in existing:
            cols.append("write_uid")
            values.append(1)
        placeholders = ", ".join(["%s"] * len(values))
        cur.execute(
            f"INSERT INTO ir_config_parameter ({', '.join(cols)}) VALUES ({placeholders})",
            values,
        )
    return 1, statements


def _scrub_config_secrets(cur, salt: str, *, dry_run: bool) -> tuple[int, list[str]]:
    statements: list[str] = []
    if not _table_exists(cur, "ir_config_parameter"):
        return 0, ["-- skip missing ir_config_parameter"]
    updates = 0
    for key in SENSITIVE_CONFIG_KEYS:
        cur.execute(
            "SELECT id, value FROM ir_config_parameter WHERE key = %s",
            (key,),
        )
        row = cur.fetchone()
        if not row:
            continue
        new_value = tokenize(f"{key}:{row[1]}", salt, prefix="REDACTED")
        statements.append(f"UPDATE ir_config_parameter SET value=<redacted> WHERE key={key}")
        if not dry_run:
            cur.execute(
                "UPDATE ir_config_parameter SET value = %s WHERE key = %s",
                (new_value, key),
            )
        updates += 1
    return updates, statements


def _scrub_secret_table(
    cur,
    table: str,
    columns: list[str],
    salt: str,
    *,
    dry_run: bool,
    disable_active: bool = True,
) -> tuple[int, list[str]]:
    statements: list[str] = []
    if not _table_exists(cur, table):
        return 0, [f"-- skip missing {table}"]
    updates = 0
    if disable_active and _column_exists(cur, table, "active"):
        cur.execute(f'SELECT COUNT(*) FROM "{table}"')
        count = int(cur.fetchone()[0])
        statements.append(f'UPDATE "{table}" SET active = FALSE')
        if not dry_run and count:
            cur.execute(f'UPDATE "{table}" SET active = FALSE')
        updates += count
    for column in columns:
        if not _column_exists(cur, table, column):
            continue
        cur.execute(f'SELECT id, "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL')
        rows = cur.fetchall()
        for row_id, value in rows:
            new_value = tokenize(value, salt, prefix="REDACTED")
            statements.append(f'UPDATE "{table}" SET "{column}" = %s WHERE id = {row_id}')
            if not dry_run:
                cur.execute(
                    f'UPDATE "{table}" SET "{column}" = %s WHERE id = %s',
                    (new_value, row_id),
                )
            updates += 1
    return updates, statements


def _set_staging_markers(
    cur,
    salt: str,
    *,
    dry_run: bool,
    staging_url: str | None,
) -> tuple[int, list[str]]:
    total = 0
    statements: list[str] = []
    url = staging_url or "https://staging.example.invalid"
    n, s = _upsert_config(cur, "web.base.url", url, dry_run=dry_run)
    total += n
    statements.extend(s)
    n, s = _upsert_config(cur, "database.is_neutralized", "true", dry_run=dry_run)
    total += n
    statements.extend(s)
    banner = f"STAGING — PHI neutralized ({_salt_fingerprint(salt)}) — do not use production data"
    n, s = _upsert_config(cur, "ribbon.name", banner, dry_run=dry_run)
    total += n
    statements.extend(s)
    return total, statements


def _run_structural_actions(
    cur,
    salt: str,
    *,
    dry_run: bool,
    staging_url: str | None,
) -> tuple[int, list[str]]:
    total = 0
    statements: list[str] = []
    for action_spec in DEFAULT_STRUCTURAL_ACTIONS:
        action = action_spec["action"]
        if action == "scrub_mail_message":
            n, s = _scrub_mail_bodies(cur, "mail_message", salt, dry_run=dry_run)
        elif action == "scrub_mail_mail":
            n, s = _scrub_mail_bodies(cur, "mail_mail", salt, dry_run=dry_run)
        elif action == "disable_ir_mail_server":
            n, s = _disable_mail_servers(cur, "ir_mail_server", dry_run=dry_run, mailpit=True)
        elif action == "disable_fetchmail_server":
            n, s = _disable_mail_servers(cur, "fetchmail_server", dry_run=dry_run, mailpit=False)
        elif action == "disable_nonessential_crons":
            n, s = _disable_nonessential_crons(cur, dry_run=dry_run)
        elif action == "scrub_ir_config_parameter_secrets":
            n, s = _scrub_config_secrets(cur, salt, dry_run=dry_run)
        elif action == "scrub_auth_oauth_provider":
            n, s = _scrub_secret_table(
                cur,
                "auth_oauth_provider",
                ["client_id", "client_secret", "secret_key"],
                salt,
                dry_run=dry_run,
            )
        elif action == "scrub_payment_provider":
            n, s = _scrub_secret_table(
                cur,
                "payment_provider",
                [
                    "stripe_secret_key",
                    "stripe_publishable_key",
                    "paypal_email_account",
                    "paypal_client_id",
                    "paypal_client_secret",
                ],
                salt,
                dry_run=dry_run,
            )
        elif action == "scrub_iap_account":
            n, s = _scrub_secret_table(
                cur,
                "iap_account",
                ["account_token"],
                salt,
                dry_run=dry_run,
            )
        elif action == "set_staging_markers":
            n, s = _set_staging_markers(cur, salt, dry_run=dry_run, staging_url=staging_url)
        else:
            continue
        total += n
        statements.extend(s)
    return total, statements


def plan_sql_statements(
    targets: list[dict[str, str]] | None = None,
    *,
    include_structural: bool = True,
) -> list[str]:
    """
    Return human-readable planned statement summaries without opening a DB.

    Used by unit tests and dry-run when ``connect=False``.
    """
    selected = targets if targets is not None else merge_targets()
    plans = [
        f'{t["strategy"].upper()} {t["table"]}.{t["column"]}' for t in selected
    ]
    if include_structural:
        plans.extend(a["action"] for a in DEFAULT_STRUCTURAL_ACTIONS)
    return plans


def neutralize_sql(
    database_url: str,
    *,
    dry_run: bool = True,
    targets: list[dict[str, str]] | None = None,
    extra_rules: list[dict[str, Any]] | None = None,
    run_salt: str | None = None,
    staging_url: str | None = None,
    connect: bool | None = None,
    connection_factory: Callable[[str], Any] | None = None,
) -> NeutralizeSqlResult:
    """
    Neutralize PHI/PII columns in a staging database.

    - ``dry_run=True`` (default): plan and optionally count against a live DB;
      never commits mutations.
    - ``dry_run=False`` / apply: execute deterministic UPDATEs and commit.

    When ``connect`` is False (or no URL and no factory), only the rule plan is
    returned — suitable for zero-credential CI unit tests.
    """
    selected = targets if targets is not None else merge_targets(extra_rules)
    salt = run_salt or generate_run_salt()
    notes: list[str] = [
        "Deterministic salted pseudonymization uses an ephemeral run salt "
        "(fingerprint only is reported; raw salt is never persisted).",
        "Staging data is referentially consistent within this run and not "
        "reversible to production PHI.",
    ]

    should_connect = connect if connect is not None else bool(database_url)
    if not should_connect:
        plans = plan_sql_statements(selected)
        return NeutralizeSqlResult(
            mode="sql",
            dry_run=dry_run,
            database_url_redacted=_redact_database_url(database_url),
            targets=selected,
            planned_updates=len(plans),
            applied_updates=0,
            run_salt_fingerprint=_salt_fingerprint(salt),
            statements=plans,
            notes=notes
            + [
                "No database connection opened (connect=False).",
                "Pass a database URL with connect=True for live dry-run counts or --apply.",
            ],
        )

    factory = connection_factory or _connect
    conn = factory(database_url)
    planned = 0
    applied = 0
    statements: list[str] = []
    try:
        with conn:
            with conn.cursor() as cur:
                for target in selected:
                    count, stmts = _apply_column_target(
                        cur, target, salt, dry_run=dry_run
                    )
                    planned += count
                    statements.extend(stmts)
                    if not dry_run:
                        applied += count
                struct_count, struct_stmts = _run_structural_actions(
                    cur, salt, dry_run=dry_run, staging_url=staging_url
                )
                planned += struct_count
                statements.extend(struct_stmts)
                if not dry_run:
                    applied += struct_count
            if dry_run:
                conn.rollback()
                notes.append("Dry-run: transaction rolled back; no mutations committed.")
            else:
                conn.commit()
                notes.append("Apply: mutations committed.")
                notes.append("Mail servers pointed at Mailpit (mailpit:1025) where present.")
                notes.append("Non-essential ir_cron rows disabled.")
    finally:
        conn.close()

    return NeutralizeSqlResult(
        mode="sql",
        dry_run=dry_run,
        database_url_redacted=_redact_database_url(database_url),
        targets=selected,
        planned_updates=planned,
        applied_updates=applied if not dry_run else 0,
        run_salt_fingerprint=_salt_fingerprint(salt),
        statements=statements[:200],
        notes=notes,
    )
