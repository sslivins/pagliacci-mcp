"""Shared pytest fixtures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pagliacci.client import Client
from pagliacci.mcp import server

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _reset_mcp_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset module-level singletons before every test.

    Env vars are set BEFORE re-instantiating ``_Session`` because the rate-limit
    interval is computed in ``__init__``.
    """
    monkeypatch.setenv("PAGLIACCI_EMAIL", "test@example.com")
    monkeypatch.setenv("PAGLIACCI_PASSWORD", "password")
    monkeypatch.delenv("PAGLIACCI_STORE_ID", raising=False)
    monkeypatch.setenv("PAGLIACCI_RATE_LIMIT_HZ", "10000")
    # Default: skip store auto-detect so existing tests don't need to
    # mock /api/OrderList/1/50. Tests that exercise inference flip this
    # back to the real method.
    monkeypatch.setattr(
        server._Session,
        "_infer_store",
        lambda self, client: None,
    )
    server._session = server._Session()
    server._stores_cache = None
    server._buildings_cache = None
    server._payments_cache = None
    server._profile_cache = None


@pytest.fixture
def installed_client() -> Client:
    """A fully-formed Client wired into the session, bypassing login."""
    c = Client(customer_id="1234567", auth_token="TEST-TOKEN")
    server._session._client = c
    return c


@pytest.fixture
def cached_menu(menu_cache_raw: list[dict[str, Any]]) -> Any:
    """Pre-populate ``_session._menu`` so tools don't fetch /api/MenuCache."""
    from pagliacci.menu import Menu

    m = Menu.from_raw(menu_cache_raw)
    server._session._menu = m
    return m


@pytest.fixture(scope="session")
def menu_cache_raw() -> list[dict[str, Any]]:
    """Raw MenuCache JSON as returned by the upstream API (live snapshot)."""
    with (FIXTURES / "menu_cache.json").open(encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def stores_raw() -> Any:
    with (FIXTURES / "stores.json").open(encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def order_history_raw() -> list[dict[str, Any]]:
    """Raw /api/OrderList/1/10 response (live snapshot). Newest-first array."""
    with (FIXTURES / "order_history.json").open(encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def buildings_raw() -> list[dict[str, Any]]:
    """Raw /api/AddressName response (live snapshot). One Primary entry."""
    with (FIXTURES / "buildings.json").open(encoding="utf-8") as f:
        return json.load(f)
