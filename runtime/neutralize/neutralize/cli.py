# SPDX-License-Identifier: Apache-2.0
"""CLI entrypoints for staging PHI neutralization."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .filestore import scrub_filestore
from .rules import load_extra_rules_from_mapping
from .sql import neutralize_sql


def _load_yaml_mapping(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    text = Path(path).read_text(encoding="utf-8")
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "PyYAML is required to load tenant manifests. "
            "Install with: pip install PyYAML"
        ) from exc
    data = yaml.safe_load(text)
    return data if isinstance(data, dict) else None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="neutralize",
        description="Staging PHI neutralization (SQL + filestore).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Plan only (default). No mutations are committed.",
    )
    common.add_argument(
        "--apply",
        action="store_true",
        help="Apply mutations (overrides --dry-run).",
    )
    common.add_argument(
        "--run-salt",
        default=None,
        help="Optional fixed run salt (tests only). Prefer ephemeral default.",
    )
    common.add_argument(
        "--tenant-yaml",
        default=None,
        help="Optional tenant.yaml path for neutralize.extra_rules.",
    )

    sql_p = sub.add_parser("sql", parents=[common], help="SQL column neutralization")
    sql_p.add_argument("--database-url", required=True, help="PostgreSQL URL")
    sql_p.add_argument(
        "--staging-url",
        default=None,
        help="Value for web.base.url on staging (default: https://staging.example.invalid)",
    )
    sql_p.add_argument(
        "--no-connect",
        action="store_true",
        help="Plan rules only without opening a database connection.",
    )

    fs_p = sub.add_parser(
        "filestore", parents=[common], help="On-disk filestore attachment scrubbing"
    )
    fs_p.add_argument("--filestore-root", required=True, help="Filestore directory root")
    fs_p.add_argument(
        "--database-url",
        default=None,
        help="Optional PostgreSQL URL to sync ir_attachment metadata",
    )

    all_p = sub.add_parser(
        "all", parents=[common], help="Run SQL then filestore neutralization"
    )
    all_p.add_argument("--database-url", required=True, help="PostgreSQL URL")
    all_p.add_argument("--filestore-root", required=True, help="Filestore directory root")
    all_p.add_argument("--staging-url", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    dry_run = not bool(getattr(args, "apply", False))
    mapping = _load_yaml_mapping(getattr(args, "tenant_yaml", None))
    extra_rules = load_extra_rules_from_mapping(mapping)

    try:
        if args.command == "sql":
            result = neutralize_sql(
                args.database_url,
                dry_run=dry_run,
                extra_rules=extra_rules or None,
                run_salt=args.run_salt,
                staging_url=args.staging_url,
                connect=not args.no_connect,
            )
            print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
            return 0

        if args.command == "filestore":
            result = scrub_filestore(
                args.filestore_root,
                dry_run=dry_run,
                database_url=args.database_url,
                run_salt=args.run_salt,
            )
            print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
            return 0

        if args.command == "all":
            sql_result = neutralize_sql(
                args.database_url,
                dry_run=dry_run,
                extra_rules=extra_rules or None,
                run_salt=args.run_salt,
                staging_url=args.staging_url,
            )
            fs_result = scrub_filestore(
                args.filestore_root,
                dry_run=dry_run,
                database_url=args.database_url,
                run_salt=args.run_salt,
            )
            print(
                json.dumps(
                    {"sql": sql_result.to_dict(), "filestore": fs_result.to_dict()},
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0

        parser.error(f"unknown command {args.command}")
        return 2
    except Exception as exc:
        print(json.dumps({"error": str(exc), "phase": 2}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
