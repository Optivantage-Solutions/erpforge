#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fail if a client-specific config file is tracked by git."""

import re
import subprocess
import sys

ALLOWED = {"scripts/client-standard/example-client.yaml"}
PATTERN = re.compile(r"(^|/)(configs|clients)/|(^|/)[^/]*client[^/]*[.](yaml|yml|json)$", re.I)


def main():
    files = subprocess.run(["git", "ls-files"], check=True, capture_output=True, text=True).stdout.splitlines()
    bad = [f for f in files if PATTERN.search(f) and f not in ALLOWED]
    if bad:
        print("Client-specific configs must not be committed:")
        for f in bad:
            print(f)
        return 1
    print("No client-specific configs are tracked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
