"""Credential lookup for the MCP server.

Two sources, in priority order:

1. Environment variable (e.g. ``PAGLIACCI_EMAIL``). This is the path used
   on headless boxes — Raspberry Pi, containers, anywhere systemd or
   docker can inject env vars. Always wins when set.

2. ``keyring`` (OS-native secret store). On Windows this is Credential
   Manager, on macOS the Keychain, on a Linux desktop the Secret
   Service via D-Bus. On a headless Linux box ``keyring`` typically has
   no usable backend; that's fine, fall through and return ``None``.

The keyring import is lazy so the library stays usable in environments
where the ``keyring`` extra isn't installed.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger("pagliacci.mcp.credentials")

SERVICE = "pagliacci-mcp"


def get_credential(name: str, *, env_var: str) -> str | None:
    """Return a credential value, or ``None`` if neither source has it.

    ``name`` is the keyring "username" (e.g. ``"email"``,
    ``"password"``). ``env_var`` is the environment variable name to
    check first (e.g. ``"PAGLIACCI_EMAIL"``).
    """
    raw = os.environ.get(env_var)
    if raw:
        return raw

    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError:
        log.debug("keyring not installed; skipping for %s", name)
        return None

    try:
        value = keyring.get_password(SERVICE, name)
    except Exception as e:  # noqa: BLE001 - keyring backends raise a zoo of errors
        log.debug("keyring lookup for %s failed: %s", name, e)
        return None

    return value or None
