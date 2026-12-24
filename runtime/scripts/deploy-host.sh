#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Thin wrapper around bootstrap-host.sh for dedicated EC2 hosts.
# Prefer this name in runbooks; keeps IMAGE_URI / local-build semantics identical.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${SCRIPT_DIR}/bootstrap-host.sh" "$@"
