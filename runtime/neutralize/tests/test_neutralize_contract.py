# SPDX-License-Identifier: Apache-2.0
"""Phase 2 contract tests for PHI neutralization (unit + offline)."""

from __future__ import annotations

import json
from pathlib import Path

from neutralize import neutralize_sql, scrub_filestore
from neutralize.cli import main
from neutralize.hashing import hash_email, tokenize
from neutralize.rules import load_extra_rules_from_mapping, merge_targets
from neutralize.sql import plan_sql_statements


def test_sql_dry_run_offline_redacts_url_and_plans():
    result = neutralize_sql(
        "postgresql://alice:s3cret@db.internal:5432/erp",
        dry_run=True,
        connect=False,
    )
    assert result.dry_run is True
    assert result.applied_updates == 0
    assert result.planned_updates > 0
    assert "s3cret" not in result.database_url_redacted
    assert "alice" not in result.database_url_redacted
    assert "db.internal" in result.database_url_redacted
    assert result.run_salt_fingerprint
    assert result.to_dict()["mode"] == "sql"


def test_sql_plan_includes_mailpit_and_cron_actions():
    plans = plan_sql_statements()
    assert any("res_partner.name" in p for p in plans)
    assert "disable_ir_mail_server" in plans
    assert "disable_nonessential_crons" in plans
    assert "set_staging_markers" in plans


def test_deterministic_hashing_stable_within_salt():
    salt = "fixed-salt-for-tests"
    assert tokenize("Jane", salt) == tokenize("Jane", salt)
    assert hash_email("a@b.com", salt) == hash_email("A@B.com", salt)
    assert tokenize("Jane", salt) != tokenize("Jane", "other-salt")


def test_extra_rules_merge_and_tenant_yaml_loader(tmp_path: Path):
    rules = merge_targets(
        [{"table": "patient_patient", "column": "ssn", "strategy": "null"}]
    )
    assert any(r["table"] == "patient_patient" for r in rules)

    manifest = tmp_path / "tenant.yaml"
    manifest.write_text(
        """
apiVersion: optivantage.erp/v1alpha1
kind: Tenant
metadata:
  name: acme
spec:
  staging:
    neutralize:
      extra_rules:
        - table: caregiver_caregiver
          column: phone
          strategy: hash_phone
""",
        encoding="utf-8",
    )
    import yaml

    mapping = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    extra = load_extra_rules_from_mapping(mapping)
    assert extra[0]["table"] == "caregiver_caregiver"


def test_filestore_dry_run_inventories_without_deleting(tmp_path: Path):
    root = tmp_path / "filestore" / "erp"
    attachment = root / "ab" / "abcdef123"
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(b"fake-phi-pdf-bytes")

    result = scrub_filestore(root, dry_run=True)
    assert result.dry_run is True
    assert result.files_scanned == 1
    assert result.files_would_scrub == 1
    assert result.files_scrubbed == 0
    assert attachment.exists(), "dry-run must not delete filestore binaries"
    assert any("abcdef123" in p for p in result.sample_paths)


def test_filestore_apply_replaces_phi_preserves_assets(tmp_path: Path):
    root = tmp_path / "filestore" / "erp"
    phi = root / "cd" / "phi-doc"
    asset = root / "aa" / "asset.js"
    phi.parent.mkdir(parents=True)
    asset.parent.mkdir(parents=True)
    phi.write_bytes(b"REAL-PHI-PDF-CONTENT-SHOULD-NOT-SURVIVE")
    asset.write_bytes(b"console.log('theme');")

    attachments = [
        {
            "id": 1,
            "name": "scan.pdf",
            "res_model": "res.partner",
            "res_id": 2,
            "store_fname": "cd/phi-doc",
            "mimetype": "application/pdf",
            "checksum": "old",
            "file_size": 100,
        },
        {
            "id": 2,
            "name": "web.assets.js",
            "res_model": "ir.ui.view",
            "res_id": 1,
            "store_fname": "aa/asset.js",
            "mimetype": "application/javascript",
            "checksum": "asset",
            "file_size": 20,
        },
    ]

    result = scrub_filestore(
        root,
        dry_run=False,
        attachments=attachments,
        run_salt="unit-test-salt",
    )
    assert result.files_scrubbed >= 1
    assert result.files_preserved >= 1
    assert b"REAL-PHI" not in phi.read_bytes()
    assert b"OPTIVANTAGE-STAGING-PLACEHOLDER" in phi.read_bytes()
    assert asset.read_bytes() == b"console.log('theme');"


def test_filestore_apply_overwrites_readonly_0444_blobs(tmp_path: Path):
    """Community filestore blobs are mode 0444; scrub must not raise PermissionError."""
    import os
    import stat

    root = tmp_path / "filestore" / "erp"
    blob = root / "ab" / "readonly-phi"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"REAL-PHI-READONLY-0444")
    os.chmod(blob, 0o444)
    assert stat.S_IMODE(blob.stat().st_mode) == 0o444

    result = scrub_filestore(
        root,
        dry_run=False,
        attachments=[
            {
                "id": 9,
                "name": "scan.pdf",
                "res_model": "res.partner",
                "res_id": 3,
                "store_fname": "ab/readonly-phi",
                "mimetype": "application/pdf",
                "checksum": "old",
                "file_size": 22,
            }
        ],
        run_salt="readonly-0444-salt",
    )
    assert result.files_scrubbed == 1
    data = blob.read_bytes()
    assert b"REAL-PHI" not in data
    assert b"OPTIVANTAGE-STAGING-PLACEHOLDER" in data
    # Replacement should be owner-writable for subsequent scrub/ops.
    assert stat.S_IMODE(blob.stat().st_mode) & stat.S_IWUSR


def test_cli_filestore_dry_run_json(tmp_path: Path, capsys):
    root = tmp_path / "fs"
    root.mkdir()
    (root / "blob").write_text("x", encoding="utf-8")

    rc = main(["filestore", "--filestore-root", str(root), "--dry-run"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["files_scanned"] == 1
    assert out["files_scrubbed"] == 0


def test_cli_sql_offline_plan(capsys):
    rc = main(
        [
            "sql",
            "--database-url",
            "postgresql://localhost/erp",
            "--dry-run",
            "--no-connect",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["planned_updates"] > 0
    assert out["applied_updates"] == 0
