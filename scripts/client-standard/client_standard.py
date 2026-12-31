#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the script that is piped into ``odoo shell`` for one client database.

    client_standard.py seed  --config clients/example-client.yaml            # dry run (default)
    client_standard.py seed  --config ... --apply [--commit]                 # writes only empty fields
    client_standard.py audit --config clients/example-client.yaml
    client_standard.py check --config clients/example-client.yaml            # validate the config only

The output goes to stdout; pipe it into the database's ``odoo shell``.
Dry run and audit switch the database transaction to read-only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from client_config import ConfigError, load_config  # noqa: E402


def build(command: str, config: dict, options: dict) -> str:
    body = (HERE / ("odoo_seed.py" if command == "seed" else "odoo_audit.py")).read_text(encoding="utf-8")
    header = "CONFIG = json.loads(%r)\nOPTIONS = json.loads(%r)\n" % (
        json.dumps(config, ensure_ascii=False),
        json.dumps(options),
    )
    return "import json\n" + header + body


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["seed", "audit", "check"])
    parser.add_argument("--config", required=True, help="per-client YAML config (kept outside the repository)")
    parser.add_argument("--apply", action="store_true", help="seed: write the FILL items (default is a read-only dry run)")
    parser.add_argument("--commit", action="store_true", help="seed: with --apply, commit; otherwise the writes are rolled back")
    parser.add_argument("--replace", action="append", choices=["legal_name", "address", "logo"], default=[],
                        help="seed: optional replacement of an existing value; repeat for each item (off by default)")
    args = parser.parse_args(argv)
    if args.command != "seed" and (args.apply or args.commit or args.replace):
        parser.error("--apply, --commit and --replace are only for seed")
    if args.commit and not args.apply:
        parser.error("--commit needs --apply")
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print("CONFIG ERROR: %s" % exc, file=sys.stderr)
        return 2
    if args.command == "check":
        assets = ", ".join("%s=%s" % (k, v["file"]) for k, v in sorted(config["_assets"].items())) or "none"
        print("CONFIG OK %s (images: %s)" % (config["_source"], assets))
        return 0
    sys.stdout.write(build(args.command, config, {"apply": args.apply, "commit": args.commit, "replace": sorted(set(args.replace))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
