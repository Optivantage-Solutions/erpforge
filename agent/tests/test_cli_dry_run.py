# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

from erpforge.cli import main


def test_staging_refresh_dry_run_json(hipaa_tenant_yaml: Path, capsys) -> None:
    code = main(
        [
            "--json",
            "staging-refresh",
            "--tenant-yaml",
            str(hipaa_tenant_yaml),
            "--dry-run",
        ]
    )
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["dry_run"] is True


def test_deploy_dry_run_json(hipaa_tenant_yaml: Path, capsys) -> None:
    code = main(
        [
            "--json",
            "deploy",
            "--tenant-yaml",
            str(hipaa_tenant_yaml),
            "--image-uri",
            "example.com/erp:ci",
            "--dry-run",
        ]
    )
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["path"] == "workflow_dispatch"


def test_direct_deploy_refused(hipaa_tenant_yaml: Path, capsys) -> None:
    code = main(
        [
            "--json",
            "deploy",
            "--tenant-yaml",
            str(hipaa_tenant_yaml),
            "--direct",
            "--dry-run",
        ]
    )
    assert code == 2
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False
    assert "allow_prod_write" in data["error"]


def test_shell_prod_cli_refused(hipaa_tenant_yaml: Path, capsys) -> None:
    code = main(
        [
            "--json",
            "shell",
            "--tenant-yaml",
            str(hipaa_tenant_yaml),
            "--environment",
            "production",
            "--code",
            "print(1)",
        ]
    )
    assert code == 2
    data = json.loads(capsys.readouterr().out)
    assert data["type"] == "GuardrailViolation"


def test_test_command_json(hipaa_tenant_yaml: Path, capsys) -> None:
    code = main(
        [
            "--json",
            "test",
            "--tenant-yaml",
            str(hipaa_tenant_yaml),
            "--module",
            "base",
            "--dry-run",
        ]
    )
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["passed"] >= 1
