"""Tests for pagliacci.customer (read-only customer profile wrapper)."""

from __future__ import annotations

from typing import Any

import httpx

from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.customer import get_customer_profile
from pagliacci.models import CustomerProfile

_RAW_PROFILE = {
    "ID": 1234567,
    "Phone": "(206) 555-0100",
    "Email": "test@example.com",
    "Name": "Test Customer",
    "Condiment": "CP",
    "LastMethod": "DELIVERY",
    "LastBuilding": 100001,
    "LastTempBuilding": -1,
    "LastPickupStore": 381,
    "LastPickupStore2": -1,
    "PreferredBuilding": -1,
    "PreferredStore": -1,
    "OrderCount": 262,
}


def test_get_customer_profile_uses_client_id() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["method"] = request.method
        return httpx.Response(200, json=_RAW_PROFILE)

    http = httpx.Client(
        base_url=DEFAULT_BASE_URL,
        transport=httpx.MockTransport(handler),
    )
    client = Client(customer_id="1234567", auth_token="TEST-TOKEN", http=http)

    profile = get_customer_profile(client)

    assert isinstance(profile, CustomerProfile)
    assert captured["method"] == "GET"
    assert captured["path"] == "/api/Customer/1234567"
    assert profile.Phone == "(206) 555-0100"
    assert profile.OrderCount == 262
    assert profile.LastMethod == "DELIVERY"


def test_customer_profile_tolerates_minimal_record() -> None:
    p = CustomerProfile.model_validate({"ID": 1})
    assert p.ID == 1
    assert p.Phone == ""
    assert p.OrderCount == 0
    assert p.PreferredBuilding == -1
