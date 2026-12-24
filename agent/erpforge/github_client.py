# SPDX-License-Identifier: Apache-2.0
"""GitHub Actions workflow_dispatch helpers (mockable; dry-run safe)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol


class GitHubClient(Protocol):
    def dispatch_workflow(
        self,
        *,
        owner: str,
        repo: str,
        workflow_id: str,
        ref: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]: ...


@dataclass
class DryRunGitHubClient:
    """Records dispatch calls without contacting GitHub."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def dispatch_workflow(
        self,
        *,
        owner: str,
        repo: str,
        workflow_id: str,
        ref: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "owner": owner,
            "repo": repo,
            "workflow_id": workflow_id,
            "ref": ref,
            "inputs": inputs,
            "dry_run": True,
        }
        self.calls.append(payload)
        return {"ok": True, "dry_run": True, "dispatch": payload}


@dataclass
class HttpGitHubClient:
    """Minimal REST client for workflow_dispatch."""

    token: str
    api_base: str = "https://api.github.com"

    def dispatch_workflow(
        self,
        *,
        owner: str,
        repo: str,
        workflow_id: str,
        ref: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        url = (
            f"{self.api_base}/repos/{owner}/{repo}/actions/workflows/"
            f"{workflow_id}/dispatches"
        )
        body = json.dumps({"ref": ref, "inputs": inputs}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "erpforge",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return {"ok": True, "status": resp.status, "dry_run": False}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            return {"ok": False, "status": exc.code, "error": detail, "dry_run": False}


def get_github_client(*, dry_run: bool = False) -> GitHubClient:
    if dry_run:
        return DryRunGitHubClient()
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        # Fall back to dry-run recorder when no token — never invent credentials.
        return DryRunGitHubClient()
    return HttpGitHubClient(token=token)


def parse_repo_slug(slug: str) -> tuple[str, str]:
    parts = slug.strip().split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"repo must be owner/name, got {slug!r}")
    return parts[0], parts[1]
