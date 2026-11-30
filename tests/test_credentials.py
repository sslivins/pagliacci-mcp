"""Tests for ``pagliacci.mcp.credentials.get_credential``."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from pagliacci.mcp import credentials


def test_env_wins_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAGLIACCI_EMAIL", "from-env@example.com")

    # Even if keyring would return something else, env wins.
    fake = SimpleNamespace(get_password=lambda svc, name: "from-keyring")
    monkeypatch.setitem(sys.modules, "keyring", fake)

    assert credentials.get_credential("email", env_var="PAGLIACCI_EMAIL") == "from-env@example.com"


def test_keyring_fills_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAGLIACCI_EMAIL", raising=False)

    captured: dict[str, str] = {}

    def get_password(service: str, name: str) -> str:
        captured["service"] = service
        captured["name"] = name
        return "from-keyring@example.com"

    fake = SimpleNamespace(get_password=get_password)
    monkeypatch.setitem(sys.modules, "keyring", fake)

    assert credentials.get_credential("email", env_var="PAGLIACCI_EMAIL") == "from-keyring@example.com"
    assert captured == {"service": "pagliacci-mcp", "name": "email"}


def test_returns_none_when_both_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAGLIACCI_EMAIL", raising=False)

    fake = SimpleNamespace(get_password=lambda svc, name: None)
    monkeypatch.setitem(sys.modules, "keyring", fake)

    assert credentials.get_credential("email", env_var="PAGLIACCI_EMAIL") is None


def test_empty_string_from_keyring_treated_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAGLIACCI_EMAIL", raising=False)

    fake = SimpleNamespace(get_password=lambda svc, name: "")
    monkeypatch.setitem(sys.modules, "keyring", fake)

    assert credentials.get_credential("email", env_var="PAGLIACCI_EMAIL") is None


def test_keyring_import_error_falls_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """If ``keyring`` isn't installed we must not crash — return None."""
    monkeypatch.delenv("PAGLIACCI_EMAIL", raising=False)
    # Force the lazy import to fail.
    monkeypatch.setitem(sys.modules, "keyring", None)

    assert credentials.get_credential("email", env_var="PAGLIACCI_EMAIL") is None


def test_keyring_backend_exception_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real keyring backends raise a zoo of exceptions on headless boxes."""
    monkeypatch.delenv("PAGLIACCI_EMAIL", raising=False)

    class Boom(Exception):
        pass

    def explode(svc: str, name: str) -> str:
        raise Boom("no D-Bus session")

    fake = SimpleNamespace(get_password=explode)
    monkeypatch.setitem(sys.modules, "keyring", fake)

    assert credentials.get_credential("email", env_var="PAGLIACCI_EMAIL") is None
