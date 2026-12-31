#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Read-only preflight check for staged or combined module upgrades.

Compares the addons that match the database (--previous) with the addons about
to be loaded (--current). Every changed existing module must be named in --upgrade.
With --database-modules, also compares manifest versions against the database and
ignores modules that are not installed.
"""

import argparse
import ast
import hashlib
import sys
from pathlib import Path

ACTIVE = {"installed", "to upgrade", "to install", "to remove"}


def names(value):
    result = [item.strip() for item in value.split(",")] if value else []
    if any(not item for item in result):
        raise argparse.ArgumentTypeError("module list contains an empty name")
    return set(result)


def manifest_path(module):
    for filename in ("__manifest__.py", "__openerp__.py"):
        path = module / filename
        if path.is_file():
            return path
    return None


def addons(directory):
    root = Path(directory)
    if not root.is_dir():
        raise ValueError(f"addons directory does not exist: {directory}")
    return {p.name: p for p in root.iterdir() if p.is_dir() and manifest_path(p)}


def fingerprint(module):
    result = {}
    for path in sorted(module.rglob("*")):
        rel = path.relative_to(module)
        if any(part in {"__pycache__", ".git"} for part in rel.parts) or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            result[str(rel)] = "symlink:" + str(path.readlink())
        elif path.is_file():
            result[str(rel)] = hashlib.sha256(path.read_bytes()).hexdigest()
        if path.is_symlink() and path.is_file():
            result[str(rel)] += ":" + hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def manifest_version(module):
    path = manifest_path(module)
    data = ast.literal_eval(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"invalid manifest: {path}")
    return str(data.get("version", "1.0"))


def versions_match(disk, database):
    if disk == database:
        return True
    # Odoo prefixes a short manifest version with the server series (for example 20.0).
    disk_parts = disk.split(".")
    db_parts = database.split(".")
    return (
        len(disk_parts) <= 3
        and len(db_parts) == len(disk_parts) + 2
        and db_parts[2:] == disk_parts
    )


def read_database(path):
    modules = {}
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not parts[0] or not parts[2]:
            raise ValueError(f"database module list line {number}: expected name|version|state")
        if parts[0] in modules:
            raise ValueError(f"database module list line {number}: duplicate module {parts[0]}")
        modules[parts[0]] = (parts[1], parts[2])
    if not modules:
        raise ValueError("database module list is empty")
    return modules


def check(current, previous=None, database=None, upgrade=(), install=()):
    now = addons(current)
    before = addons(previous) if previous is not None else None
    if before is None and database is None:
        raise ValueError("provide --previous, --database-modules, or both")
    upgrade, install = set(upgrade), set(install)
    errors = []
    notes = []

    def covered(module):
        return "all" in upgrade or module in upgrade

    # Requested core modules may live outside this custom addons directory.
    for module in sorted((upgrade - {"all"}) | install):
        if module not in now and (database is None or module not in database):
            errors.append(f"{module}: requested for upgrade or install but not found")

    for module in sorted(set(now) | set(before or {})):
        state = database.get(module, ("", "absent"))[1] if database is not None else None
        active = database is None or state in ACTIVE

        if before is not None and module in before and module not in now:
            if active:
                errors.append(f"{module}: module code was removed; restore it or uninstall the module properly")
            continue
        if module not in now:
            continue

        if database is not None and state in {"to install"}:
            if module not in install:
                errors.append(f"{module}: database state is 'to install'; include it in --install")
            continue
        if database is not None and state == "to remove":
            errors.append(f"{module}: database state is 'to remove'; finish the uninstall first")
            continue

        changed = before is not None and module in before and fingerprint(before[module]) != fingerprint(now[module])
        if not active:
            if before is not None and module not in before and module not in install:
                notes.append(f"{module}: new module on disk, not installed; install it with -i when needed")
            continue

        if changed and not covered(module) and module not in install:
            errors.append(
                f"{module}: code changed but the module is not in this upgrade; "
                "keep its previous code until its own step, or add it to this -u run"
            )
        if database is not None:
            disk = manifest_version(now[module])
            stored = database[module][0]
            if state == "to upgrade" and not covered(module):
                errors.append(f"{module}: database state is 'to upgrade'; include it in --upgrade")
            elif not versions_match(disk, stored) and not covered(module):
                errors.append(
                    f"{module}: manifest version {disk} differs from database version {stored or '(none)'}; "
                    "include it in --upgrade or restore the matching code"
                )
        elif before is not None and module not in before and module not in install:
            notes.append(f"{module}: new module on disk, not installed by this step; install it with -i when needed")

    return errors, notes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", help="addons copy matching the database before this step")
    parser.add_argument("--current", required=True, help="addons directory about to be loaded")
    parser.add_argument("--database-modules", help="psql output: name|latest_version|state, or - for stdin")
    parser.add_argument("--upgrade", type=names, default=set(), help="comma-separated modules for -u")
    parser.add_argument("--install", type=names, default=set(), help="comma-separated modules for -i")
    args = parser.parse_args(argv)
    try:
        database = read_database(args.database_modules) if args.database_modules else None
        errors, notes = check(args.current, args.previous, database, args.upgrade, args.install)
    except (OSError, ValueError, SyntaxError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    for note in notes:
        print(f"INFO {note}")
    for error in errors:
        print(f"FAIL {error}", file=sys.stderr)
    if errors:
        return 1
    print("PASS every changed module on disk is covered by this step")
    return 0


if __name__ == "__main__":
    sys.exit(main())
