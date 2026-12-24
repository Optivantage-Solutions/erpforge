# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

from erpforge.cli import main
from erpforge.commands.init_cmd import init_project


def test_init_scaffolds_files(tmp_path: Path) -> None:
    result = init_project(
        tmp_path,
        name="demo-clinic",
        domain="erp.demo.example.com",
        profile="hipaa",
        github_repo="acme/demo-erp",
    )
    assert result["ok"]
    assert (tmp_path / "tenant.yaml").is_file()
    assert (tmp_path / ".github/workflows/prod.yml").is_file()
    assert (tmp_path / ".github/workflows/staging.yml").is_file()
    assert (tmp_path / ".cursor/rules/erpforge-safe-ops.mdc").is_file()
    assert (tmp_path / ".cursor/mcp.json.example").is_file()
    text = (tmp_path / "tenant.yaml").read_text(encoding="utf-8")
    assert "allow_prod_write: false" in text
    assert "allow_prod_phi_read: false" in text
    assert "mail_capture: mailpit" in text
    # Trademark-safe rule filename
    assert "odoo" not in (tmp_path / ".cursor/rules/erpforge-safe-ops.mdc").name.lower()


def test_cli_init(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "init",
            "--dest",
            str(tmp_path / "client"),
            "--name",
            "acme",
            "--domain",
            "erp.acme.example.com",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "written" in out
    assert (tmp_path / "client/tenant.yaml").is_file()


def test_init_shared_host_standard(tmp_path: Path) -> None:
    result = init_project(
        tmp_path / "shared",
        name="demo-alpha",
        domain="alpha.shared.example.com",
        profile="standard",
        mode="shared-host",
    )
    assert result["ok"]
    text = (tmp_path / "shared/tenant.yaml").read_text(encoding="utf-8")
    assert "mode: shared-host" in text
    assert "profile: standard" in text
    assert "shared_host:" in text
    assert "instance_type: t4g.large" in text


def test_init_rejects_shared_host_hipaa(tmp_path: Path) -> None:
    try:
        init_project(
            tmp_path / "bad",
            name="phi-tenant",
            domain="phi.example.com",
            profile="hipaa",
            mode="shared-host",
        )
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "shared-host" in str(exc).lower()
        assert "hipaa" in str(exc).lower()
