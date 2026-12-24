-- SPDX-License-Identifier: Apache-2.0
-- Create isolated database + role for shared-host tenant {{TENANT}}.
-- Placeholders: {{DB_NAME}}, {{DB_USER}}, {{DB_PASSWORD}}
-- Safe for docker-entrypoint-initdb.d (idempotent CREATE ROLE via DO block).

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{{DB_USER}}') THEN
    CREATE ROLE {{DB_USER}} LOGIN PASSWORD '{{DB_PASSWORD}}';
  END IF;
END
$$;

-- CREATE DATABASE cannot run inside a DO block; use a simple create when missing.
-- Operators re-running should ignore "already exists" errors.
CREATE DATABASE {{DB_NAME}} OWNER {{DB_USER}};
