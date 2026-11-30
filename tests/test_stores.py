"""Tests for pagliacci.stores against the captured /api/Store fixture."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from pagliacci.client import Client
from pagliacci.models import Store
from pagliacci.stores import find_stores, list_stores


# --- Store model --------------------------------------------------------


def test_store_model_parses_canonical_record(stores_raw: list[dict[str, Any]]) -> None:
    raw = next(s for s in stores_raw if s["ID"] == 381)
    store = Store.model_validate(raw)
    assert store.ID == 381
    assert store.Name == "Mercer Island"
    assert store.City == "Mercer Island"
    assert store.State == "WA"
    assert store.Zip == "98040"
    assert store.GPS is not None
    assert store.GPS.Latitude == pytest.approx(47.567, abs=0.5)
    assert store.GPS.Longitude == pytest.approx(-122.235, abs=0.5)
    # Ride-along fields tolerated.
    assert "Hours" in store.model_extra  # type: ignore[operator]


def test_store_model_tolerates_missing_optional_fields() -> None:
    minimal = {"ID": 1, "Name": "Stub", "Address": "x", "City": "x", "State": "WA", "Zip": "00000"}
    store = Store.model_validate(minimal)
    assert store.ID == 1
    assert store.GPS is None
    assert store.Delivery is None


# --- list_stores --------------------------------------------------------


def test_list_stores_no_client_uses_one_shot(monkeypatch: pytest.MonkeyPatch, stores_raw: list[dict[str, Any]]) -> None:
    """Without a Client, list_stores uses a bare httpx call to /api/Store."""

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["version_num"] = request.headers.get("version-num")
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=stores_raw)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "pagliacci.stores._build_oneshot_http",
        lambda **_: httpx.Client(
            transport=transport, base_url="https://pag-api.azurewebsites.net"
        ),
    )

    stores = list_stores()
    assert len(stores) == 24
    assert all(isinstance(s, Store) for s in stores)
    assert captured["method"] == "GET"
    assert captured["url"].endswith("/api/Store")
    assert captured["version_num"] == "1.3"
    # Anonymous endpoint — no auth header should leak from a bare call.
    assert captured["auth"] is None


def test_list_stores_with_client_reuses_request(stores_raw: list[dict[str, Any]]) -> None:
    """When a Client is supplied, list_stores routes through Client.request()."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/Store"
        return httpx.Response(200, json=stores_raw)

    http = httpx.Client(
        base_url="https://pag-api.azurewebsites.net",
        transport=httpx.MockTransport(handler),
    )
    client = Client(customer_id="0", auth_token="t", http=http)
    stores = list_stores(client=client)
    assert len(stores) == 24
    assert {s.ID for s in stores} >= {381}


# --- find_stores --------------------------------------------------------


@pytest.fixture(scope="module")
def parsed_stores(stores_raw: list[dict[str, Any]]) -> list[Store]:
    return [Store.model_validate(s) for s in stores_raw]


def test_find_stores_by_zip(parsed_stores: list[Store]) -> None:
    hits = find_stores(parsed_stores, zip_code="98040")
    assert len(hits) == 1
    assert hits[0].ID == 381


def test_find_stores_by_city_case_insensitive(parsed_stores: list[Store]) -> None:
    hits = find_stores(parsed_stores, city="seattle")
    assert len(hits) > 1
    assert all(s.City.casefold() == "seattle" for s in hits)


def test_find_stores_by_name_substring(parsed_stores: list[Store]) -> None:
    hits = find_stores(parsed_stores, name="ballard")
    assert hits, "expected at least one Ballard store"
    assert all("ballard" in s.Name.casefold() for s in hits)


def test_find_stores_combined_filters(parsed_stores: list[Store]) -> None:
    hits = find_stores(parsed_stores, city="Seattle", name="ballard")
    assert hits
    assert all(s.City == "Seattle" for s in hits)


def test_find_stores_no_filters_returns_all(parsed_stores: list[Store]) -> None:
    assert find_stores(parsed_stores) == parsed_stores


def test_find_stores_no_match_returns_empty(parsed_stores: list[Store]) -> None:
    assert find_stores(parsed_stores, zip_code="00000") == []
