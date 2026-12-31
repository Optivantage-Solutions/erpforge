#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Load and validate a per-client config file for the client standard scripts.

The config holds client-specific values only. It must never hold secrets:
passwords, client secrets, API keys and tokens are rejected by key name.
Real client configs stay outside the repository (see .gitignore).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from pathlib import Path
from typing import Any

import yaml

SECRET_KEY_RE = re.compile(
    r"(secret|password|passwd|api[_-]?key|token|private[_-]?key|credential)", re.I
)

# key path -> required?
SCHEMA: dict[str, bool] = {
    "client.slug": True,
    "client.domain": True,
    "client.database": True,
    "company.display_name": True,
    "company.legal_name": True,
    "company.logo": False,
    "company.street": False,
    "company.street2": False,
    "company.city": False,
    "company.state": False,
    "company.zip": False,
    "company.country": False,
    "company.phone": False,
    "company.email": False,
    "company.website": False,
    "company.timezone": False,
    "company.currency": False,
    "company.date_format": False,
    "signin.display_name": False,
    "signin.logo": False,
    "signin.description": False,
    "signin.homepage": False,
    "signin.support_contact": False,
    "signin.brand_color": False,
    "signin.welcome_headline": False,
    "admin_user.login": True,
    "admin_user.name": False,
    "admin_user.title": False,
    "admin_user.photo": False,
    "entra.tenant_id": False,
    "entra.client_id": False,
    "entra.client_secret_expires": False,
    "standard.entra_sso_version": False,
    "standard.products_app": False,
}

DEFAULTS = {
    "company.timezone": "America/New_York",
    "company.currency": "USD",
    "company.date_format": "%m/%d/%Y",
    "standard.entra_sso_version": "20.0.1.5.1",
}

HEX_RE = re.compile(r"^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


class ConfigError(ValueError):
    pass


def _walk(node: Any, prefix: str = ""):
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            yield path, value
            yield from _walk(value, path)


def get(cfg: dict, path: str, default: Any = None) -> Any:
    node: Any = cfg
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def load_config(path: str | os.PathLike) -> dict:
    """Return the validated config with defaults applied and image files embedded."""
    file = Path(path)
    try:
        raw = yaml.safe_load(file.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{file}: not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{file}: top level must be a mapping")

    errors: list[str] = []
    known_sections = {p.split(".")[0] for p in SCHEMA}
    for key in raw:
        if key not in known_sections:
            errors.append(f"unknown section '{key}'")
    for key_path, value in _walk(raw):
        if SECRET_KEY_RE.search(key_path.split(".")[-1]) and not key_path.endswith("_expires"):
            errors.append(f"'{key_path}' looks like a secret; secrets never go in the config file")
        if "." in key_path and key_path not in SCHEMA and not isinstance(value, dict):
            errors.append(f"unknown key '{key_path}'")
        if isinstance(value, str) and "-----BEGIN" in value:
            errors.append(f"'{key_path}' contains key material")
    for key_path, required in SCHEMA.items():
        value = get(raw, key_path)
        if required and (value is None or str(value).strip() == ""):
            errors.append(f"missing required key '{key_path}'")
        if value is not None and not isinstance(value, (str, int, float)):
            errors.append(f"'{key_path}' must be a single value")

    cfg = {k: dict(v) if isinstance(v, dict) else v for k, v in raw.items()}
    for key_path, default in DEFAULTS.items():
        if get(cfg, key_path) in (None, ""):
            section, key = key_path.split(".")
            cfg.setdefault(section, {})[key] = default
    for section in ("company", "signin", "admin_user", "entra", "standard", "client"):
        cfg.setdefault(section, {})
    for section in ("company", "signin", "admin_user", "entra", "standard", "client"):
        for key, value in list(cfg[section].items()):
            if isinstance(value, (int, float)):
                cfg[section][key] = str(value)
            if isinstance(cfg[section][key], str):
                cfg[section][key] = cfg[section][key].strip()

    slug = get(cfg, "client.slug", "")
    if slug and not SLUG_RE.match(slug):
        errors.append("client.slug must be lowercase letters, digits and dashes")
    color = get(cfg, "signin.brand_color", "")
    if color and not HEX_RE.match(color):
        errors.append("signin.brand_color must be a hex color such as #1f3a5f")
    for key_path in ("entra.tenant_id", "entra.client_id"):
        value = get(cfg, key_path, "")
        if value and not GUID_RE.match(value):
            errors.append(f"{key_path} must be a GUID")
    for key_path in ("company.website", "signin.homepage"):
        value = get(cfg, key_path, "")
        if value and not re.match(r"^(https?://)?[^\s/]+\.[^\s]+$", value):
            errors.append(f"{key_path} must be a web address")
    if errors:
        raise ConfigError(f"{file}: " + "; ".join(errors))

    assets: dict[str, dict] = {}
    for key_path in ("company.logo", "signin.logo", "admin_user.photo"):
        value = get(cfg, key_path, "")
        if not value:
            continue
        image = Path(value)
        if not image.is_absolute():
            image = (file.parent / image).resolve()
        if not image.is_file():
            raise ConfigError(f"{file}: {key_path} file not found: {image}")
        suffix = image.suffix.lower()
        if suffix == ".svg":
            raise ConfigError(f"{file}: {key_path} is SVG; use a PNG rendering of the logo")
        if suffix not in IMAGE_TYPES:
            raise ConfigError(f"{file}: {key_path} must be PNG, JPEG, GIF or WEBP")
        data = image.read_bytes()
        assets[key_path] = {
            "file": image.name,
            "mimetype": IMAGE_TYPES[suffix],
            "bytes": len(data),
            "sha1": hashlib.sha1(data).hexdigest(),
            "data": base64.b64encode(data).decode(),
        }
    cfg["_assets"] = assets
    cfg["_source"] = file.name
    return cfg
