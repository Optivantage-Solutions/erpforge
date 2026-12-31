# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from shared_tenant.render import (
    SharedTenantError,
    apply_plan,
    load_host_manifest,
    remove_tenant,
    render_tenant_files,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SHARED_HOST = REPO_ROOT / "runtime" / "docker" / "shared-host"
TEMPLATES = SHARED_HOST / "templates"
EXAMPLE = REPO_ROOT / "examples" / "shared-host.yaml"


def _write_manifest(tmp_path: Path, tenants: list[dict], mode: str = "local") -> Path:
    data = {
        "apiVersion": "optivantage.erp/v1alpha1",
        "kind": "SharedHost",
        "metadata": {"name": "test-shared"},
        "spec": {
            "database_mode": mode,
            "tenants": tenants,
        },
    }
    path = tmp_path / "host.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_load_and_render_local(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [
            {"name": "demo-alpha", "domain": "alpha.example.com", "odoo_version": "18.0"},
            {"name": "demo-beta", "domain": "beta.example.com"},
        ],
        mode="local",
    )
    host = load_host_manifest(manifest)
    plan = render_tenant_files(host, templates_dir=TEMPLATES)
    assert "tenants/demo-alpha/docker-compose.yml" in plan.files
    assert "tenants/demo-beta/docker-compose.yml" in plan.files
    assert "Caddyfile.d/demo-alpha.caddy" in plan.files
    assert "caddy-networks.override.yml" in plan.files
    alpha = plan.files["tenants/demo-alpha/docker-compose.yml"]
    assert "optivantage_tenant_demo-alpha" in alpha
    assert "internal: true" in alpha
    assert "erp-demo-alpha" in alpha
    assert "filestore_demo-alpha" in alpha
    caddy = plan.files["Caddyfile.d/demo-alpha.caddy"]
    assert "alpha.example.com" in caddy
    assert "erp-demo-alpha:8069" in caddy
    # Tenants must not share a backend network name
    beta = plan.files["tenants/demo-beta/docker-compose.yml"]
    assert "optivantage_tenant_demo-beta" in beta
    assert "optivantage_tenant_demo-alpha" not in beta


def test_render_rds_mode_not_internal(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"name": "demo-alpha", "domain": "alpha.example.com"}],
        mode="rds",
    )
    host = load_host_manifest(manifest)
    host.rds_host = "shared.rds.internal"
    plan = render_tenant_files(host, templates_dir=TEMPLATES)
    compose = plan.files["tenants/demo-alpha/docker-compose.yml"]
    assert "internal: false" in compose
    assert "HOST: shared.rds.internal" in compose or "shared.rds.internal" in compose


def test_dry_run_does_not_write(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"name": "demo-alpha", "domain": "alpha.example.com"}],
    )
    host = load_host_manifest(manifest)
    plan = render_tenant_files(host, templates_dir=TEMPLATES)
    root = tmp_path / "out"
    root.mkdir()
    # Copy templates expectation: apply uses root as shared-host root
    apply_plan(plan, root=root, dry_run=True)
    assert not (root / "tenants").exists()
    apply_plan(plan, root=root, dry_run=False)
    assert (root / "tenants/demo-alpha/docker-compose.yml").is_file()
    assert (root / "Caddyfile.d/demo-alpha.caddy").is_file()


def test_remove_tenant(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [
            {"name": "demo-alpha", "domain": "alpha.example.com"},
            {"name": "demo-beta", "domain": "beta.example.com"},
        ],
    )
    host = load_host_manifest(manifest)
    root = tmp_path / "shared-host"
    # Minimal tree
    (root / "templates").mkdir(parents=True)
    for name in ("tenant.compose.yml", "caddy.snippet.caddy", "init-tenant.sql"):
        (root / "templates" / name).write_text(
            (TEMPLATES / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    plan = render_tenant_files(host, templates_dir=root / "templates")
    apply_plan(plan, root=root, dry_run=False)
    assert (root / "tenants/demo-beta/docker-compose.yml").is_file()

    host2 = load_host_manifest(manifest)
    removed = remove_tenant(host2, tenant_name="demo-beta", root=root, dry_run=False)
    assert "tenants/demo-beta/docker-compose.yml" in removed.removed
    assert not (root / "tenants/demo-beta/docker-compose.yml").exists()
    assert (root / "tenants/demo-alpha/docker-compose.yml").is_file()


def test_rejects_bad_tenant_name(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"name": "Bad_Name", "domain": "x.example.com"}],
    )
    try:
        load_host_manifest(manifest)
        raise AssertionError("expected SharedTenantError")
    except SharedTenantError as exc:
        assert "tenant name" in str(exc)


def test_rejects_more_than_eight(tmp_path: Path) -> None:
    tenants = [
        {"name": f"tenant-{i:02d}", "domain": f"t{i}.example.com"} for i in range(1, 10)
    ]
    # Fix names to match regex (tenant-01 ok)
    tenants = [
        {"name": f"ten-{i:02d}", "domain": f"t{i}.example.com"} for i in range(1, 10)
    ]
    manifest = _write_manifest(tmp_path, tenants)
    try:
        load_host_manifest(manifest)
        raise AssertionError("expected SharedTenantError")
    except SharedTenantError as exc:
        assert "at most 8" in str(exc)


def test_example_shared_host_manifest_loads() -> None:
    assert EXAMPLE.is_file(), "examples/shared-host.yaml missing"
    host = load_host_manifest(EXAMPLE)
    assert host.database_mode in {"local", "rds"}
    assert 1 <= len(host.tenants) <= 8
    plan = render_tenant_files(host, templates_dir=TEMPLATES)
    assert plan.files


@pytest.mark.parametrize(
    "settings, workers, port",
    [
        ({}, 0, "8069"),
        ({"workers": None}, 0, "8069"),
        ({"workers": 0}, 0, "8069"),
        ({"workers": 1}, 1, "8072"),
        ({"workers": 3}, 3, "8072"),
    ],
)
def test_websocket_routing_follows_workers(
    tmp_path: Path, settings: dict, workers: int, port: str
) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"name": "demo-alpha", "domain": "alpha.example.com", **settings}],
    )
    plan = render_tenant_files(load_host_manifest(manifest), templates_dir=TEMPLATES)
    caddy = plan.files["Caddyfile.d/demo-alpha.caddy"]
    for path in ("/websocket*", "/longpolling*"):
        assert f"handle {path} {{\n\t\treverse_proxy erp-demo-alpha:{port}\n\t}}" in caddy
    assert "handle {\n\t\treverse_proxy erp-demo-alpha:8069\n\t}" in caddy
    compose = yaml.safe_load(plan.files["tenants/demo-alpha/docker-compose.yml"])
    assert compose["services"]["erp-demo-alpha"]["command"] == ["odoo", f"--workers={workers}"]
    assert f"WORKERS={workers}\n" in plan.files["tenants/demo-alpha/tenant.env"]


def test_mixed_worker_counts_are_routed_per_tenant(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [
            {"name": "demo-alpha", "domain": "alpha.example.com", "workers": 0},
            {"name": "demo-beta", "domain": "beta.example.com", "workers": 2},
        ],
    )
    plan = render_tenant_files(load_host_manifest(manifest), templates_dir=TEMPLATES)
    assert "erp-demo-alpha:8072" not in plan.files["Caddyfile.d/demo-alpha.caddy"]
    assert plan.files["Caddyfile.d/demo-beta.caddy"].count("erp-demo-beta:8072") == 2


@pytest.mark.parametrize("workers", [-1, True, "2", 1.5])
def test_rejects_invalid_workers(tmp_path: Path, workers: object) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"name": "demo-alpha", "domain": "alpha.example.com", "workers": workers}],
    )
    with pytest.raises(SharedTenantError, match="workers"):
        load_host_manifest(manifest)
