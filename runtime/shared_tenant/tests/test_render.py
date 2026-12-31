# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import configparser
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


def _shared_root(tmp_path: Path) -> Path:
    root = tmp_path / "host"
    (root / "templates").mkdir(parents=True)
    for name in ("tenant.compose.yml", "caddy.snippet.caddy", "init-tenant.sql"):
        (root / "templates" / name).write_text(
            (TEMPLATES / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    return root


def _cli(root: Path, manifest: Path, command: str, dry_run: bool) -> int:
    from shared_tenant.cli import main

    args = ["--root", str(root), "--manifest", str(manifest)]
    if dry_run:
        args.append("--dry-run")
    args.append(command)
    if command == "add" or command == "remove":
        args.extend(["--tenant", "demo-beta"])
    return main(args)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    }


def _legacy_tenant(root: Path, conf: str | None, command: list[str] | None) -> None:
    directory = root / "tenants" / "demo-alpha"
    directory.mkdir(parents=True)
    service: dict = {"image": "example.com/erp:test"}
    if command is not None:
        service["command"] = command
    (directory / "docker-compose.yml").write_text(
        yaml.safe_dump({"services": {"erp-demo-alpha": service}}), encoding="utf-8"
    )
    if conf is not None:
        (directory / "odoo.conf").write_text("[options]\n" + conf, encoding="utf-8")


def _two_tenant_manifest(tmp_path: Path, settings: dict) -> Path:
    return _write_manifest(
        tmp_path,
        [
            {"name": "demo-alpha", "domain": "alpha.example.com", **settings},
            {"name": "demo-beta", "domain": "beta.example.com"},
        ],
    )


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("command", ["render", "add", "remove"])
@pytest.mark.parametrize(
    "conf, existing_command",
    [
        ("workers = 2\n", ["odoo", "--workers=2"]),
        ("workers = 2\n", None),
        (None, ["odoo", "--workers", "2"]),
    ],
)
def test_cli_preserves_existing_workers(
    tmp_path, monkeypatch, capsys, command, dry_run, conf, existing_command
):

    from shared_tenant import cli

    root = _shared_root(tmp_path)
    _legacy_tenant(root, conf, existing_command)
    manifest = _two_tenant_manifest(tmp_path, {})
    loaded = load_host_manifest(manifest)
    assert loaded.tenants[0].workers is None

    captured = []
    original = cli.render_tenant_files

    def capture(*args, **kwargs):
        plan = original(*args, **kwargs)
        captured.append(plan)
        return plan

    monkeypatch.setattr(cli, "render_tenant_files", capture)
    removed_plans = []
    original_remove = cli.remove_tenant

    def capture_remove(*args, **kwargs):
        plan = original_remove(*args, **kwargs)
        removed_plans.append(plan)
        return plan

    monkeypatch.setattr(cli, "remove_tenant", capture_remove)
    before = _snapshot(root)
    assert _cli(root, manifest, command, dry_run) == 0
    plan = (captured or removed_plans)[0]
    compose = yaml.safe_load(plan.files["tenants/demo-alpha/docker-compose.yml"])
    assert compose["services"]["erp-demo-alpha"]["command"] == ["odoo", "--workers=2"]
    assert plan.files["Caddyfile.d/demo-alpha.caddy"].count("erp-demo-alpha:8072") == 2
    if dry_run:
        assert _snapshot(root) == before
    else:
        assert (root / "tenants/demo-alpha/docker-compose.yml").read_text() == plan.files[
            "tenants/demo-alpha/docker-compose.yml"
        ]
    if command != "remove":
        beta = yaml.safe_load(plan.files["tenants/demo-beta/docker-compose.yml"])
        assert beta["services"]["erp-demo-beta"]["command"] == ["odoo", "--workers=0"]


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("command", ["render", "add", "remove"])
@pytest.mark.parametrize(
    "conf, existing_command",
    [
        (None, None),
        ("workers = invalid\n", None),
        ("workers = 2\n", ["odoo", "--workers=0"]),
    ],
)
def test_cli_fails_before_writing_when_existing_workers_unknown(
    tmp_path, capsys, command, dry_run, conf, existing_command
):
    root = _shared_root(tmp_path)
    _legacy_tenant(root, conf, existing_command)
    manifest = _two_tenant_manifest(tmp_path, {})
    before = _snapshot(root)
    assert _cli(root, manifest, command, dry_run) == 1
    error = capsys.readouterr().err
    assert "demo-alpha" in error
    assert "set an explicit workers value" in error
    assert _snapshot(root) == before


@pytest.mark.parametrize("command", ["render", "add", "remove"])
def test_cli_honors_explicit_zero(tmp_path, command):
    root = _shared_root(tmp_path)
    _legacy_tenant(root, "workers = 2\n", ["odoo", "--workers=2"])
    manifest = _two_tenant_manifest(tmp_path, {"workers": 0})
    assert _cli(root, manifest, command, False) == 0
    compose = yaml.safe_load((root / "tenants/demo-alpha/docker-compose.yml").read_text())
    assert compose["services"]["erp-demo-alpha"]["command"] == ["odoo", "--workers=0"]
    assert "erp-demo-alpha:8072" not in (root / "Caddyfile.d/demo-alpha.caddy").read_text()


def test_preserves_workers_from_mounted_configuration(tmp_path):
    root = _shared_root(tmp_path)
    _legacy_tenant(root, None, None)
    directory = root / "tenants/demo-alpha"
    (directory / "custom.conf").write_text("[options]\nworkers = 3\n", encoding="utf-8")
    compose = yaml.safe_load((directory / "docker-compose.yml").read_text())
    compose["services"]["erp-demo-alpha"]["volumes"] = [
        "./custom.conf:/etc/erp/odoo.conf:ro"
    ]
    (directory / "docker-compose.yml").write_text(yaml.safe_dump(compose))
    manifest = _write_manifest(tmp_path, [{"name": "demo-alpha", "domain": "alpha.example.com"}])
    plan = render_tenant_files(load_host_manifest(manifest), templates_dir=root / "templates", root=root)
    assert "workers=3" in plan.files["tenants/demo-alpha/docker-compose.yml"]


def test_rerender_preserves_previously_rendered_workers(tmp_path):
    root = _shared_root(tmp_path)
    first = _write_manifest(
        tmp_path, [{"name": "demo-alpha", "domain": "alpha.example.com", "workers": 2}]
    )
    assert _cli(root, first, "render", False) == 0
    second = _write_manifest(tmp_path, [{"name": "demo-alpha", "domain": "alpha.example.com"}])
    assert _cli(root, second, "render", False) == 0
    assert "--workers=2" in (root / "tenants/demo-alpha/docker-compose.yml").read_text()


@pytest.mark.parametrize(
    "original, expected",
    [
        pytest.param(
            "[options]\ndb_name = demo\nworkers = 2\nproxy_mode = True\n",
            "[options]\ndb_name = demo\nworkers = 2\nproxy_mode = True\n",
            id="existing-workers",
        ),
        pytest.param(
            "[options]\ndb_name = demo\nworkers : 2",
            "[options]\ndb_name = demo\nworkers = 2",
            id="existing-workers-no-final-newline",
        ),
        pytest.param(
            "[options]\ndb_name = demo\nproxy_mode = True\n",
            "[options]\nworkers = 2\ndb_name = demo\nproxy_mode = True\n",
            id="missing-workers",
        ),
        pytest.param(
            "[options]",
            "[options]\nworkers = 2\n",
            id="only-options-header",
        ),
        pytest.param(
            "; comment\n# workers = 9\n\n[other]\nworkers = 7\n\n[options]\ndb_name = demo\n",
            "; comment\n# workers = 9\n\n[other]\nworkers = 7\n\n[options]\nworkers = 2\ndb_name = demo\n",
            id="comments-and-section-before-options",
        ),
        pytest.param(
            "# comment\n[other]\nworkers = 7\n[options]\ndb_name = demo\nworkers = 2\n[after]\nworkers = 8\n",
            "# comment\n[other]\nworkers = 7\n[options]\ndb_name = demo\nworkers = 2\n[after]\nworkers = 8\n",
            id="existing-workers-between-other-sections",
        ),
        pytest.param(
            "",
            "[options]\nworkers = 2\n",
            id="empty-file",
        ),
        pytest.param(
            "# comment\n[other]\nworkers = 7",
            "# comment\n[other]\nworkers = 7\n[options]\nworkers = 2\n",
            id="missing-options-section",
        ),
        pytest.param(
            "workers = 2\n; comment\n[options]\ndb_name = demo\n",
            "; comment\n[options]\nworkers = 2\ndb_name = demo\n",
            id="repair-workers-before-section",
        ),
        pytest.param(
            "workers = 2\n[options]\ndb_name = demo\nworkers = 2\n",
            "[options]\ndb_name = demo\nworkers = 2\n",
            id="repair-duplicate-workers-before-section",
        ),
        pytest.param(
            "workers = 2\n[other]\nvalue = kept\n",
            "[other]\nvalue = kept\n[options]\nworkers = 2\n",
            id="repair-workers-without-options-section",
        ),
        pytest.param(
            "; comment\r\n[options]\r\ndb_name = demo\r\n",
            "; comment\r\n[options]\r\nworkers = 2\r\ndb_name = demo\r\n",
            id="crlf",
        ),
    ],
)
def test_repeated_renders_keep_workers_inside_options(tmp_path, original, expected):
    from shared_tenant.render import _config_with_workers

    content = original
    for index in range(3):
        value = 2 if index < 2 else 0
        content = _config_with_workers(content, value)
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(content)
        assert parser["options"]["workers"] == str(value)
        wanted = expected
        if value == 0:
            before, after = expected.split("[options]", 1)
            wanted = before + "[options]" + after.replace("workers = 2", "workers = 0", 1)
        assert content == wanted


@pytest.mark.parametrize(
    "original",
    [
        "[options]\ndb_name = demo\nworkers = 2\n",
        "[options]\ndb_name = demo\n",
        "# comment\n[other]\nworkers = 7\n[options]\ndb_name = demo\n",
        "[other]\nworkers = 7\n",
        "workers = 2\n[options]\ndb_name = demo\n",
    ],
)
def test_cli_repeated_renders_persist_parseable_config(tmp_path, original):
    root = _shared_root(tmp_path)
    _legacy_tenant(root, None, ["odoo", "--workers=2"])
    conf = root / "tenants/demo-alpha/odoo.conf"
    conf.write_text(original, encoding="utf-8")
    manifest = _write_manifest(
        tmp_path, [{"name": "demo-alpha", "domain": "alpha.example.com"}]
    )
    previous = None
    for _ in range(3):
        assert _cli(root, manifest, "render", False) == 0
        rendered = conf.read_text(encoding="utf-8")
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(rendered)
        assert parser.getint("options", "workers") == 2
        if parser.has_section("other"):
            assert parser.getint("other", "workers") == 7
        if previous is not None:
            assert rendered == previous
        previous = rendered

    zero = _write_manifest(
        tmp_path, [{"name": "demo-alpha", "domain": "alpha.example.com", "workers": 0}]
    )
    for _ in range(2):
        assert _cli(root, zero, "render", False) == 0
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(conf.read_text(encoding="utf-8"))
        assert parser.getint("options", "workers") == 0
