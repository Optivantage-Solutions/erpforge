# SPDX-License-Identifier: Apache-2.0
"""Shared exception types for the erpforge control plane."""

from __future__ import annotations


class ErpforgeError(Exception):
    """Base error for CLI and MCP surfaces."""

    exit_code = 1


class GuardrailViolation(ErpforgeError):
    """Raised when agent_guardrails refuse an action."""

    exit_code = 2


class ValidationError(ErpforgeError):
    """Raised when tenant.yaml fails schema or HIPAA invariants."""

    exit_code = 3


class ConfigError(ErpforgeError):
    """Raised when configuration or inputs are missing/invalid."""

    exit_code = 4
