# SPDX-License-Identifier: Apache-2.0
"""Filestore scrubbing tests with temp dirs and optional Postgres metadata sync."""

from __future__ import annotations

from pathlib import Path

import pytest

from neutralize.filestore import scrub_filestore

pytestmark = pytest.mark.integration


def test_filestore_apply_with_attachment_metadata_sync(
    staging_schema: str, tmp_path: Path
):
    import psycopg

    root = tmp_path / "filestore" / "erp"
    phi_path = root / "ab" / "phiattachment"
    asset_path = root / "web" / "assets.js"
    orphan_path = root / "zz" / "orphan-phi"
    phi_path.parent.mkdir(parents=True)
    asset_path.parent.mkdir(parents=True)
    orphan_path.parent.mkdir(parents=True)
    phi_bytes = b"%PDF-1.4 REAL PATIENT SCAN PHI"
    asset_bytes = b"/* theme bundle */"
    orphan_bytes = b"ORPHAN-PHI-IMAGE"
    phi_path.write_bytes(phi_bytes)
    asset_path.write_bytes(asset_bytes)
    orphan_path.write_bytes(orphan_bytes)

    with psycopg.connect(staging_schema) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ir_attachment
                  (name, res_model, res_id, store_fname, checksum, file_size, mimetype)
                VALUES
                  ('scan.pdf', 'res.partner', 2, %s, 'oldphi', %s, 'application/pdf'),
                  ('assets.js', 'ir.ui.view', 1, %s, 'asset', %s, 'application/javascript')
                RETURNING id
                """,
                (
                    "ab/phiattachment",
                    len(phi_bytes),
                    "web/assets.js",
                    len(asset_bytes),
                ),
            )
        conn.commit()

    result = scrub_filestore(
        root,
        dry_run=False,
        database_url=staging_schema,
        run_salt="filestore-int-salt",
    )
    assert result.files_scrubbed >= 1
    assert result.files_preserved >= 1
    assert b"REAL PATIENT" not in phi_path.read_bytes()
    assert b"OPTIVANTAGE-STAGING-PLACEHOLDER" in phi_path.read_bytes()
    assert asset_path.read_bytes() == asset_bytes
    assert b"ORPHAN-PHI" not in orphan_path.read_bytes()

    with psycopg.connect(staging_schema) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT checksum, file_size FROM ir_attachment WHERE store_fname = %s",
                ("ab/phiattachment",),
            )
            checksum, file_size = cur.fetchone()
            assert checksum != "oldphi"
            assert file_size == len(phi_path.read_bytes())
            cur.execute(
                "SELECT checksum FROM ir_attachment WHERE store_fname = %s",
                ("web/assets.js",),
            )
            assert cur.fetchone()[0] == "asset"
