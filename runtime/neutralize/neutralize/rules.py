# SPDX-License-Identifier: Apache-2.0
"""Default and extensible PHI neutralization rules."""

from __future__ import annotations

from typing import Any

# Strategies understood by the SQL engine.
STRATEGY_TOKENIZE = "tokenize"
STRATEGY_HASH_EMAIL = "hash_email"
STRATEGY_HASH_PHONE = "hash_phone"
STRATEGY_HASH_LOGIN = "hash_login"
STRATEGY_HASH_VAT = "hash_vat"
STRATEGY_NULL = "null"
STRATEGY_EMPTY = "empty"
STRATEGY_PRESERVE_ADMIN_HASH_REST = "preserve_admin_hash_rest"
STRATEGY_RESET_PASSWORD = "reset_password"
STRATEGY_DISABLE = "disable"
STRATEGY_MAILPIT = "mailpit"
STRATEGY_STAGING_URL = "staging_url"
STRATEGY_SET_TRUE = "set_true"
STRATEGY_SET_BANNER = "set_banner"
STRATEGY_SCRUB_SECRET = "scrub_secret"

# Representative Community schema PHI/PII column targets.
DEFAULT_COLUMN_TARGETS: list[dict[str, str]] = [
    # res_partner
    {"table": "res_partner", "column": "name", "strategy": STRATEGY_TOKENIZE},
    {"table": "res_partner", "column": "email", "strategy": STRATEGY_HASH_EMAIL},
    {"table": "res_partner", "column": "phone", "strategy": STRATEGY_HASH_PHONE},
    {"table": "res_partner", "column": "mobile", "strategy": STRATEGY_HASH_PHONE},
    {"table": "res_partner", "column": "street", "strategy": STRATEGY_TOKENIZE},
    {"table": "res_partner", "column": "street2", "strategy": STRATEGY_NULL},
    {"table": "res_partner", "column": "city", "strategy": STRATEGY_TOKENIZE},
    {"table": "res_partner", "column": "zip", "strategy": STRATEGY_NULL},
    {"table": "res_partner", "column": "comment", "strategy": STRATEGY_NULL},
    {"table": "res_partner", "column": "vat", "strategy": STRATEGY_HASH_VAT},
    {"table": "res_partner", "column": "ssn", "strategy": STRATEGY_NULL},
    # res_users
    {"table": "res_users", "column": "login", "strategy": STRATEGY_PRESERVE_ADMIN_HASH_REST},
    {"table": "res_users", "column": "password", "strategy": STRATEGY_RESET_PASSWORD},
]

# Post-column structural actions (mail trap, crons, secrets, staging markers).
DEFAULT_STRUCTURAL_ACTIONS: list[dict[str, str]] = [
    {"action": "scrub_mail_message"},
    {"action": "scrub_mail_mail"},
    {"action": "disable_ir_mail_server"},
    {"action": "disable_fetchmail_server"},
    {"action": "disable_nonessential_crons"},
    {"action": "scrub_ir_config_parameter_secrets"},
    {"action": "scrub_auth_oauth_provider"},
    {"action": "scrub_payment_provider"},
    {"action": "scrub_iap_account"},
    {"action": "set_staging_markers"},
]

# Sensitive ir.config_parameter keys rewritten or blanked on staging.
SENSITIVE_CONFIG_KEYS: tuple[str, ...] = (
    "database.secret",
    "database.uuid",
    "google_gmail_client_id",
    "google_gmail_client_secret",
    "microsoft_outlook_client_id",
    "microsoft_outlook_client_secret",
    "mail.bounce.alias",
    "mail.catchall.alias",
    "iap.endpoint",
    "base_geolocalize.google_map_api_key",
    "google_maps_api_key",
    "webhook.secret",
    "api_key",
    "stripe.secret_key",
    "stripe.publishable_key",
)

# Attachment res_model values treated as static assets (never scrubbed).
ASSET_RES_MODELS: frozenset[str | None] = frozenset(
    {
        None,
        "",
        "ir.ui.view",
        "ir.ui.menu",
        "ir.module.module",
        "ir.asset",
        "theme.ir.attachment",
        "website.page",
        "web_editor.assets",
    }
)

ASSET_MIMETYPES: frozenset[str] = frozenset(
    {
        "text/css",
        "text/javascript",
        "application/javascript",
        "text/scss",
        "image/svg+xml",
        "font/woff",
        "font/woff2",
        "application/font-woff",
        "application/font-woff2",
    }
)


def merge_targets(
    extra_rules: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Return default column targets plus optional tenant extra_rules."""
    merged: list[dict[str, str]] = [dict(t) for t in DEFAULT_COLUMN_TARGETS]
    if not extra_rules:
        return merged
    for rule in extra_rules:
        table = str(rule.get("table", "")).strip()
        column = str(rule.get("column", "")).strip()
        strategy = str(rule.get("strategy", STRATEGY_TOKENIZE)).strip() or STRATEGY_TOKENIZE
        if not table or not column:
            continue
        # Replace an existing target for the same table.column, else append.
        replaced = False
        for existing in merged:
            if existing["table"] == table and existing["column"] == column:
                existing["strategy"] = strategy
                replaced = True
                break
        if not replaced:
            merged.append({"table": table, "column": column, "strategy": strategy})
    return merged


def load_extra_rules_from_mapping(mapping: dict[str, Any] | None) -> list[dict[str, Any]]:
    """
    Extract ``neutralize.extra_rules`` from a tenant.yaml-like mapping.

    Accepts either::

        staging:
          neutralize:
            extra_rules: [...]

    or a top-level ``neutralize.extra_rules`` block.
    """
    if not mapping:
        return []
    candidates: list[Any] = []
    neutralize = mapping.get("neutralize")
    if isinstance(neutralize, dict):
        candidates.append(neutralize.get("extra_rules"))
    spec = mapping.get("spec")
    if isinstance(spec, dict):
        staging = spec.get("staging")
        if isinstance(staging, dict):
            nested = staging.get("neutralize")
            if isinstance(nested, dict):
                candidates.append(nested.get("extra_rules"))
            # Also allow staging.extra_rules shorthand
            candidates.append(staging.get("extra_rules"))
        nested_neu = spec.get("neutralize")
        if isinstance(nested_neu, dict):
            candidates.append(nested_neu.get("extra_rules"))
    for item in candidates:
        if isinstance(item, list):
            return [r for r in item if isinstance(r, dict)]
    return []
