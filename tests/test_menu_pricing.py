"""Tests for pagliacci.menu and pagliacci.pricing — mocked HTTP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytest_httpx import HTTPXMock

from pagliacci import menu as menu_mod
from pagliacci import pricing
from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.exceptions import PagliacciError
from pagliacci.models import OrderLine, Side

FIXTURES = Path(__file__).parent / "fixtures"


def test_get_menu_parses_live_shape(httpx_mock: HTTPXMock) -> None:
    raw = json.loads((FIXTURES / "menu_cache.json").read_text(encoding="utf-8"))
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/MenuCache/381", json=raw
    )
    with Client(customer_id=1, auth_token="T") as c:
        menu = menu_mod.get_menu(c)
    assert len(menu.Categories) == len(raw)
    cat = menu.find_category_by_name("Calzone")
    assert cat is not None and cat.ID == 46


def test_get_category_by_name_and_id() -> None:
    raw = json.loads((FIXTURES / "menu_cache.json").read_text(encoding="utf-8"))
    from pagliacci.models import Menu

    menu = Menu.from_raw(raw)
    by_id = menu_mod.get_category(menu, 46)
    by_name = menu_mod.get_category(menu, "calzone")
    assert by_id.ID == by_name.ID == 46


def test_get_category_missing_raises() -> None:
    from pagliacci.models import Menu

    menu = Menu.from_raw([])
    with pytest.raises(PagliacciError):
        menu_mod.get_category(menu, "nonexistent")


def test_get_item_searches_all_categories() -> None:
    raw = json.loads((FIXTURES / "menu_cache.json").read_text(encoding="utf-8"))
    from pagliacci.models import Menu

    menu = Menu.from_raw(raw)
    item = menu_mod.get_item(menu, 3303)
    assert item.Name == "Calzone"


def test_get_item_missing_raises() -> None:
    from pagliacci.models import Menu

    menu = Menu.from_raw([])
    with pytest.raises(PagliacciError):
        menu_mod.get_item(menu, 99999)


# --- pricing -------------------------------------------------------------


def test_price_order_carryout_defaults_building_to_store(
    httpx_mock: HTTPXMock,
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 16.45, "SubTotal": 14.0, "Tax": 1.45},
    )
    line = OrderLine(Cat=46, Size=48, Side1=Side(MenuItem=3303))
    with Client(customer_id=1, auth_token="T", store_id=381) as c:
        result = pricing.price_order(c, [line])

    assert result.Total == 16.45
    sent = json.loads(httpx_mock.get_request().content)
    assert sent["Building"] == 381
    assert sent["Delivery"] is False
    # Carryout quotes without Store are refused: "A valid store location is needed".
    assert sent["Store"] == 381
    assert sent["DelType"] == "PICK"
    assert sent["Lines"][0]["Cat"] == 46


def test_price_order_delivery_requires_building_id() -> None:
    with Client(customer_id=1, auth_token="T") as c, pytest.raises(ValueError):
        pricing.price_order(
            c, [OrderLine(Cat=46, Size=48, Side1=Side(MenuItem=3303))], delivery=True
        )


def test_price_order_sends_known_good_payload(httpx_mock: HTTPXMock) -> None:
    """Mirrors the request body that returned 200 OK in Phase 0."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 23.16},
    )
    line = OrderLine(
        Cat=46,
        Size=48,
        Side1=Side(MenuItem=3303, Toppings=[320, 290, -293]),
        Modifiers=[1609],
    )
    with Client(customer_id=1, auth_token="T") as c:
        pricing.price_order(c, [line], delivery=True, building=100001)

    sent = json.loads(httpx_mock.get_request().content)
    assert sent["Lines"][0]["Side1"]["Toppings"] == [320, 290, -293]
    assert sent["Lines"][0]["Modifiers"] == [1609]
    assert sent["Building"] == 100001
    assert sent["Delivery"] is True


def test_price_order_omits_side2_when_none(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice", json={"Total": 1.0}
    )
    with Client(customer_id=1, auth_token="T") as c:
        pricing.price_order(
            c, [OrderLine(Cat=46, Size=48, Side1=Side(MenuItem=3303))]
        )
    sent = json.loads(httpx_mock.get_request().content)
    assert "Side2" not in sent["Lines"][0]
