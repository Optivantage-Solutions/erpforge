# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures for neutralize tests."""

from __future__ import annotations

import os

import pytest

DEFAULT_DSN = "postgresql://erp:erp@127.0.0.1:5432/erp"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "integration: tests that require a live PostgreSQL database"
    )


@pytest.fixture(scope="session")
def database_url() -> str:
    return os.environ.get("NEUTRALIZE_DATABASE_URL", DEFAULT_DSN)


@pytest.fixture(scope="session")
def pg_available(database_url: str) -> bool:
    try:
        import psycopg

        with psycopg.connect(database_url, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True
    except Exception:
        return False


@pytest.fixture
def require_pg(pg_available: bool) -> None:
    if not pg_available:
        pytest.skip("PostgreSQL is not available for integration tests")


@pytest.fixture
def staging_schema(database_url: str, require_pg: None):
    """Create a minimal Community-like schema for neutralization tests."""
    import psycopg

    ddl = """
    DROP SCHEMA public CASCADE;
    CREATE SCHEMA public;

    CREATE TABLE res_partner (
      id SERIAL PRIMARY KEY,
      name TEXT,
      email TEXT,
      phone TEXT,
      mobile TEXT,
      street TEXT,
      street2 TEXT,
      city TEXT,
      zip TEXT,
      comment TEXT,
      vat TEXT,
      ssn TEXT
    );

    CREATE TABLE res_users (
      id SERIAL PRIMARY KEY,
      login TEXT,
      password TEXT,
      totp_secret TEXT,
      partner_id INT REFERENCES res_partner(id)
    );

    CREATE TABLE mail_message (
      id SERIAL PRIMARY KEY,
      subject TEXT,
      body TEXT,
      body_html TEXT,
      email_from TEXT
    );

    CREATE TABLE mail_mail (
      id SERIAL PRIMARY KEY,
      subject TEXT,
      body_html TEXT,
      email_to TEXT,
      email_from TEXT
    );

    CREATE TABLE ir_mail_server (
      id SERIAL PRIMARY KEY,
      name TEXT,
      smtp_host TEXT,
      smtp_port INT,
      smtp_encryption TEXT,
      smtp_user TEXT,
      smtp_pass TEXT,
      active BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE fetchmail_server (
      id SERIAL PRIMARY KEY,
      name TEXT,
      active BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE ir_cron (
      id SERIAL PRIMARY KEY,
      name TEXT,
      active BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE ir_config_parameter (
      id SERIAL PRIMARY KEY,
      key TEXT UNIQUE,
      value TEXT,
      create_uid INT,
      write_uid INT
    );

    CREATE TABLE auth_oauth_provider (
      id SERIAL PRIMARY KEY,
      name TEXT,
      client_id TEXT,
      client_secret TEXT,
      active BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE payment_provider (
      id SERIAL PRIMARY KEY,
      name TEXT,
      stripe_secret_key TEXT,
      stripe_publishable_key TEXT,
      active BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE iap_account (
      id SERIAL PRIMARY KEY,
      name TEXT,
      account_token TEXT,
      active BOOLEAN DEFAULT TRUE
    );

    CREATE TABLE ir_attachment (
      id SERIAL PRIMARY KEY,
      name TEXT,
      res_model TEXT,
      res_id INT,
      store_fname TEXT,
      checksum TEXT,
      file_size INT,
      mimetype TEXT,
      url TEXT,
      type TEXT
    );

    -- Healthcare vertical custom PHI table (exercises extra_rules).
    CREATE TABLE patient_patient (
      id SERIAL PRIMARY KEY,
      name TEXT,
      ssn TEXT,
      phone TEXT
    );

    INSERT INTO res_partner (id, name, email, phone, mobile, street, city, vat, ssn, comment)
    VALUES
      (1, 'Admin Partner', 'admin@example.com', '+15551110000', '+15551110001',
       '1 Admin Way', 'Metro', 'VAT-ADMIN', '111-22-3333', 'admin note'),
      (2, 'Jane Patient', 'jane.phi@hospital.example', '+15552220000', '+15552220001',
       '99 PHI Street', 'Clinicville', 'VAT-JANE', '999-88-7777', 'PHI clinical note');
    SELECT setval('res_partner_id_seq', 2);

    INSERT INTO res_users (id, login, password, totp_secret, partner_id) VALUES
      (1, 'admin', 'prod-admin-hash', NULL, 1),
      (2, 'jane.phi', 'prod-user-hash', 'totp-secret', 2);
    SELECT setval('res_users_id_seq', 2);

    INSERT INTO mail_message (subject, body, body_html, email_from) VALUES
      ('PHI Subject', '<p>Patient SSN 999-88-7777</p>', '<p>Patient SSN 999-88-7777</p>',
       'jane.phi@hospital.example');

    INSERT INTO mail_mail (subject, body_html, email_to, email_from) VALUES
      ('Invoice PHI', '<p>SSN enclosed</p>', 'jane.phi@hospital.example', 'billing@hospital.example');

    INSERT INTO ir_mail_server (name, smtp_host, smtp_port, smtp_encryption, smtp_user, smtp_pass, active)
    VALUES ('Prod SMTP', 'smtp.hospital.example', 587, 'starttls', 'mailer', 'secret', TRUE);

    INSERT INTO fetchmail_server (name, active) VALUES ('Prod IMAP', TRUE);

    INSERT INTO ir_cron (name, active) VALUES
      ('Mail: Fetchmail', TRUE),
      ('Base: Auto-vacuum', TRUE);

    INSERT INTO ir_config_parameter (key, value) VALUES
      ('web.base.url', 'https://erp.hospital.example'),
      ('database.secret', 'super-secret'),
      ('stripe.secret_key', 'sk_live_phi');

    INSERT INTO auth_oauth_provider (name, client_id, client_secret, active)
    VALUES ('Google', 'cid', 'csecret', TRUE);

    INSERT INTO payment_provider (name, stripe_secret_key, stripe_publishable_key, active)
    VALUES ('Stripe', 'sk_live_xxx', 'pk_live_xxx', TRUE);

    INSERT INTO iap_account (name, account_token, active)
    VALUES ('IAP', 'iap-token', TRUE);

    INSERT INTO patient_patient (name, ssn, phone)
    VALUES ('Home Care Patient', '123-45-6789', '+15553330000');
    """

    with psycopg.connect(database_url) as conn:
        conn.execute(ddl)
        conn.commit()

    return database_url
