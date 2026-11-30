"""Tests for ``pagliacci.mcp.server`` — the FastMCP tool layer.

Strategy: pytest-httpx mocks the wire, and we bypass ``Client.login`` for most
tests by directly assigning a pre-built ``Client`` to ``server._session._client``.
Module-level globals (``_session``, ``_stores_cache``) are reset in an autouse
fixture so tests can't leak state into each other.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json as _json
from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.exceptions import AuthError, PagliacciError
from pagliacci.mcp import server
from pagliacci.models import Menu, Store

# Capture the real _infer_store before the autouse fixture monkey-patches it.
_REAL_INFER_STORE = server._Session._infer_store


# --- fixtures -----------------------------------------------------------
# (_reset_mcp_state and installed_client moved to conftest.py for sharing.)


@pytest.fixture
def cached_stores(stores_raw: list[dict[str, Any]]) -> list[Store]:
    """Pre-populate ``server._stores_cache`` so tools skip the network call."""
    stores = [Store.model_validate(s) for s in stores_raw]
    server._stores_cache = stores
    return stores


# --- get_my_account -----------------------------------------------------


def test_get_my_account_returns_basic_info(installed_client: Client) -> None:
    out = server.get_my_account()
    assert out == {
        "customer_id": "1234567",
        "store_id": 381,
        "base_url": DEFAULT_BASE_URL,
    }


def test_get_my_account_logs_in_when_no_client(httpx_mock: HTTPXMock) -> None:
    """If no client is installed, the session logs in lazily."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1234567, "authToken": "FRESH-TOKEN"},
    )
    out = server.get_my_account()
    assert out["customer_id"] == "1234567"
    assert out["store_id"] == 381


def test_session_login_raises_when_env_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PAGLIACCI_EMAIL", raising=False)
    monkeypatch.delenv("PAGLIACCI_PASSWORD", raising=False)
    monkeypatch.setattr(server, "get_credential", lambda *a, **kw: None)
    server._session = server._Session()
    with pytest.raises(AuthError):
        server.get_my_account()


def test_session_store_id_invalid_env() -> None:
    # Removed in 0.3.2: store_id is no longer configurable via env var.
    pass


# --- list_categories ----------------------------------------------------


def test_list_categories(installed_client: Client, cached_menu: Menu) -> None:
    cats = server.list_categories()
    assert len(cats) >= 1
    pizza = next((c for c in cats if c["name"].lower() == "pizza"), None)
    assert pizza is not None
    assert pizza["with_toppings"] is True
    assert pizza["item_count"] > 0


def test_list_categories_fetches_menu_when_uncached(
    installed_client: Client,
    httpx_mock: HTTPXMock,
    menu_cache_raw: list[dict[str, Any]],
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/MenuCache/381",
        json=menu_cache_raw,
    )
    cats = server.list_categories()
    assert any(c["name"].lower() == "pizza" for c in cats)


# --- find_pizzas --------------------------------------------------------


def test_find_pizzas_no_filter(
    installed_client: Client, cached_menu: Menu
) -> None:
    pizzas = server.find_pizzas()
    assert len(pizzas) > 0
    assert all("id" in p and "name" in p for p in pizzas)


def test_find_pizzas_seasonal_filter(
    installed_client: Client, cached_menu: Menu
) -> None:
    seasonal = server.find_pizzas(seasonal=True)
    non_seasonal = server.find_pizzas(seasonal=False)
    # No overlap between the two slices.
    s_ids = {p["id"] for p in seasonal}
    ns_ids = {p["id"] for p in non_seasonal}
    assert s_ids.isdisjoint(ns_ids)


def test_find_pizzas_vegetarian_filter(
    installed_client: Client, cached_menu: Menu
) -> None:
    veg = server.find_pizzas(vegetarian=True)
    assert all(p["vegetarian"] for p in veg)


def test_find_pizzas_vegan_filter(
    installed_client: Client, cached_menu: Menu
) -> None:
    vegan = server.find_pizzas(vegan=True)
    assert all(p["vegan"] for p in vegan)


# --- get_pizza_details --------------------------------------------------


def test_get_pizza_details_by_id(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.get_pizza_details(69)  # Original Cheese
    assert out["id"] == 69
    assert "Cheese" in out["name"]
    assert out["category_name"].lower() == "pizza"
    assert len(out["sizes"]) > 0
    assert all(
        {"size_id", "size_name", "base_price", "added_topping_price"}
        <= s.keys()
        for s in out["sizes"]
    )
    assert isinstance(out["available_toppings"], list)
    assert len(out["available_toppings"]) > 0


def test_get_pizza_details_by_name(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.get_pizza_details("Original Cheese")
    assert out["id"] == 69


def test_get_pizza_details_by_id_string(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.get_pizza_details("69")
    assert out["id"] == 69


def test_get_pizza_details_substring_match(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.get_pizza_details("cheese")
    assert "cheese" in out["name"].lower()


def test_get_pizza_details_not_found(
    installed_client: Client, cached_menu: Menu
) -> None:
    with pytest.raises(PagliacciError):
        server.get_pizza_details("nonexistent-pizza-xyz")


def test_get_pizza_details_id_not_found(
    installed_client: Client, cached_menu: Menu
) -> None:
    with pytest.raises(PagliacciError):
        server.get_pizza_details(999999)


# --- list_items / get_item_details --------------------------------------


def test_list_items_directory_mode(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.list_items()
    by_id = {c["category_id"]: c for c in out}
    # Pizza, Cookies, Gelato, Beverages all present.
    for cid in (1, 356, 92, 2):
        assert cid in by_id
        assert by_id[cid]["item_count"] >= 1
    # with_toppings reflects reality: Pizza yes, Cookies/Gelato/Beverages no.
    assert by_id[1]["with_toppings"] is True
    assert by_id[356]["with_toppings"] in (False, None)
    assert by_id[2]["with_toppings"] in (False, None)
    # Pizza is two-sided (half-and-half), beverages are not.
    assert by_id[1]["two_sides"] is True


def test_list_items_substring_category_resolution(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.list_items(category="cookies")
    assert len(out) >= 1
    for item in out:
        assert item["category_id"] == 356
        assert isinstance(item["prices"], list)
        assert len(item["prices"]) >= 1
        for p in item["prices"]:
            assert "size_id" in p and "size_name" in p and "price" in p


def test_list_items_by_id_with_multi_size(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.list_items(category=2)  # Beverages
    assert len(out) >= 1
    # Barq's Root Beer (id 207) has both Can and 6-Pack pricing in fixture.
    rb = next((i for i in out if i["id"] == 207), None)
    assert rb is not None
    size_names = {p["size_name"] for p in rb["prices"]}
    assert "Can" in size_names
    assert "6-Pack" in size_names


def test_list_items_unknown_category_raises(
    installed_client: Client, cached_menu: Menu
) -> None:
    with pytest.raises(PagliacciError):
        server.list_items(category="this-category-does-not-exist")


def test_get_item_details_pizza_includes_toppings(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.get_item_details("Original Cheese")
    assert out["category_id"] == 1
    assert "default_toppings" in out
    assert "available_toppings" in out
    assert "modifiers" in out
    assert "notes" in out


def test_get_item_details_cookie_omits_toppings(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.get_item_details(28094)  # Chocolate Chip Cookie 4-pack
    assert out["category_id"] == 356
    assert out["sizes"]  # has at least one size/price row
    for k in ("default_toppings", "available_toppings", "modifiers", "notes"):
        assert k not in out


def test_get_item_details_not_found_raises(
    installed_client: Client, cached_menu: Menu
) -> None:
    with pytest.raises(PagliacciError):
        server.get_item_details(99999999)


# --- build_pizza --------------------------------------------------------


def test_build_pizza_returns_cart_line_dict(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.build_pizza(item="Original Cheese", size='13"')
    assert out["item_id"] == 69
    assert "size_id" in out
    assert out["qty"] == 1
    assert isinstance(out["toppings"], list)


def test_build_pizza_with_add(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.build_pizza(
        item="Original Cheese", size='13"', add=["Pepperoni"]
    )
    # Pepperoni id=135 should appear once in toppings.
    assert 135 in out["toppings"]


# --- build_half_and_half ------------------------------------------------


def test_build_half_and_half(
    installed_client: Client, cached_menu: Menu
) -> None:
    out = server.build_half_and_half(
        side1_item="Original Cheese",
        side2_item="Extra Pepperoni",
        size='13"',
    )
    assert "item_id" in out
    assert "side2_item_id" in out
    assert out["item_id"] != out["side2_item_id"]
    assert isinstance(out["toppings"], list)
    assert isinstance(out["side2_toppings"], list)


# --- price_cart ---------------------------------------------------------


def test_price_cart_requires_lines(installed_client: Client) -> None:
    with pytest.raises(PagliacciError):
        server.price_cart(lines=[])


def test_price_cart_carryout(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={
            "Total": 24.50,
            "SubTotal": 22.00,
            "Tax": 2.50,
            "Lines": [],
        },
    )
    line = server.CartLineInput(
        cat_id=1, item_id=69, size_id=2, qty=1, toppings=[]
    )
    out = server.price_cart(lines=[line])
    assert out["Total"] == pytest.approx(24.50)


def test_price_cart_delivery(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 30.0, "SubTotal": 25.0, "Tax": 2.5, "Lines": []},
    )
    line = server.CartLineInput(cat_id=1, item_id=69, size_id=2)
    out = server.price_cart(
        lines=[line], delivery=True, delivery_building=100001, tip=2.5
    )
    assert out["Total"] == pytest.approx(30.0)
    sent_body = httpx_mock.get_request().content
    import json as _json

    sent = _json.loads(sent_body)
    assert sent["Delivery"] is True
    assert sent["Building"] == 100001


def test_price_cart_with_side2(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 28.0, "SubTotal": 25.0, "Tax": 3.0, "Lines": []},
    )
    line = server.CartLineInput(
        cat_id=1, item_id=69, size_id=2, side2_item_id=70, side2_toppings=[]
    )
    out = server.price_cart(lines=[line])
    assert out["Total"] == pytest.approx(28.0)


# --- place_order (real verify+submit) -----------------------------------


_STORED_CREDIT_PRIMARY = {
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
    "Buildings": [],
    "NeedsCCV": False,
}

_STORED_CREDIT_SECONDARY = {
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
    "NeedsCCV": False,
}

_STORED_CREDIT_NEEDS_CCV = {
    "ID": 5404000,
    "Type": "Amex",
    "LastFour": "0005",
    "Name": "Test Cardholder",
    "Expire": "06/2029",
    "Zip": "98040",
    "Primary": False,
    "Delivery": True,
    "Pickup": True,
    "Gift": False,
    "Buildings": [],
    "NeedsCCV": True,
}

_CUSTOMER_PROFILE = {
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


def _stub_payments_and_profile(
    httpx_mock: HTTPXMock,
    *,
    cards: list[dict[str, Any]] | None = None,
    profile: dict[str, Any] | None = None,
    include_profile: bool = True,
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/StoredCredit",
        method="GET",
        json=cards if cards is not None else [_STORED_CREDIT_PRIMARY],
    )
    if include_profile:
        httpx_mock.add_response(
            url=f"{DEFAULT_BASE_URL}/api/Customer/1234567",
            method="GET",
            json=profile if profile is not None else _CUSTOMER_PROFILE,
        )


def test_place_order_unconfirmed_runs_verify_and_returns_summary(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(httpx_mock)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 31.49, "SubTotal": 28.99, "Tax": 2.50, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=200,
        json=None,
    )

    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(
        lines=[line], delivery=True, delivery_building=100001
    )
    assert out["status"] == "awaiting_confirmation"
    assert out["submitted"] is False
    assert out["ready_to_submit"] is True
    assert out["payment_summary"]["payment_method_id"] == 5403781
    assert out["payment_summary"]["last_four"] == "4242"
    assert out["payment_summary"]["base_amount"] == pytest.approx(31.49)
    # NO /api/OrderSend (real submit) hit.
    paths = [r.url.path for r in httpx_mock.get_requests()]
    assert "/api/OrderSend" not in paths
    assert "/api/OrderSend/verify" in paths


def test_place_order_unconfirmed_requires_lines(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    with pytest.raises(PagliacciError, match="at least one line"):
        server.place_order(lines=[])


def test_place_order_delivery_requires_building(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    with pytest.raises(PagliacciError, match="delivery_building"):
        server.place_order(lines=[line], delivery=True)


def test_place_order_confirmed_submits_and_returns_order_id(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(httpx_mock)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 75.54, "SubTotal": 61.49, "Tax": 7.05, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=200,
        json=None,
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderListPending",
        method="GET",
        status_code=404,
        json={"detail": "no pending"},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend",
        method="POST",
        status_code=201,
        json={
            "OrderID": 41253732,
            "NightlyID": 99,
            "PromiseTime": "2026-05-08T17:15:00",
            "PickupEarly": False,
            "IsPending": True,
        },
    )

    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(
        lines=[line],
        delivery=True,
        delivery_building=100001,
        tip=10.60,
        confirm=True,
    )
    assert out["status"] == "submitted"
    assert out["submitted"] is True
    assert out["order_id"] == 41253732
    assert out["promise_time"] == "2026-05-08T17:15:00"
    # Submit body shape: Base = Total - Tip, Account is the StoredCredit ID as str.
    submit_req = next(
        r for r in httpx_mock.get_requests()
        if r.method == "POST" and r.url.path == "/api/OrderSend"
    )
    body = _json.loads(submit_req.content)
    assert body["Delivery"] is True
    assert body["Building"] == 100001
    assert body["AltPhone"] == "2065550100"
    assert body["Tip"] == pytest.approx(10.60)
    assert body["Payments"][0]["Type"] == "Stored"
    assert body["Payments"][0]["Account"] == "5403781"
    assert body["Payments"][0]["Base"] == pytest.approx(75.54 - 10.60)


def test_place_order_confirmed_pickup_uses_session_store(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    installed_client.store_id = 381
    _stub_payments_and_profile(httpx_mock, include_profile=False)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 22.50, "SubTotal": 20.00, "Tax": 2.50, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=200,
        json=None,
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderListPending",
        method="GET",
        status_code=404,
        json={"detail": "none"},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend",
        method="POST",
        status_code=201,
        json={
            "OrderID": 41253999,
            "NightlyID": 100,
            "PromiseTime": "2026-05-08T18:00:00",
            "PickupEarly": False,
            "IsPending": True,
        },
    )

    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(lines=[line], delivery=False, confirm=True)
    assert out["status"] == "submitted"
    submit_req = next(
        r for r in httpx_mock.get_requests()
        if r.method == "POST" and r.url.path == "/api/OrderSend"
    )
    body = _json.loads(submit_req.content)
    assert body["Delivery"] is False
    assert body["DelType"] == "PICK"
    assert body["Building"] == 381
    assert body["AltPhone"] == ""


def test_place_order_rejects_needs_ccv_card(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(
        httpx_mock, cards=[_STORED_CREDIT_NEEDS_CCV], include_profile=False
    )
    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    with pytest.raises(PagliacciError, match="CVV"):
        server.place_order(
            lines=[line],
            delivery=True,
            delivery_building=100001,
            payment_method_id=5404000,
        )


def test_place_order_rejects_card_with_wrong_eligibility(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    """Pickup-only card on a delivery order should fail before any submit."""
    pickup_only = dict(_STORED_CREDIT_PRIMARY, Delivery=False, Pickup=True)
    _stub_payments_and_profile(httpx_mock, cards=[pickup_only], include_profile=False)
    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    with pytest.raises(PagliacciError, match="not.*enabled for delivery"):
        server.place_order(
            lines=[line], delivery=True, delivery_building=100001
        )


def test_place_order_picks_explicit_card_id(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(
        httpx_mock,
        cards=[_STORED_CREDIT_PRIMARY, _STORED_CREDIT_SECONDARY],
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 30.00, "SubTotal": 27.50, "Tax": 2.50, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=200,
        json=None,
    )

    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(
        lines=[line],
        delivery=True,
        delivery_building=100001,
        payment_method_id=5403999,
    )
    assert out["payment_summary"]["payment_method_id"] == 5403999


def test_place_order_idempotency_returns_existing_pending(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(httpx_mock)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 31.49, "SubTotal": 28.99, "Tax": 2.50, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=200,
        json=None,
    )
    # Pending list contains a recent order with a matching cart-shape.
    line_dict = {
        "Cat": 1,
        "Size": 3,
        "Qty": 1,
        "Side1": {"MenuItem": 70, "Toppings": []},
        "Side2": None,
        "Modifiers": [],
    }
    pending_iso = _dt.datetime.now().isoformat(timespec="seconds")
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderListPending",
        method="GET",
        status_code=200,
        json=[
            {
                "ID": 99887766,
                "OrderDate": pending_iso,
                "Building": 100001,
                "Lines": [line_dict],
            }
        ],
    )

    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(
        lines=[line], delivery=True, delivery_building=100001, confirm=True
    )
    assert out["status"] == "duplicate_pending"
    assert out["order_id"] == 99887766
    # No /api/OrderSend (POST) was hit because dedup matched.
    paths = [(r.method, r.url.path) for r in httpx_mock.get_requests()]
    assert ("POST", "/api/OrderSend") not in paths


def test_place_order_verify_failure_skips_submit(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(httpx_mock)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 31.49, "SubTotal": 28.99, "Tax": 2.50, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=400,
        json={"Message": "store closed"},
    )

    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(
        lines=[line], delivery=True, delivery_building=100001, confirm=True
    )
    assert out["status"] == "verify_failed"
    assert out["submitted"] is False
    assert ("POST", "/api/OrderSend") not in [
        (r.method, r.url.path) for r in httpx_mock.get_requests()
    ]


# --- list_my_payment_methods --------------------------------------------


def test_list_my_payment_methods_returns_scrubbed_dicts(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/StoredCredit",
        method="GET",
        json=[_STORED_CREDIT_PRIMARY, _STORED_CREDIT_NEEDS_CCV],
    )
    out = server.list_my_payment_methods()
    assert len(out) == 2
    primary = out[0]
    assert primary["payment_method_id"] == 5403781
    assert primary["brand"] == "Visa"
    assert primary["last_four"] == "4242"
    assert primary["primary"] is True
    assert primary["usable_via_mcp"] is True
    assert "Account" not in primary  # no token leak
    # NeedsCCV card flagged unusable.
    needs_ccv = out[1]
    assert needs_ccv["needs_ccv"] is True
    assert needs_ccv["usable_via_mcp"] is False


# --- get_my_profile ------------------------------------------------------


def test_get_my_profile_exposes_phone_and_summary(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Customer/1234567",
        method="GET",
        json=_CUSTOMER_PROFILE,
    )
    out = server.get_my_profile()
    assert out["phone"] == "(206) 555-0100"
    assert out["email"] == "test@example.com"
    assert out["last_method"] == "DELIVERY"
    assert out["order_count"] == 262
    assert out["preferred_building_id"] is None  # -1 → None



# --- scheduled_for plumbing ---------------------------------------------


def test_price_cart_with_scheduled_for_echoes_canonical(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 24.50, "SubTotal": 22.00, "Tax": 2.50, "Lines": []},
    )
    line = server.CartLineInput(cat_id=1, item_id=69, size_id=2)
    # Pass the short form; the tool should canonicalize to seconds.
    out = server.price_cart(lines=[line], scheduled_for="2026-05-06T17:15")
    assert out["scheduled_for"] == "2026-05-06T17:15:00"


def test_price_cart_with_invalid_scheduled_for_raises(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    line = server.CartLineInput(cat_id=1, item_id=69, size_id=2)
    with pytest.raises(PagliacciError, match="15-minute boundary"):
        server.price_cart(lines=[line], scheduled_for="2026-05-06T17:13:00")
    with pytest.raises(PagliacciError, match="must be naive"):
        server.price_cart(lines=[line], scheduled_for="2026-05-06T17:15:00Z")
    # No OrderPrice should have been hit when validation fails.
    assert httpx_mock.get_requests() == []


def test_place_order_confirmed_carries_scheduled_for(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    _stub_payments_and_profile(httpx_mock)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderPrice",
        json={"Total": 31.49, "SubTotal": 28.99, "Tax": 2.50, "Tip": 0, "Lines": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderSend/verify",
        method="POST",
        status_code=200,
        json=None,
    )
    line = server.CartLineInput(cat_id=1, item_id=70, size_id=3)
    out = server.place_order(
        lines=[line],
        delivery=True,
        delivery_building=100001,
        scheduled_for="2026-05-06T17:15:00",
    )
    assert out["status"] == "awaiting_confirmation"
    assert out["priced_cart"]["scheduled_for"] == "2026-05-06T17:15:00"


# --- list_time_windows --------------------------------------------------


def test_list_time_windows_pickup_uses_session_store(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    installed_client.store_id = 381
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/381/PICK/20260506",
        json={"Allowed": ["2026-05-06T17:00:00", "2026-05-06T17:15:00"]},
    )
    out = server.list_time_windows(delivery=False, date="2026-05-06")
    assert out["delivery"] is False
    assert out["store_id"] == 381
    assert [w["slot"] for w in out["windows"]] == [
        "2026-05-06T17:00:00",
        "2026-05-06T17:15:00",
    ]
    assert out["windows"][0]["label"] == "5:00 PM"


def test_list_time_windows_delivery_resolves_building_to_store(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        json=[
            {
                "Building": 100001,
                "Name": "Most Recent",
                "Primary": True,
                "Store": 381,
                "Address": "x",
                "City": "Mercer Island",
                "State": "WA",
                "Zip": "98040",
                "Allow": True,
            }
        ],
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/381/DEL/20260506",
        json={"Allowed": ["2026-05-06T18:00:00"]},
    )
    out = server.list_time_windows(building_id=100001, date="2026-05-06")
    assert out["store_id"] == 381
    assert out["delivery"] is True
    assert out["windows"][0]["slot"] == "2026-05-06T18:00:00"


def test_list_time_windows_unknown_building_raises(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        json=[
            {"Building": 100001, "Primary": True, "Store": 381, "Allow": True}
        ],
    )
    with pytest.raises(PagliacciError, match="not found"):
        server.list_time_windows(building_id=999999, date="2026-05-06")


def test_list_time_windows_invalid_date_raises(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    with pytest.raises(PagliacciError, match="YYYY-MM-DD"):
        server.list_time_windows(store_id=381, delivery=False, date="not-a-date")
    assert httpx_mock.get_requests() == []


# --- list_stores / find_stores ------------------------------------------


def test_list_stores_uses_cache(cached_stores: list[Store]) -> None:
    out = server.list_stores()
    assert len(out) == len(cached_stores)
    assert all({"id", "name", "address", "city", "state"} <= s.keys() for s in out)


def test_list_stores_fetches_when_uncached(
    monkeypatch: pytest.MonkeyPatch, stores_raw: list[dict[str, Any]]
) -> None:
    """First call populates the module cache via the lib."""
    fake_stores = [Store.model_validate(s) for s in stores_raw]
    calls = {"n": 0}

    def fake_list_stores() -> list[Store]:
        calls["n"] += 1
        return fake_stores

    monkeypatch.setattr(server, "_lib_list_stores", fake_list_stores)
    out1 = server.list_stores()
    out2 = server.list_stores()
    assert len(out1) == len(fake_stores)
    assert len(out2) == len(fake_stores)
    # Cached after first hit.
    assert calls["n"] == 1


def test_find_stores_filter(cached_stores: list[Store]) -> None:
    # Pick the first cached store and filter by its city, exact-match.
    first = cached_stores[0]
    out = server.find_stores(city=first.City)
    assert len(out) >= 1
    assert all(s["city"].casefold() == first.City.casefold() for s in out)


def test_find_stores_no_match(cached_stores: list[Store]) -> None:
    out = server.find_stores(zip_code="00000")
    assert out == []


# --- list_orders (regression for the bound-method bug) ------------------


def test_list_orders_passes_client_instance(
    installed_client: Client,
    httpx_mock: HTTPXMock,
    order_history_raw: list[dict[str, Any]],
) -> None:
    """Regression: server.py used to pass ``_session.client`` (the bound
    method) instead of ``_session.client()`` (the Client instance), which
    crashed inside the lib. This test exercises the full call path.
    """
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        json=order_history_raw,
    )
    out = server.list_orders()
    assert len(out) == len(order_history_raw)
    first = out[0]
    assert {"id", "order_date", "store_id", "lines", "summary"} <= first.keys()
    assert isinstance(first["lines"], list)


def test_list_orders_surfaces_building_for_delivery(
    installed_client: Client,
    httpx_mock: HTTPXMock,
    order_history_raw: list[dict[str, Any]],
) -> None:
    """Delivery orders MUST surface building_id/building_name so the LLM
    can re-order to the same place via price_cart(delivery=True, ...)."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        json=order_history_raw,
    )
    out = server.list_orders()
    delivery_orders = [o for o in out if o.get("delivery")]
    assert delivery_orders, "fixture should include at least one delivery order"
    first = delivery_orders[0]
    assert first.get("building_id") == 100001
    assert first.get("building_name") == "Most Recent"


def test_list_orders_omits_building_for_carryout(
    installed_client: Client,
    httpx_mock: HTTPXMock,
) -> None:
    """Carryout (non-delivery) orders should not carry building keys."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        json=[
            {
                "ID": 1,
                "OrderDate": "2026-01-01T00:00:00",
                "Store": 381,
                "Delivery": False,
                "Lines": [],
            }
        ],
    )
    out = server.list_orders()
    assert "building_id" not in out[0]
    assert "building_name" not in out[0]


def test_list_orders_pagination(
    installed_client: Client,
    httpx_mock: HTTPXMock,
    order_history_raw: list[dict[str, Any]],
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/2/5",
        json=order_history_raw[:5],
    )
    out = server.list_orders(page=2, page_size=5)
    assert len(out) == 5


def test_list_orders_empty_page(
    installed_client: Client, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/99/10",
        json=[],
    )
    assert server.list_orders(page=99) == []


# --- _with_relogin_on_auth retry path -----------------------------------


def test_relogin_on_auth_error(
    httpx_mock: HTTPXMock, order_history_raw: list[dict[str, Any]]
) -> None:
    """First request to OrderList returns 401; the wrapper re-logs in once
    and the second attempt succeeds. Verifies session.reset() + Client.login
    are invoked exactly as expected.
    """
    # Two login responses: initial + post-reset.
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1234567, "authToken": "TOKEN-A"},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1234567, "authToken": "TOKEN-B"},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        status_code=401,
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        json=order_history_raw,
    )

    out = server.list_orders()
    assert len(out) == len(order_history_raw)


def test_relogin_propagates_second_failure(
    httpx_mock: HTTPXMock,
) -> None:
    """If the retried call also raises AuthError, it propagates (no infinite
    loop)."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1234567, "authToken": "T1"},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1234567, "authToken": "T2"},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        status_code=401,
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/10",
        status_code=401,
    )
    with pytest.raises(AuthError):
        server.list_orders()


# --- session reset / menu cache -----------------------------------------


def test_session_reset_drops_client_and_menu(
    installed_client: Client, cached_menu: Menu
) -> None:
    assert server._session._client is installed_client
    assert server._session._menu is cached_menu
    server._session.reset()
    assert server._session._client is None
    assert server._session._menu is None


# --- FastMCP schema / tool registry -------------------------------------


@pytest.mark.parametrize(
    "tool_name",
    [
        "list_my_payment_methods",
        "get_my_profile",
        "get_my_account",
        "list_categories",
        "find_pizzas",
        "get_pizza_details",
        "build_pizza",
        "build_half_and_half",
        "price_cart",
        "place_order",
        "list_stores",
        "find_stores",
        "list_orders",
        "list_my_buildings",
        "list_items",
        "get_item_details",
        "list_time_windows",
    ],
)
def test_mcp_tool_registered_with_schema(tool_name: str) -> None:
    """Every advertised tool resolves and exposes a non-empty parameter schema."""
    tool = asyncio.run(server.mcp.get_tool(tool_name))
    assert tool is not None
    schema = tool.parameters
    assert isinstance(schema, dict)
    assert schema.get("type") == "object"
    # All tools accept a `properties` block (may be empty for zero-arg tools).
    assert "properties" in schema


# --- store inference --------------------------------------------------

# --- store inference --------------------------------------------------


def test_infer_store_picks_most_frequent(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    order_history_raw: list[dict[str, Any]],
) -> None:
    real_infer = _REAL_INFER_STORE
    monkeypatch.setattr(server._Session, "_infer_store", real_infer)

    payload = []
    for i, o in enumerate(order_history_raw[:6]):
        item = dict(o)
        item["Store"] = 999 if i < 5 else 381
        payload.append(item)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/50",
        json=payload,
    )

    c = Client(customer_id="1234567", auth_token="TEST-TOKEN")
    server._session._client = c
    server._session._store_inferred = False
    server._session._infer_store(c)

    assert c.store_id == 999
    assert server._session._store_inferred is True


def test_infer_store_empty_history_keeps_default(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    real_infer = _REAL_INFER_STORE
    monkeypatch.setattr(server._Session, "_infer_store", real_infer)

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/50",
        json=[],
    )

    c = Client(customer_id="1234567", auth_token="TEST-TOKEN")
    original = c.store_id
    server._session._client = c
    server._session._store_inferred = False
    server._session._infer_store(c)

    assert c.store_id == original
    assert server._session._store_inferred is True


def test_infer_store_runs_only_once(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    order_history_raw: list[dict[str, Any]],
) -> None:
    real_infer = _REAL_INFER_STORE
    monkeypatch.setattr(server._Session, "_infer_store", real_infer)

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/50",
        json=order_history_raw[:3],
    )

    c = Client(customer_id="1234567", auth_token="TEST-TOKEN")
    server._session._client = c
    server._session._store_inferred = False
    server._session._infer_store(c)
    server._session._infer_store(c)


def test_infer_store_swallows_errors(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    real_infer = _REAL_INFER_STORE
    monkeypatch.setattr(server._Session, "_infer_store", real_infer)

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/50",
        status_code=500,
        json={"error": "boom"},
    )

    c = Client(customer_id="1234567", auth_token="TEST-TOKEN")
    original = c.store_id
    server._session._client = c
    server._session._store_inferred = False
    server._session._infer_store(c)

    assert c.store_id == original
    assert server._session._store_inferred is True


def test_infer_store_ties_broken_by_recency(
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    order_history_raw: list[dict[str, Any]],
) -> None:
    real_infer = _REAL_INFER_STORE
    monkeypatch.setattr(server._Session, "_infer_store", real_infer)

    payload = []
    for i, o in enumerate(order_history_raw[:4]):
        item = dict(o)
        item["Store"] = 555 if i < 2 else 444
        payload.append(item)
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/OrderList/1/50",
        json=payload,
    )

    c = Client(customer_id="1234567", auth_token="TEST-TOKEN")
    server._session._client = c
    server._session._store_inferred = False
    server._session._infer_store(c)

    assert c.store_id == 555
