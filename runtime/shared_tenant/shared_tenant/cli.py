# SPDX-License-Identifier: Apache-2.0
"""CLI for shared-host tenant render / add / remove."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from shared_tenant.render import (
    SharedTenantError,
    apply_plan,
    default_shared_host_root,
    load_host_manifest,
    remove_tenant,
    render_tenant_files,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shared-tenant",
        description=(
            "Render/add/remove isolated tenant stacks for optivantage shared-host "
            "(Compose + Caddy + DB init)."
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Path to runtime/docker/shared-host (auto-detected when omitted)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="Shared-host tenant packing YAML (kind: SharedHost)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print plan without writing files",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_render = sub.add_parser("render", help="Render all tenants from the manifest")
    p_render.add_argument("--tenant", default=None, help="Limit to one tenant name")

    p_add = sub.add_parser(
        "add",
        help="Render a single tenant already listed in the manifest",
    )
    p_add.add_argument("--tenant", required=True)

    p_rm = sub.add_parser(
        "remove",
        help="Remove rendered artifacts for a tenant (manifest should omit it)",
    )
    p_rm.add_argument("--tenant", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        root = args.root or default_shared_host_root()
        host = load_host_manifest(args.manifest)
        templates = root / "templates"
        if not templates.is_dir():
            raise SharedTenantError(f"templates directory missing: {templates}")

        if args.command in {"render", "add"}:
            # Always rebuild the full plan (including caddy override) so edge
            # stays attached to every tenant network.
            plan = render_tenant_files(host, templates_dir=templates, root=root)
            if args.tenant:
                # Ensure the requested tenant exists before applying.
                names = {t.name for t in host.tenants}
                if args.tenant not in names:
                    raise SharedTenantError(f"tenant not found in manifest: {args.tenant}")
            apply_plan(plan, root=root, dry_run=args.dry_run)
            payload = {
                "ok": True,
                "command": args.command,
                "dry_run": args.dry_run,
                "root": str(root),
                **plan.to_dict(),
            }
        elif args.command == "remove":
            plan = remove_tenant(
                host, tenant_name=args.tenant, root=root, dry_run=args.dry_run
            )
            payload = {
                "ok": True,
                "command": "remove",
                "dry_run": args.dry_run,
                "root": str(root),
                **plan.to_dict(),
            }
        else:
            parser.error(f"unknown command {args.command}")
            return 2

        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            mode = "DRY_RUN" if args.dry_run else "APPLY"
            print(f"[{mode}] {args.command}: {len(payload['files'])} files")
            for rel in payload["files"]:
                print(f"  + {rel}")
            for rel in payload.get("removed") or []:
                print(f"  - {rel}")
        return 0
    except SharedTenantError as exc:
        err = {"ok": False, "error": str(exc)}
        if getattr(args, "json", False):
            print(json.dumps(err, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
