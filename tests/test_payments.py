"""Tests for pagliacci.payments (read-only StoredCredit wrapper)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.exceptions import PagliacciError
from pagliacci.models import StoredCredit
from pagliacci.payments import find_card, list_stored_credits, primary_card

_RAW_PRIMARY = {
    "ID": 5403781,
    "Type": "Visa",
    "LastFour": "4242",
    "Name": "Test Cardholder",
    "Expire": "12/2030",
    "Zip": "98040",
    "Primary": True,
    "Delivery": True,
    "Pickup": True,
    "Gift": False,
    "Buildings": [100001],
    "NeedsCCV": False,
}

_RAW_SECONDARY = {
    "ID": 5403999,
    "Type": "MasterCard",
    "LastFour": "1111",
    "Name": "Test Cardholder",
    "Expire": "01/2031",
    "Zip": "98040",
    "Primary": False,
    "Delivery": True,
    "Pickup": False,
    "Gift": False,
    "Buildings": [],
    "NeedsCCV": True,
}


def _client_returning(payload: Any, *, capture: dict[str, Any] | None = None) -> Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture["method"] = request.method
            capture["path"] = request.url.path
        return httpx.Response(200, json=payload)

    http = httpx.Client(
        base_url=DEFAULT_BASE_URL,
        transport=httpx.MockTransport(handler),
    )
    return Client(customer_id="1234567", auth_token="TEST-TOKEN", http=http)


def test_stored_credit_model_round_trip() -> None:
    c = StoredCredit.model_validate(_RAW_PRIMARY)
    assert c.ID == 5403781
    assert c.Type == "Visa"
    assert c.LastFour == "4242"
    assert c.Primary is True
    assert c.Buildings == [100001]
    assert c.NeedsCCV is False


def test_stored_credit_model_tolerates_minimal_record() -> None:
    c = StoredCredit.model_validate({"ID": 1})
    assert c.ID == 1
    assert c.Type == ""
    assert c.Buildings == []
    assert c.NeedsCCV is False


def test_list_stored_credits_hits_correct_path() -> None:
    captured: dict[str, Any] = {}
    client = _client_returning([_RAW_PRIMARY, _RAW_SECONDARY], capture=captured)
    result = list_stored_credits(client)
    assert captured["method"] == "GET"
    assert captured["path"] == "/api/StoredCredit"
    assert len(result) == 2
    assert all(isinstance(c, StoredCredit) for c in result)


def test_list_stored_credits_rejects_envelope() -> None:
    client = _client_returning({"oops": "not a list"})
    with pytest.raises(PagliacciError, match="expected list"):
        list_stored_credits(client)


def test_primary_card_returns_flagged_entry() -> None:
    cards = [
        StoredCredit.model_validate(_RAW_SECONDARY),
        StoredCredit.model_validate(_RAW_PRIMARY),
    ]
    p = primary_card(cards)
    assert p is not None
    assert p.ID == 5403781


def test_primary_card_returns_none_when_no_primary() -> None:
    cards = [StoredCredit.model_validate(_RAW_SECONDARY)]
    assert primary_card(cards) is None


def test_find_card_by_id() -> None:
    cards = [
        StoredCredit.model_validate(_RAW_PRIMARY),
        StoredCredit.model_validate(_RAW_SECONDARY),
    ]
    assert find_card(cards, 5403999).ID == 5403999  # type: ignore[union-attr]
    assert find_card(cards, 99999) is None
