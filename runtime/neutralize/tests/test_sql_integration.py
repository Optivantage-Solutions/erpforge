# SPDX-License-Identifier: Apache-2.0
"""Live PostgreSQL integration tests for SQL neutralization."""

from __future__ import annotations

import pytest

from neutralize.hashing import hash_email, tokenize
from neutralize.sql import neutralize_sql

pytestmark = pytest.mark.integration


def test_sql_dry_run_against_postgres_does_not_mutate(staging_schema: str):
    import psycopg

    before = {}
    with psycopg.connect(staging_schema) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, email FROM res_partner WHERE id = 2")
            before["partner"] = cur.fetchone()
            cur.execute("SELECT value FROM ir_config_parameter WHERE key = 'web.base.url'")
            before["url"] = cur.fetchone()[0]

    result = neutralize_sql(
        staging_schema,
        dry_run=True,
        run_salt="integration-salt",
        staging_url="https://staging.acme.example",
    )
    assert result.dry_run is True
    assert result.applied_updates == 0
    assert result.planned_updates > 0

    with psycopg.connect(staging_schema) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, email FROM res_partner WHERE id = 2")
            assert cur.fetchone() == before["partner"]
            cur.execute("SELECT value FROM ir_config_parameter WHERE key = 'web.base.url'")
            assert cur.fetchone()[0] == before["url"]


def test_sql_apply_pseudonymizes_and_traps_mail(staging_schema: str):
    import psycopg

    salt = "integration-apply-salt"
    result = neutralize_sql(
        staging_schema,
        dry_run=False,
        run_salt=salt,
        staging_url="https://staging.acme.example",
        extra_rules=[
            {"table": "patient_patient", "column": "ssn", "strategy": "null"},
            {"table": "patient_patient", "column": "name", "strategy": "tokenize"},
            {"table": "patient_patient", "column": "phone", "strategy": "hash_phone"},
        ],
    )
    assert result.dry_run is False
    assert result.applied_updates > 0

    with psycopg.connect(staging_schema) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, email, phone, ssn, comment FROM res_partner WHERE id = 2")
            name, email, phone, ssn, comment = cur.fetchone()
            assert name == tokenize("Jane Patient", salt)
            assert email == hash_email("jane.phi@hospital.example", salt)
            assert "jane.phi" not in email
            assert ssn is None
            assert comment is None
            assert phone.startswith("+1555")

            cur.execute("SELECT login, password, totp_secret FROM res_users WHERE id = 2")
            login, password, totp = cur.fetchone()
            assert login.startswith("staging.user.")
            assert password != "prod-user-hash"
            assert totp is None

            cur.execute("SELECT login FROM res_users WHERE id = 1")
            assert cur.fetchone()[0] == "admin"

            cur.execute("SELECT smtp_host, smtp_port, active FROM ir_mail_server LIMIT 1")
            host, port, active = cur.fetchone()
            assert host == "mailpit"
            assert port == 1025
            assert active is False

            cur.execute("SELECT active FROM fetchmail_server LIMIT 1")
            assert cur.fetchone()[0] is False

            cur.execute("SELECT active FROM ir_cron WHERE name = 'Mail: Fetchmail'")
            assert cur.fetchone()[0] is False

            cur.execute("SELECT value FROM ir_config_parameter WHERE key = 'web.base.url'")
            assert cur.fetchone()[0] == "https://staging.acme.example"
            cur.execute(
                "SELECT value FROM ir_config_parameter WHERE key = 'database.is_neutralized'"
            )
            assert cur.fetchone()[0] == "true"
            cur.execute("SELECT value FROM ir_config_parameter WHERE key = 'ribbon.name'")
            assert "STAGING" in cur.fetchone()[0]

            cur.execute("SELECT value FROM ir_config_parameter WHERE key = 'database.secret'")
            assert cur.fetchone()[0].startswith("REDACTED-")

            cur.execute("SELECT client_secret, active FROM auth_oauth_provider LIMIT 1")
            secret, active = cur.fetchone()
            assert secret.startswith("REDACTED-")
            assert active is False

            cur.execute("SELECT ssn, name FROM patient_patient LIMIT 1")
            p_ssn, p_name = cur.fetchone()
            assert p_ssn is None
            assert p_name.startswith("STAGING-")

            cur.execute("SELECT subject, body FROM mail_message LIMIT 1")
            subject, body = cur.fetchone()
            assert "PHI Subject" not in subject
            assert "999-88-7777" not in (body or "")
