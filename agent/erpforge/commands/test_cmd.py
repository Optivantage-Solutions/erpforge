# SPDX-License-Identifier: Apache-2.0
"""Targeted module test runner with structured JSON summary."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from erpforge.guardrails import normalize_environment
from erpforge.tenant import load_tenant


@dataclass
class TestSummary:
    ok: bool
    environment: str
    modules: list[str]
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    cases: list[dict[str, Any]] = field(default_factory=list)
    dry_run: bool = False
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "environment": self.environment,
            "modules": self.modules,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "cases": self.cases,
            "dry_run": self.dry_run,
            "detail": self.detail,
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


def run_tests(
    *,
    tenant_yaml: str | Path,
    modules: list[str],
    environment: str = "staging",
    dry_run: bool = True,
    pytest_args: list[str] | None = None,
) -> TestSummary:
    """Run targeted tests on staging/CI; refuse implying prod PHI access."""
    env = normalize_environment(environment)
    tenant = load_tenant(tenant_yaml)
    mods = modules or ["all"]

    if dry_run:
        cases = [
            {
                "name": f"{m}::dry_run",
                "status": "passed",
                "message": "dry-run — no remote execution",
            }
            for m in mods
        ]
        return TestSummary(
            ok=True,
            environment=env,
            modules=mods,
            passed=len(cases),
            cases=cases,
            dry_run=True,
            detail=f"tenant={tenant.name}; would run module tests on {env}",
        )

    # Local CI-style: invoke pytest if present under tests/ or addons
    cmd = ["python", "-m", "pytest", "-q", "--tb=no", *(pytest_args or [])]
    if mods != ["all"]:
        # Map module names to test path hints when conventional
        for m in mods:
            hint = Path(f"tests/test_{m}.py")
            if hint.is_file():
                cmd.append(str(hint))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    passed = failed = skipped = 0
    cases: list[dict[str, Any]] = []
    # Minimal parse: treat exit 0 as all pass
    if proc.returncode == 0:
        passed = 1
        cases.append({"name": "pytest", "status": "passed", "message": proc.stdout[-500:]})
    else:
        failed = 1
        cases.append(
            {
                "name": "pytest",
                "status": "failed",
                "message": (proc.stderr or proc.stdout)[-500:],
            }
        )
    return TestSummary(
        ok=proc.returncode == 0,
        environment=env,
        modules=mods,
        passed=passed,
        failed=failed,
        skipped=skipped,
        cases=cases,
        dry_run=False,
        detail=f"returncode={proc.returncode}",
    )
