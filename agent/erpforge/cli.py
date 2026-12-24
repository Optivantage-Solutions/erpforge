# SPDX-License-Identifier: Apache-2.0
"""erpforge CLI — trademark-safe agent control plane."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from erpforge import __version__
from erpforge.commands.deploy_cmd import deploy_or_rollback, refuse_direct_prod_write
from erpforge.commands.hipaa_audit_cmd import hipaa_audit
from erpforge.commands.init_cmd import init_project
from erpforge.commands.logs_cmd import fetch_logs
from erpforge.commands.shell_cmd import run_shell
from erpforge.commands.staging import staging_action
from erpforge.commands.test_cmd import run_tests
from erpforge.errors import ErpforgeError
from erpforge.validate import validate_tenant


def _emit(data: Any, *, as_json: bool) -> int:
    if as_json or isinstance(data, (dict, list)):
        if isinstance(data, dict) and data.get("table") and not as_json:
            print(data["table"])
            return 0 if data.get("ok", True) else 1
        text = json.dumps(data, indent=2, default=str)
        print(text)
        if isinstance(data, dict) and "ok" in data:
            return 0 if data["ok"] else 1
        return 0
    print(data)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="erpforge",
        description=(
            "Agent-native control plane for ErpForge "
            "(compatible with Odoo Community 18/19/20)."
        ),
    )
    parser.add_argument("--version", action="version", version=f"erpforge {__version__}")
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON for all commands",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Scaffold tenant.yaml, workflows, Cursor rules")
    p_init.add_argument("--dest", type=Path, default=Path("."), help="Target directory")
    p_init.add_argument("--name", required=True, help="Tenant name (metadata.name)")
    p_init.add_argument("--domain", required=True, help="Primary HTTPS domain")
    p_init.add_argument(
        "--profile",
        choices=["standard", "hipaa"],
        default="hipaa",
    )
    p_init.add_argument(
        "--mode",
        choices=["dedicated", "shared-host"],
        default="dedicated",
        help="dedicated (default) or shared-host (non-HIPAA packing only)",
    )
    p_init.add_argument(
        "--odoo-version",
        default="18.0",
        choices=["18.0", "19.0", "20.0"],
        help="Community edition line for Docker build arg",
    )
    p_init.add_argument("--github-repo", default="example-org/example-erp")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")

    # validate
    p_val = sub.add_parser("validate", help="Validate tenant.yaml + HIPAA invariants")
    p_val.add_argument(
        "--tenant-yaml",
        default="tenant.yaml",
        help="Path to tenant manifest",
    )
    p_val.add_argument("--schema", type=Path, default=None, help="JSON Schema path")

    # staging-create / staging-refresh
    for name, action in (
        ("staging-create", "create"),
        ("staging-refresh", "refresh"),
    ):
        p = sub.add_parser(name, help=f"Staging {action} via workflow or script")
        p.add_argument("--tenant-yaml", default="tenant.yaml")
        p.add_argument("--dry-run", action="store_true", default=True)
        p.add_argument("--apply", action="store_true", help="Disable dry-run")
        p.add_argument("--repo", default=None, help="owner/name for workflow_dispatch")
        p.add_argument("--ref", default="main")
        p.add_argument("--use-script", action="store_true")
        p.add_argument("--script", default=None)
        p.set_defaults(staging_action=action)

    # test
    p_test = sub.add_parser("test", help="Run targeted module tests (JSON summary)")
    p_test.add_argument("--tenant-yaml", default="tenant.yaml")
    p_test.add_argument("--environment", default="staging")
    p_test.add_argument(
        "--module",
        action="append",
        dest="modules",
        default=[],
        help="Module name (repeatable)",
    )
    p_test.add_argument("--dry-run", action="store_true", default=True)
    p_test.add_argument("--apply", action="store_true")

    # logs
    p_logs = sub.add_parser("logs", help="Fetch logs (prod always redacted)")
    p_logs.add_argument("--tenant-yaml", default="tenant.yaml")
    p_logs.add_argument("--environment", default="staging")
    p_logs.add_argument("--log-group", default=None)
    p_logs.add_argument("--filter", dest="filter_pattern", default=None)
    p_logs.add_argument("--limit", type=int, default=100)
    p_logs.add_argument("--dry-run", action="store_true", default=True)
    p_logs.add_argument("--apply", action="store_true")

    # shell
    p_shell = sub.add_parser(
        "shell",
        help="Run odoo-bin shell snippet (staging only; hard-refused on prod)",
    )
    p_shell.add_argument("--tenant-yaml", default="tenant.yaml")
    p_shell.add_argument("--environment", default="staging")
    p_shell.add_argument("--code", required=True, help="Python snippet for shell")
    p_shell.add_argument("--dry-run", action="store_true", default=True)
    p_shell.add_argument("--apply", action="store_true")

    # deploy / rollback
    for name, action in (("deploy", "deploy"), ("rollback", "rollback")):
        p = sub.add_parser(name, help=f"{action} via GitHub Actions workflow_dispatch")
        p.add_argument("--tenant-yaml", default="tenant.yaml")
        p.add_argument("--environment", default="production")
        p.add_argument("--repo", default=None)
        p.add_argument("--ref", default="main")
        p.add_argument("--image-uri", default=None)
        p.add_argument("--previous-image-uri", default=None)
        p.add_argument("--workflow", default="deploy-prod.yml")
        p.add_argument("--dry-run", action="store_true", default=True)
        p.add_argument("--apply", action="store_true")
        p.add_argument(
            "--direct",
            action="store_true",
            help="Attempt direct prod write (refused when allow_prod_write=false)",
        )
        p.set_defaults(deploy_action=action)

    # hipaa-audit
    p_hipaa = sub.add_parser("hipaa-audit", help="Evaluate HIPAA checklist (mockable)")
    p_hipaa.add_argument("--tenant-yaml", default=None)
    p_hipaa.add_argument("--tenant-name", default=None)
    p_hipaa.add_argument("--db-instance-id", default=None)
    p_hipaa.add_argument("--instance-id", default=None)
    p_hipaa.add_argument("--app-security-group-id", default=None)
    p_hipaa.add_argument("--backup-bucket", default=None)
    p_hipaa.add_argument("--kms-key-id", default=None)
    p_hipaa.add_argument("--secret-id", default=None)
    p_hipaa.add_argument("--region", default=None)
    p_hipaa.add_argument("--dry-run", action="store_true", default=True)
    p_hipaa.add_argument("--apply", action="store_true", help="Use live boto3")
    p_hipaa.add_argument(
        "--output",
        choices=["json", "table"],
        default="table",
    )

    # internal: refuse-direct (for tests / scripting)
    p_ref = sub.add_parser(
        "refuse-direct-prod-write",
        help=argparse.SUPPRESS,
    )
    p_ref.add_argument("--tenant-yaml", default="tenant.yaml")
    p_ref.add_argument("--action", default="apply")

    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # Allow `--json` anywhere; argparse parent flags otherwise require position.
    as_json_flag = False
    cleaned: list[str] = []
    for tok in raw:
        if tok == "--json":
            as_json_flag = True
        else:
            cleaned.append(tok)

    parser = build_parser()
    args = parser.parse_args(cleaned)
    as_json = as_json_flag or bool(args.json)

    try:
        return _dispatch(args, as_json=as_json)
    except ErpforgeError as exc:
        payload = {"ok": False, "error": str(exc), "type": type(exc).__name__}
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except (ValueError, FileNotFoundError) as exc:
        payload = {"ok": False, "error": str(exc), "type": type(exc).__name__}
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


def _dry(args: argparse.Namespace) -> bool:
    if getattr(args, "apply", False):
        return False
    return bool(getattr(args, "dry_run", True))


def _dispatch(args: argparse.Namespace, *, as_json: bool) -> int:
    cmd = args.command

    if cmd == "init":
        result = init_project(
            args.dest,
            name=args.name,
            domain=args.domain,
            profile=args.profile,
            mode=args.mode,
            odoo_version=args.odoo_version,
            github_repo=args.github_repo,
            force=args.force,
        )
        return _emit(result, as_json=True)

    if cmd == "validate":
        result = validate_tenant(args.tenant_yaml, schema_path=args.schema)
        return _emit(result.to_dict(), as_json=True)

    if cmd in {"staging-create", "staging-refresh"}:
        result = staging_action(
            tenant_yaml=args.tenant_yaml,
            action=args.staging_action,
            dry_run=_dry(args),
            repo=args.repo,
            use_script=args.use_script,
            script_path=args.script,
        )
        return _emit(result, as_json=True)

    if cmd == "test":
        summary = run_tests(
            tenant_yaml=args.tenant_yaml,
            modules=args.modules or ["all"],
            environment=args.environment,
            dry_run=_dry(args),
        )
        return _emit(summary.to_dict(), as_json=True)

    if cmd == "logs":
        result = fetch_logs(
            tenant_yaml=args.tenant_yaml,
            environment=args.environment,
            log_group=args.log_group,
            filter_pattern=args.filter_pattern,
            limit=args.limit,
            dry_run=_dry(args),
        )
        return _emit(result, as_json=True)

    if cmd == "shell":
        result = run_shell(
            tenant_yaml=args.tenant_yaml,
            code=args.code,
            environment=args.environment,
            dry_run=_dry(args),
        )
        return _emit(result, as_json=True)

    if cmd in {"deploy", "rollback"}:
        if args.direct:
            refuse_direct_prod_write(tenant_yaml=args.tenant_yaml, action=args.deploy_action)
        result = deploy_or_rollback(
            tenant_yaml=args.tenant_yaml,
            action=args.deploy_action,
            environment=args.environment,
            dry_run=_dry(args),
            repo=args.repo,
            ref=args.ref,
            image_uri=args.image_uri,
            previous_image_uri=args.previous_image_uri,
            workflow=args.workflow,
            bypass_guardrails=bool(args.direct),
        )
        return _emit(result, as_json=True)

    if cmd == "hipaa-audit":
        result = hipaa_audit(
            tenant_yaml=args.tenant_yaml,
            tenant_name=args.tenant_name,
            db_instance_id=args.db_instance_id,
            instance_id=args.instance_id,
            app_security_group_id=args.app_security_group_id,
            backup_bucket=args.backup_bucket,
            kms_key_id=args.kms_key_id,
            secret_id=args.secret_id,
            region=args.region,
            dry_run=_dry(args),
            output=args.output,
        )
        if args.output == "table" and not as_json:
            print(result.get("table", ""))
            return 0 if result.get("ok") else 1
        return _emit(result, as_json=True)

    if cmd == "refuse-direct-prod-write":
        refuse_direct_prod_write(tenant_yaml=args.tenant_yaml, action=args.action)
        return _emit({"ok": True}, as_json=True)

    parser = build_parser()
    parser.error(f"unknown command {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
