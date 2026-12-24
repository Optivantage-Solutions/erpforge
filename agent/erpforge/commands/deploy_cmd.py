# SPDX-License-Identifier: Apache-2.0
"""deploy / rollback via GitHub Actions workflow_dispatch."""

from __future__ import annotations

from typing import Any

from erpforge.github_client import GitHubClient, get_github_client, parse_repo_slug
from erpforge.guardrails import assert_prod_write_allowed, normalize_environment
from erpforge.tenant import load_tenant


def deploy_or_rollback(
    *,
    tenant_yaml: str,
    action: str,  # deploy | rollback
    environment: str = "production",
    dry_run: bool = True,
    repo: str | None = None,
    ref: str = "main",
    image_uri: str | None = None,
    previous_image_uri: str | None = None,
    workflow: str | None = None,
    github: GitHubClient | None = None,
    bypass_guardrails: bool = False,
) -> dict[str, Any]:
    """
    Trigger deploy-prod.yml (or rollback) via workflow_dispatch.

    When allow_prod_write is false, direct/unreviewed mutation is refused unless
    the caller uses workflow_dispatch mode (the only approved path). The CLI
    never performs direct AWS prod mutation — it only dispatches workflows.
    """
    tenant = load_tenant(tenant_yaml)
    env = normalize_environment(environment)
    guardrails = tenant.guardrails

    # Direct unreviewed prod mutation path — refused when allow_prod_write=false.
    if env == "production" and bypass_guardrails:
        assert_prod_write_allowed(
            environment=env,
            guardrails=guardrails,
            action=f"direct_{action}",
        )

    if env == "production" and not guardrails.allow_prod_write:
        # Still allow workflow_dispatch (human-reviewed GitOps); block claiming
        # a direct apply.
        path = "workflow_dispatch"
    else:
        path = "workflow_dispatch"

    wf = workflow or ("deploy-prod.yml" if action == "deploy" else "deploy-prod.yml")
    slug = repo
    if not slug:
        oidc = (guardrails.raw or {}).get("github_oidc") or {}
        slug = oidc.get("repository")
    if not slug:
        raise ValueError(
            "pass --repo owner/name or set agent_guardrails.github_oidc.repository"
        )
    owner, name = parse_repo_slug(str(slug))
    client = github or get_github_client(dry_run=dry_run)

    inputs: dict[str, Any] = {
        "tenant_yaml": tenant_yaml,
        "dry_run": dry_run,
    }
    if image_uri:
        inputs["image_uri"] = image_uri
    if action == "rollback":
        inputs["rollback"] = True
        if previous_image_uri:
            inputs["previous_image_uri"] = previous_image_uri
            inputs["image_uri"] = previous_image_uri
    elif previous_image_uri:
        inputs["previous_image_uri"] = previous_image_uri

    result = client.dispatch_workflow(
        owner=owner,
        repo=name,
        workflow_id=wf,
        ref=ref,
        inputs=inputs,
    )
    return {
        "ok": bool(result.get("ok", True)),
        "action": action,
        "environment": env,
        "tenant": tenant.name,
        "path": path,
        "allow_prod_write": guardrails.allow_prod_write,
        "message": (
            "dispatched GitHub Actions workflow (never direct unreviewed prod mutation "
            "when allow_prod_write is false)"
        ),
        "dry_run": dry_run,
        "repo": slug,
        "workflow": wf,
        "result": result,
    }


def refuse_direct_prod_write(
    *,
    tenant_yaml: str,
    action: str = "apply",
) -> None:
    """Explicit helper for tests / MCP: raise if direct prod write disallowed."""
    tenant = load_tenant(tenant_yaml)
    assert_prod_write_allowed(
        environment="production",
        guardrails=tenant.guardrails,
        action=action,
    )
