# SPDX-License-Identifier: Apache-2.0
"""staging-create / staging-refresh command logic."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from erpforge.github_client import GitHubClient, get_github_client, parse_repo_slug
from erpforge.tenant import load_tenant


def staging_action(
    *,
    tenant_yaml: str | Path,
    action: str,  # create | refresh
    dry_run: bool = True,
    repo: str | None = None,
    ref: str = "main",
    workflow: str = "deploy-staging.yml",
    use_script: bool = False,
    script_path: str | Path | None = None,
    extra_script_args: list[str] | None = None,
    github: GitHubClient | None = None,
) -> dict[str, Any]:
    """Trigger staging workflow or run staging-refresh.sh."""
    tenant = load_tenant(tenant_yaml)
    if use_script:
        return _run_script(
            tenant_yaml=Path(tenant_yaml),
            dry_run=dry_run,
            script_path=script_path,
            extra_args=extra_script_args or [],
        )

    slug = repo or _repo_from_tenant(tenant)
    owner, name = parse_repo_slug(slug)
    client = github or get_github_client(dry_run=dry_run)
    inputs: dict[str, Any] = {
        "tenant_yaml": str(tenant_yaml),
        "dry_run": str(dry_run).lower() if dry_run else "false",
    }
    # workflow_dispatch boolean inputs expect JSON booleans via API; keep string for dry-run clarity
    result = client.dispatch_workflow(
        owner=owner,
        repo=name,
        workflow_id=workflow,
        ref=ref,
        inputs={
            "tenant_yaml": str(tenant_yaml),
            "dry_run": dry_run,
            "action": action,
        },
    )
    return {
        "ok": bool(result.get("ok", True)),
        "action": action,
        "tenant": tenant.name,
        "dry_run": dry_run,
        "repo": slug,
        "workflow": workflow,
        "result": result,
        "inputs": inputs,
    }


def _repo_from_tenant(tenant: Any) -> str:
    oidc = (tenant.guardrails.raw or {}).get("github_oidc") or {}
    repo = oidc.get("repository")
    if not repo:
        raise ValueError(
            "pass --repo owner/name or set agent_guardrails.github_oidc.repository"
        )
    return str(repo)


def _run_script(
    *,
    tenant_yaml: Path,
    dry_run: bool,
    script_path: str | Path | None,
    extra_args: list[str],
) -> dict[str, Any]:
    path = Path(script_path) if script_path else _find_staging_script()
    if path is None or not path.is_file():
        return {
            "ok": False,
            "error": "staging-refresh.sh not found; pass --script or use workflow mode",
            "dry_run": dry_run,
        }
    env = os.environ.copy()
    if dry_run:
        env["DRY_RUN"] = "1"
    cmd = [
        str(path),
        "--tenant-yaml",
        str(tenant_yaml),
        *extra_args,
    ]
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "command": cmd,
            "env": {"DRY_RUN": env.get("DRY_RUN")},
        }
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    return {
        "ok": proc.returncode == 0,
        "dry_run": False,
        "command": cmd,
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def _find_staging_script() -> Path | None:
    candidates = [
        Path.cwd() / "runtime/scripts/staging-refresh.sh",
        Path(__file__).resolve().parents[3] / "runtime/scripts/staging-refresh.sh",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None
