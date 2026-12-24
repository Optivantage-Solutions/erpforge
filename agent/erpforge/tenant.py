# SPDX-License-Identifier: Apache-2.0
"""Load and inspect tenant.yaml manifests."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from erpforge.errors import ConfigError


@dataclass(frozen=True)
class AgentGuardrails:
    """Hard agent guardrails from tenant.yaml (code-enforced)."""

    allow_prod_write: bool = False
    allow_prod_phi_read: bool = False
    allow_staging_shell: bool = True
    require_human_approval_for_apply: bool = True
    allowed_actions: tuple[str, ...] = ("plan", "validate", "neutralize-dry-run")
    denied_actions: tuple[str, ...] = ("destroy", "disable-deletion-protection")
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_mapping(cls, data: dict[str, Any] | None) -> AgentGuardrails:
        src = data or {}
        return cls(
            allow_prod_write=bool(src.get("allow_prod_write", False)),
            allow_prod_phi_read=bool(src.get("allow_prod_phi_read", False)),
            allow_staging_shell=bool(src.get("allow_staging_shell", True)),
            require_human_approval_for_apply=bool(
                src.get("require_human_approval_for_apply", True)
            ),
            allowed_actions=tuple(
                src.get("allowed_actions")
                or ("plan", "validate", "neutralize-dry-run")
            ),
            denied_actions=tuple(
                src.get("denied_actions")
                or ("destroy", "disable-deletion-protection")
            ),
            raw=dict(src),
        )


@dataclass(frozen=True)
class TenantManifest:
    """Parsed tenant blueprint."""

    path: Path
    data: dict[str, Any]

    @property
    def name(self) -> str:
        meta = self.data.get("metadata") or {}
        return str(meta.get("name") or "unknown")

    @property
    def environment(self) -> str:
        meta = self.data.get("metadata") or {}
        return str(meta.get("environment") or "production")

    @property
    def spec(self) -> dict[str, Any]:
        spec = self.data.get("spec")
        return spec if isinstance(spec, dict) else {}

    @property
    def mode(self) -> str:
        return str(self.spec.get("mode") or "dedicated")

    @property
    def profile(self) -> str:
        return str(self.spec.get("profile") or "standard")

    @property
    def is_hipaa(self) -> bool:
        return self.profile.lower() == "hipaa"

    @property
    def is_shared_host(self) -> bool:
        return self.mode.lower() in {"shared-host", "shared_host"}

    @property
    def guardrails(self) -> AgentGuardrails:
        return AgentGuardrails.from_mapping(self.spec.get("agent_guardrails"))

    @property
    def staging(self) -> dict[str, Any]:
        staging = self.spec.get("staging")
        return staging if isinstance(staging, dict) else {}


def load_tenant(path: str | Path) -> TenantManifest:
    """Load a tenant.yaml file into a TenantManifest."""
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"tenant.yaml not found: {p}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"tenant.yaml must be a mapping: {p}")
    return TenantManifest(path=p.resolve(), data=data)


def default_schema_path(start: Path | None = None) -> Path | None:
    """Locate examples/tenant.schema.json relative to cwd or this package."""
    candidates: list[Path] = []
    cwd = Path.cwd()
    candidates.append(cwd / "examples" / "tenant.schema.json")
    candidates.append(cwd / "tenant.schema.json")
    # Walk up from start / package for monorepo checkout
    here = start or Path(__file__).resolve()
    for parent in [here, *here.parents]:
        candidates.append(parent / "examples" / "tenant.schema.json")
        candidates.append(parent.parent / "examples" / "tenant.schema.json")
    for c in candidates:
        if c.is_file():
            return c.resolve()
    return None
