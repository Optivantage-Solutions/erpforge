# SPDX-License-Identifier: Apache-2.0
"""Render shared-host tenant compose, Caddy snippets, and DB init SQL."""

from __future__ import annotations

import re
import secrets
import shlex
import string
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

TENANT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$")
SAFE_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class SharedTenantError(ValueError):
    """Invalid shared-host tenant manifest or render input."""


@dataclass
class TenantSpec:
    name: str
    domain: str
    odoo_version: str = "18.0"
    db_name: str | None = None
    db_user: str | None = None
    db_password: str | None = None
    workers: int | None = None

    def resolved(self) -> TenantSpec:
        db_name = self.db_name or f"erp_{_ident(self.name)}"
        db_user = self.db_user or f"erp_{_ident(self.name)}"
        db_password = self.db_password or _gen_password()
        if not SAFE_IDENT_RE.match(db_name):
            raise SharedTenantError(f"unsafe db_name for tenant {self.name}: {db_name}")
        if not SAFE_IDENT_RE.match(db_user):
            raise SharedTenantError(f"unsafe db_user for tenant {self.name}: {db_user}")
        return TenantSpec(
            name=self.name,
            domain=self.domain,
            odoo_version=self.odoo_version,
            db_name=db_name,
            db_user=db_user,
            db_password=db_password,
            workers=self.workers,
        )


@dataclass
class HostManifest:
    name: str
    database_mode: str = "local"
    tenants: list[TenantSpec] = field(default_factory=list)
    erp_image_prefix: str = "optivantage-erp-community"
    rds_host: str = "shared-db"
    rds_port: int = 5432
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


def _check_workers(name: str, workers: Any) -> None:
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 0:
        raise SharedTenantError(f"tenant {name} workers must be a non-negative integer")


def _ident(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:48]


def _gen_password(length: int = 24) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _substitute(template: str, mapping: dict[str, str]) -> str:
    out = template
    for key, value in mapping.items():
        out = out.replace(f"{{{{{key}}}}}", value)
    leftover = re.findall(r"\{\{[A-Z0-9_]+\}\}", out)
    if leftover:
        raise SharedTenantError(f"unresolved template placeholders: {leftover}")
    return out


def load_host_manifest(path: Path) -> HostManifest:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SharedTenantError(f"manifest must be a mapping: {path}")
    meta = data.get("metadata") or {}
    spec = data.get("spec") or {}
    if not isinstance(spec, dict):
        raise SharedTenantError("spec must be a mapping")
    mode = str(spec.get("database_mode") or "local")
    if mode not in {"local", "rds"}:
        raise SharedTenantError(f"database_mode must be local or rds (got {mode!r})")
    raw_tenants = spec.get("tenants") or []
    if not isinstance(raw_tenants, list) or not raw_tenants:
        raise SharedTenantError("spec.tenants must be a non-empty list")
    tenants: list[TenantSpec] = []
    for item in raw_tenants:
        if not isinstance(item, dict):
            raise SharedTenantError("each tenant must be a mapping")
        name = str(item.get("name") or "").strip()
        domain = str(item.get("domain") or "").strip()
        if not TENANT_KEY_RE.match(name):
            raise SharedTenantError(
                f"tenant name must be 3-32 lowercase alnum/hyphen (got {name!r})"
            )
        if not domain:
            raise SharedTenantError(f"tenant {name} requires domain")
        workers = item.get("workers")
        if workers is not None:
            _check_workers(name, workers)
        tenants.append(
            TenantSpec(
                name=name,
                domain=domain,
                odoo_version=str(item.get("odoo_version") or "18.0"),
                db_name=item.get("db_name"),
                db_user=item.get("db_user"),
                db_password=item.get("db_password"),
                workers=workers,
            )
        )
    names = [t.name for t in tenants]
    if len(names) != len(set(names)):
        raise SharedTenantError("duplicate tenant names in manifest")
    if len(tenants) > 8:
        raise SharedTenantError("shared-host supports at most 8 tenants")
    return HostManifest(
        name=str(meta.get("name") or path.stem),
        database_mode=mode,
        tenants=tenants,
        erp_image_prefix=str(spec.get("erp_image_prefix") or "optivantage-erp-community"),
        rds_host=str(spec.get("rds_host") or "shared-db"),
        rds_port=int(spec.get("rds_port") or 5432),
        raw=data,
    )


@dataclass
class RenderPlan:
    """Files that would be written (or were written)."""

    files: dict[str, str] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files": sorted(self.files.keys()),
            "removed": list(self.removed),
            "content_preview": {k: v[:120] for k, v in sorted(self.files.items())},
        }


def default_shared_host_root(start: Path | None = None) -> Path:
    here = start or Path(__file__).resolve()
    for parent in [here, *here.parents]:
        candidate = parent / "docker" / "shared-host"
        if (candidate / "docker-compose.yml").is_file():
            return candidate
        candidate = parent / "runtime" / "docker" / "shared-host"
        if (candidate / "docker-compose.yml").is_file():
            return candidate
    raise SharedTenantError("could not locate runtime/docker/shared-host")


def _worker_number(value: Any) -> int:
    if isinstance(value, bool):
        raise TypeError("invalid workers")
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError("invalid workers")
    return int(text)


def _resolve_workers(tenant: TenantSpec, root: Path) -> int:
    """Resolve workers before any files are written."""
    if tenant.workers is not None:
        _check_workers(tenant.name, tenant.workers)
        return tenant.workers

    name = tenant.name
    directory = root / "tenants" / name
    existing_paths = [
        directory,
        root / "Caddyfile.d" / f"{name}.caddy",
        root / "initdb" / f"{name}.sql",
    ]
    if not any(path.exists() or path.is_symlink() for path in existing_paths):
        return 0

    values: dict[str, int] = {}

    def fail(reason: str) -> SharedTenantError:
        return SharedTenantError(
            f"tenant {name}: cannot determine existing workers ({reason}); "
            "set an explicit workers value in the manifest"
        )

    try:
        configs: list[Path] = []
        default_conf = directory / "odoo.conf"
        if default_conf.exists() or default_conf.is_symlink():
            configs.append(default_conf)

        compose_path = directory / "docker-compose.yml"
        if compose_path.exists() or compose_path.is_symlink():
            data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
                raise fail("invalid existing docker-compose.yml")
            service = data["services"].get(f"erp-{name}")
            if not isinstance(service, dict):
                raise fail("Odoo service missing from existing docker-compose.yml")

            command_values: list[int] = []
            for field_name in ("entrypoint", "command"):
                command = service.get(field_name)
                if command is None:
                    continue
                if isinstance(command, str):
                    args = shlex.split(command)
                elif isinstance(command, list):
                    args = [str(arg) for arg in command]
                else:
                    raise fail(f"invalid {field_name}")
                for i, arg in enumerate(args):
                    if arg.startswith("--workers="):
                        command_values.append(_worker_number(arg.split("=", 1)[1]))
                    elif arg == "--workers":
                        if i + 1 >= len(args):
                            raise fail("--workers has no value")
                        command_values.append(_worker_number(args[i + 1]))
                    if arg.startswith("--config="):
                        config_name = arg.split("=", 1)[1]
                    elif arg in ("-c", "--config"):
                        if i + 1 >= len(args):
                            raise fail("configuration option has no value")
                        config_name = args[i + 1]
                    else:
                        continue
                    mounted = False
                    for volume in service.get("volumes") or []:
                        if isinstance(volume, str):
                            parts = volume.split(":")
                            target = parts[1] if len(parts) >= 2 else ""
                        elif isinstance(volume, dict):
                            target = str(volume.get("target") or "")
                        else:
                            target = ""
                        if target == config_name:
                            mounted = True
                    if not mounted:
                        raise fail("custom configuration is not mounted")

            if len(set(command_values)) > 1:
                raise fail("conflicting command-line values")
            if command_values:
                values["docker-compose.yml command"] = command_values[-1]

            env = service.get("environment") or {}
            if isinstance(env, list):
                env = dict(
                    (str(entry).split("=", 1) + [""])[:2]
                    for entry in env
                )
            if not isinstance(env, dict):
                raise fail("invalid environment")
            if env.get("ODOO_WORKERS") not in (None, ""):
                values["docker-compose.yml ODOO_WORKERS"] = _worker_number(env["ODOO_WORKERS"])

            for volume in service.get("volumes") or []:
                if isinstance(volume, str):
                    parts = volume.split(":")
                    source = parts[0]
                    target = parts[1] if len(parts) >= 2 else ""
                elif isinstance(volume, dict):
                    source = str(volume.get("source") or "")
                    target = str(volume.get("target") or "")
                else:
                    raise fail("invalid volume")
                if target.endswith("/odoo.conf") or target == "/etc/erp/odoo.conf":
                    if not source or "$" in source:
                        raise fail("mounted odoo.conf path cannot be resolved")
                    mounted_path = Path(source)
                    if not mounted_path.is_absolute():
                        if not source.startswith(("./", "../")):
                            raise fail("mounted odoo.conf is not a readable host path")
                        mounted_path = directory / mounted_path
                    if mounted_path not in configs:
                        configs.append(mounted_path)

        config_defaults = False
        for config in configs:
            found = False
            # Also read a legacy workers entry written before the first section,
            # so re-rendering can move it into [options] without losing its value.
            section = "options"
            for line in config.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("[") and stripped.endswith("]"):
                    section = stripped[1:-1].strip()
                    continue
                match = re.match(r"workers\s*[=:]\s*(.*)$", stripped)
                if section == "options" and match:
                    found = True
                    value = match.group(1).strip()
                    if value:
                        key = str(config.relative_to(root)) if config.is_relative_to(root) else str(config)
                        number = _worker_number(value)
                        if key in values and values[key] != number:
                            raise fail("conflicting workers in odoo.conf")
                        values[key] = number
            if not found:
                config_defaults = True

        env_path = directory / "tenant.env"
        if env_path.exists() or env_path.is_symlink():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("WORKERS="):
                    values["tenant.env"] = _worker_number(line.split("=", 1)[1])

        if len(set(values.values())) > 1:
            detail = ", ".join(f"{source}={value}" for source, value in values.items())
            raise fail(f"conflicting values: {detail}")
        if values:
            return next(iter(values.values()))
        if config_defaults:
            # An existing readable Odoo configuration without workers uses Odoo's default.
            return 0
        raise fail("no existing worker count recorded")
    except SharedTenantError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError, yaml.YAMLError):
        # Do not expose parser contents: configuration files can contain secrets.
        raise fail("existing tenant files are unreadable or invalid") from None



def _config_with_workers(content: str, workers: int) -> str:
    lines = content.splitlines(keepends=True)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"

    def section_name(line: str) -> str | None:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            return stripped[1:-1].strip()
        return None

    worker_re = re.compile(r"workers\s*[=:]")
    section: str | None = None
    has_workers = False
    for line in lines:
        name = section_name(line)
        if name is not None:
            section = name
        elif section == "options" and worker_re.match(line.strip()):
            has_workers = True
            break

    result: list[str] = []
    section = None
    seen_options = False
    written = False

    def append_entry(ending: str = newline) -> None:
        nonlocal written
        if result and not result[-1].endswith(("\n", "\r")):
            result[-1] += newline
        result.append(f"workers = {workers}{ending}")
        written = True

    for line in lines:
        name = section_name(line)
        if name is not None:
            section = name
            result.append(line)
            if section == "options" and not seen_options:
                seen_options = True
                if not has_workers:
                    append_entry()
            continue
        if worker_re.match(line.strip()):
            if section is None:
                # Repair files previously written with workers before any section.
                continue
            if section == "options":
                if not written:
                    ending_match = re.search(r"[\r\n]+$", line)
                    ending = ending_match.group(0) if ending_match else ""
                    indent = line[: len(line) - len(line.lstrip())]
                    result.append(f"{indent}workers = {workers}{ending}")
                    written = True
                continue
        result.append(line)

    if not seen_options:
        if result and not result[-1].endswith(("\n", "\r")):
            result[-1] += newline
        result.append(f"[options]{newline}")
        append_entry()
    return "".join(result)


def _tenant_mapping(
    tenant: TenantSpec,
    *,
    host: HostManifest,
) -> dict[str, str]:
    t = tenant.resolved()
    assert t.db_name and t.db_user and t.db_password
    if t.workers is None:
        raise SharedTenantError(
            f"tenant {t.name}: workers not resolved; set an explicit workers value or render with a host root"
        )
    _check_workers(t.name, t.workers)
    if host.database_mode == "local":
        db_host = f"db-{t.name}"
        network_internal = "true"
    else:
        db_host = host.rds_host
        network_internal = "false"
    return {
        "TENANT": t.name,
        "DOMAIN": t.domain,
        "WORKERS": str(t.workers),
        "WEBSOCKET_PORT": "8072" if t.workers > 0 else "8069",
        "ODOO_VERSION": t.odoo_version,
        "DB_NAME": t.db_name,
        "DB_USER": t.db_user,
        "DB_PASSWORD": t.db_password,
        "DB_HOST": db_host,
        "DB_PORT": str(host.rds_port),
        "ERP_IMAGE": f"{host.erp_image_prefix}:{t.odoo_version}",
        "NETWORK_INTERNAL": network_internal,
    }


def render_tenant_files(
    host: HostManifest,
    *,
    templates_dir: Path,
    tenant_filter: str | None = None,
    root: Path | None = None,
) -> RenderPlan:
    host_root = root if root is not None else templates_dir.parent
    compose_tmpl = (templates_dir / "tenant.compose.yml").read_text(encoding="utf-8")
    caddy_tmpl = (templates_dir / "caddy.snippet.caddy").read_text(encoding="utf-8")
    sql_tmpl = (templates_dir / "init-tenant.sql").read_text(encoding="utf-8")

    plan = RenderPlan()
    selected = [
        t for t in host.tenants if tenant_filter is None or t.name == tenant_filter
    ]
    if tenant_filter and not selected:
        raise SharedTenantError(f"tenant not found in manifest: {tenant_filter}")

    targets = selected if tenant_filter else host.tenants
    # Resolve every tenant in the plan before persisting anything.
    resolved_targets = [
        replace(tenant, workers=_resolve_workers(tenant, host_root)) for tenant in targets
    ]
    for tenant in resolved_targets:
        mapping = _tenant_mapping(tenant, host=host)
        name = mapping["TENANT"]
        rendered_compose = _substitute(compose_tmpl, mapping)
        # Keep an existing host-side tenant configuration consistent with the
        # resolved worker count and retain its mount.
        existing_conf = host_root / "tenants" / name / "odoo.conf"
        if existing_conf.exists():
            try:
                content = existing_conf.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                raise SharedTenantError(
                    f"tenant {name}: cannot read existing odoo.conf"
                ) from None
            assert tenant.workers is not None
            plan.files[f"tenants/{name}/odoo.conf"] = _config_with_workers(
                content, tenant.workers
            )
            existing_compose = host_root / "tenants" / name / "docker-compose.yml"
            if existing_compose.exists():
                try:
                    previous = yaml.safe_load(existing_compose.read_text(encoding="utf-8"))
                    volumes = (
                        previous.get("services", {}).get(f"erp-{name}", {}).get("volumes", [])
                        if isinstance(previous, dict) else []
                    )
                except (OSError, UnicodeError, AttributeError, yaml.YAMLError):
                    raise SharedTenantError(
                        f"tenant {name}: cannot read existing docker-compose.yml"
                    ) from None
                mounts = []
                for volume in volumes or []:
                    if isinstance(volume, str):
                        parts = volume.split(":")
                        source = parts[0]
                        target = parts[1] if len(parts) > 1 else ""
                    elif isinstance(volume, dict):
                        source = str(volume.get("source") or "")
                        target = str(volume.get("target") or "")
                    else:
                        continue
                    source_path = Path(source)
                    if not source_path.is_absolute():
                        source_path = existing_conf.parent / source_path
                    if target.endswith("/odoo.conf") and source_path.resolve() == existing_conf.resolve():
                        mounts.append(volume)
                if mounts:
                    data = yaml.safe_load(rendered_compose)
                    data["services"][f"erp-{name}"]["volumes"].extend(mounts)
                    rendered_compose = yaml.safe_dump(data, sort_keys=False)
        plan.files[f"tenants/{name}/docker-compose.yml"] = rendered_compose
        plan.files[f"Caddyfile.d/{name}.caddy"] = _substitute(caddy_tmpl, mapping)
        plan.files[f"initdb/{name}.sql"] = _substitute(sql_tmpl, mapping)
        plan.files[f"tenants/{name}/tenant.env"] = (
            f"# Generated for shared-host tenant {name}\n"
            f"DOMAIN={mapping['DOMAIN']}\n"
            f"DB_NAME={mapping['DB_NAME']}\n"
            f"DB_USER={mapping['DB_USER']}\n"
            f"DB_PASSWORD={mapping['DB_PASSWORD']}\n"
            f"DB_HOST={mapping['DB_HOST']}\n"
            f"ODOO_VERSION={mapping['ODOO_VERSION']}\n"
            f"WORKERS={mapping['WORKERS']}\n"
            f"ERP_IMAGE={mapping['ERP_IMAGE']}\n"
        )

    # Always rebuild caddy override from full host tenant list so reverse_proxy
    # can resolve erp-<name> on each isolated tenant network.
    override_networks: dict[str, Any] = {}
    caddy_nets = ["edge"]
    for tenant in host.tenants:
        key = f"tenant_{tenant.name}"
        caddy_nets.append(key)
        override_networks[key] = {
            "external": True,
            "name": f"optivantage_tenant_{tenant.name}",
        }
    override = {
        "services": {
            "caddy": {
                "networks": caddy_nets,
            }
        },
        "networks": {
            "edge": {"external": True, "name": "optivantage_shared_edge"},
            **override_networks,
        },
    }
    plan.files["caddy-networks.override.yml"] = (
        "# SPDX-License-Identifier: Apache-2.0\n"
        "# Generated — attaches Caddy to each isolated tenant network.\n"
        + yaml.safe_dump(override, sort_keys=False)
    )
    return plan


def apply_plan(
    plan: RenderPlan,
    *,
    root: Path,
    dry_run: bool = True,
) -> RenderPlan:
    if dry_run:
        return plan
    for rel, content in plan.files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for rel in plan.removed:
        path = root / rel
        if path.is_file():
            path.unlink()
    return plan


def remove_tenant(
    host: HostManifest,
    *,
    tenant_name: str,
    root: Path,
    dry_run: bool = True,
) -> RenderPlan:
    if not TENANT_KEY_RE.match(tenant_name):
        raise SharedTenantError(f"invalid tenant name: {tenant_name}")
    remaining = [t for t in host.tenants if t.name != tenant_name]
    if len(remaining) == len(host.tenants):
        raise SharedTenantError(f"tenant not in manifest: {tenant_name}")
    # Re-render remaining tenants + mark removed files
    original = host.tenants
    host.tenants = remaining
    templates_dir = root / "templates"
    try:
        plan = render_tenant_files(host, templates_dir=templates_dir, root=root)
    except SharedTenantError:
        host.tenants = original
        raise
    plan.removed = [
        f"tenants/{tenant_name}/docker-compose.yml",
        f"tenants/{tenant_name}/tenant.env",
        f"Caddyfile.d/{tenant_name}.caddy",
        f"initdb/{tenant_name}.sql",
    ]
    if dry_run:
        return plan
    apply_plan(plan, root=root, dry_run=False)
    # Remove orphan tenant dir files
    for rel in plan.removed:
        path = root / rel
        if path.is_file():
            path.unlink()
    tenant_dir = root / "tenants" / tenant_name
    if tenant_dir.is_dir() and not any(tenant_dir.iterdir()):
        tenant_dir.rmdir()
    return plan
