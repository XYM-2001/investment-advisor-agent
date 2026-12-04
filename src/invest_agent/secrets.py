"""Environment-variable and OS keyring wrapper for sensitive tokens."""

from __future__ import annotations

import os
import re

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE_NAME = "invest_agent"


def _env_key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_").upper()


def set_secret(key: str, value: str) -> None:
    keyring.set_password(SERVICE_NAME, key, value)


def get_secret(key: str) -> str | None:
    """Check environment variable override first (for CI), then OS keyring."""
    env_val = os.environ.get(_env_key(key), "").strip()
    if env_val:
        return env_val
    try:
        return keyring.get_password(SERVICE_NAME, key)
    except KeyringError:
        return None


def delete_secret(key: str) -> None:
    try:
        keyring.delete_password(SERVICE_NAME, key)
    except (PasswordDeleteError, KeyringError):
        pass
