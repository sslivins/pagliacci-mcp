"""Tests for pagliacci.orders against the captured /api/OrderList fixture."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from pagliacci.client import Client
from pagliacci.exceptions import PagliacciError
from pagliacci.models import OrderHistoryItem, OrderHistoryLine, OrderHistorySide
from pagliacci.orders import DEFAULT_PAGE_SIZE, list_orders


# --- model parsing ------------------------------------------------------


def test_order_history_item_parses_canonical_record(
    order_history_raw: list[dict[str, Any]],
) -> None:
    items = [OrderHistoryItem.model_validate(o) for o in order_history_raw]
    assert len(items) == 10
    first = items[0]
    assert first.ID == 40000001
    assert first.OrderDate == "2026-05-01T17:00:00"
    assert first.Store == 381
    assert first.Delivery is True
    assert first.DelType == "CAR"
    assert first.StatusCode == "Completed"
    assert first.Price == pytest.approx(57.89)
    assert first.RewardPoints == 262
    assert first.Summary == ["1 Pizza", "1 Caesar"]
    assert first.Cloneable is True
    # Building info now typed (was ride-along in v0.3.x).
    assert first.Building == 100001
    assert first.BuildingName == "Most Recent"


def test_order_history_item_omits_building_for_carryout() -> None:
    """Carryout orders typically have no Building field at all."""
    minimal = {
        "ID": 1,
        "OrderDate": "2026-01-01T00:00:00",
        "Store": 381,
        "Delivery": False,
    }
    item = OrderHistoryItem.model_validate(minimal)
    assert item.Building is None
    assert item.BuildingName == ""


def test_order_history_line_half_and_half_pizza(
    order_history_raw: list[dict[str, Any]],
) -> None:
    first = OrderHistoryItem.model_validate(order_history_raw[0])
    line = first.Lines[0]
    assert isinstance(line, OrderHistoryLine)
    assert line.Cat == 1
    assert line.CatName == "Pizza"
    assert line.Size == 3
    assert line.SizeName == '17"'
    assert line.Qty == 1
    assert line.Price == pytest.approx(31.49)
    assert line.ExtPrice == pytest.approx(31.49)
    assert isinstance(line.Side1, OrderHistorySide)
    assert line.Side1.MenuItem == 6559
    assert line.Side1.Name == "Margherita"
    assert line.Side1.Toppings == []
    assert line.Side2 is not None
    assert line.Side2.MenuItem == 70
    assert line.Side2.Name == "Extra Pepperoni"


def test_order_history_line_single_side_uses_menu_item_neg_one(
    order_history_raw: list[dict[str, Any]],
) -> None:
    """Salads, calzones, etc. emit a stub Side2 with MenuItem == -1."""
    first = OrderHistoryItem.model_validate(order_history_raw[0])
    salad = first.Lines[1]
    assert salad.CatName == "Caesar Salad"
    assert salad.Side1.MenuItem == 6660
    assert salad.Side2 is not None
    assert salad.Side2.MenuItem == -1
    assert salad.Side2.Name == ""
    assert salad.Side2.Toppings == []


def test_order_history_item_tolerates_minimal_payload() -> None:
    """Lenient parsing — only the truly-required keys must be present."""
    minimal = {
        "ID": 1,
        "OrderDate": "2026-01-01T00:00:00",
        "Store": 381,
        "Side1": None,  # ignored at the item level
    }
    item = OrderHistoryItem.model_validate(minimal)
    assert item.ID == 1
    assert item.Store == 381
    assert item.Delivery is False
    assert item.Lines == []


# --- list_orders --------------------------------------------------------


def _client_returning(payload: Any, *, capture: dict[str, Any] | None = None) -> Client:
    """Build a Client whose http transport returns ``payload`` for any request."""

    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture["method"] = request.method
            capture["path"] = request.url.path
            capture["auth"] = request.headers.get("authorization")
            capture["version_num"] = request.headers.get("version-num")
        return httpx.Response(200, json=payload)

    http = httpx.Client(
        base_url="https://pag-api.azurewebsites.net",
        transport=httpx.MockTransport(handler),
    )
    return Client(customer_id="1234567", auth_token="TEST-TOKEN", http=http)


def test_list_orders_default_page_size_is_ten(
    order_history_raw: list[dict[str, Any]],
) -> None:
    captured: dict[str, Any] = {}
    client = _client_returning(order_history_raw, capture=captured)

    items = list_orders(client)

    assert DEFAULT_PAGE_SIZE == 10
    assert len(items) == 10
    assert all(isinstance(o, OrderHistoryItem) for o in items)
    assert captured["method"] == "GET"
    assert captured["path"] == "/api/OrderList/1/10"
    # Authenticated endpoint — must carry the PagliacciAuth header.
    assert captured["auth"] is not None and captured["auth"].startswith("PagliacciAuth ")
    assert captured["version_num"] == "1.3"


def test_list_orders_passes_page_and_page_size(
    order_history_raw: list[dict[str, Any]],
) -> None:
    captured: dict[str, Any] = {}
    client = _client_returning(order_history_raw, capture=captured)

    list_orders(client, page=3, page_size=25)
    assert captured["path"] == "/api/OrderList/3/25"


def test_list_orders_empty_response_signals_end_of_pagination() -> None:
    client = _client_returning([])
    assert list_orders(client, page=99) == []


def test_list_orders_rejects_invalid_pagination() -> None:
    client = _client_returning([])
    with pytest.raises(ValueError, match="page must be >= 1"):
        list_orders(client, page=0)
    with pytest.raises(ValueError, match="page_size must be >= 1"):
        list_orders(client, page_size=0)


def test_list_orders_rejects_non_array_response() -> None:
    client = _client_returning({"oops": "envelope"})
    with pytest.raises(PagliacciError, match="expected list"):
        list_orders(client)
