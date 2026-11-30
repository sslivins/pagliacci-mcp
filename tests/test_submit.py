"""Tests for pagliacci.submit (verify + submit + idempotency)."""

from __future__ import annotations

import datetime as _dt
from typing import Any

import httpx
import pytest

from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.exceptions import OrderSubmitError, OrderVerifyError, PagliacciError
from pagliacci.models import OrderLine, PendingOrder, Side
from pagliacci.submit import (
    DEFAULT_IDEMPOTENCY_WINDOW_SECONDS,
    build_submit_request,
    find_pending_match,
    fingerprint_cart,
    list_pending_orders,
    submit_order,
    verify_order,
)


def _line(item_id: int = 70, *, qty: int = 1, toppings: list[int] | None = None) -> OrderLine:
    return OrderLine(
        Pos=0,
        Qty=qty,
        Cat=1,
        Size=3,
        Side1=Side(MenuItem=item_id, Toppings=toppings or []),
        Side2=None,
        Modifiers=[],
    )


def _client(handler) -> Client:
    http = httpx.Client(
        base_url=DEFAULT_BASE_URL,
        transport=httpx.MockTransport(handler),
    )
    return Client(customer_id="1234567", auth_token="TEST-TOKEN", http=http)


# --- build_submit_request ------------------------------------------------


def test_build_submit_request_delivery_shape() -> None:
    req = build_submit_request(
        delivery=True,
        building=100001,
        lines=[_line()],
        payment_card_id=5403781,
        base_amount=47.84,
        tip=10.60,
        alt_phone="2065550100",
        delivery_instructions="Leave at door",
        scheduled_for="2026-05-08T17:15:00",
    )
    assert req.Delivery is True
    assert req.DelType == "CAR"
    assert req.Building == 100001
    assert req.AltPhone == "2065550100"
    assert req.Guide == "Leave at door"
    assert req.IsTimed is True
    assert req.Timing == "2026-05-08T17:15:00"
    assert req.Tip == pytest.approx(10.60)
    assert len(req.Payments) == 1
    assert req.Payments[0].Type == "Stored"
    assert req.Payments[0].Account == "5403781"
    assert req.Payments[0].Base == pytest.approx(47.84)


def test_build_submit_request_pickup_strips_delivery_fields() -> None:
    req = build_submit_request(
        delivery=False,
        building=381,
        lines=[_line()],
        payment_card_id=5403781,
        base_amount=20.00,
        tip=0,
        alt_phone="2065550100",
        delivery_instructions="ignored",
    )
    assert req.Delivery is False
    assert req.DelType == "PICK"
    assert req.Store == 381
    assert req.AltPhone == ""
    assert req.Guide == ""
    assert req.IsTimed is False
    assert req.Timing is None


def test_build_submit_request_rounds_base_to_cents() -> None:
    req = build_submit_request(
        delivery=False,
        building=381,
        lines=[_line()],
        payment_card_id=1,
        base_amount=20.006,
        tip=0,
    )
    assert req.Payments[0].Base == 20.01


# --- verify_order --------------------------------------------------------


def test_verify_order_success_returns_none() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["method"] = request.method
        return httpx.Response(200, json=None)

    client = _client(handler)
    req = build_submit_request(
        delivery=True, building=100001, lines=[_line()],
        payment_card_id=1, base_amount=10.0,
    )
    result = verify_order(client, req)
    assert result is None
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/OrderSend/verify"


def test_verify_order_4xx_raises_verify_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"Message": "store closed"})

    client = _client(handler)
    req = build_submit_request(
        delivery=True, building=100001, lines=[_line()],
        payment_card_id=1, base_amount=10.0,
    )
    with pytest.raises(OrderVerifyError):
        verify_order(client, req)


# --- submit_order --------------------------------------------------------


def test_submit_order_parses_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={
                "OrderID": 41253732,
                "NightlyID": 99,
                "PromiseTime": "2026-05-08T17:15:00",
                "PickupEarly": False,
                "IsPending": True,
            },
        )

    client = _client(handler)
    req = build_submit_request(
        delivery=True, building=100001, lines=[_line()],
        payment_card_id=1, base_amount=10.0,
    )
    out = submit_order(client, req)
    assert out.OrderID == 41253732
    assert out.NightlyID == 99
    assert out.IsPending is True


def test_submit_order_4xx_raises_submit_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"Message": "boom"})

    client = _client(handler)
    req = build_submit_request(
        delivery=True, building=100001, lines=[_line()],
        payment_card_id=1, base_amount=10.0,
    )
    with pytest.raises(OrderSubmitError):
        submit_order(client, req)


# --- list_pending_orders -------------------------------------------------


def test_list_pending_orders_404_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "no pending"})

    assert list_pending_orders(_client(handler)) == []


def test_list_pending_orders_parses_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {"ID": 1, "OrderDate": "2026-05-08T17:00:00", "Building": 100001, "Lines": []},
                {"ID": 2, "OrderDate": "2026-05-08T17:05:00", "Building": 100001, "Lines": []},
            ],
        )

    out = list_pending_orders(_client(handler))
    assert len(out) == 2
    assert all(isinstance(o, PendingOrder) for o in out)


def test_list_pending_orders_rejects_non_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"oops": "envelope"})

    with pytest.raises(PagliacciError, match="expected list"):
        list_pending_orders(_client(handler))


# --- fingerprint_cart ----------------------------------------------------


def test_fingerprint_cart_is_deterministic() -> None:
    fp1 = fingerprint_cart(building=100001, lines=[_line()])
    fp2 = fingerprint_cart(building=100001, lines=[_line()])
    assert fp1 == fp2


def test_fingerprint_excludes_tip_and_alt_phone_indirectly() -> None:
    """fingerprint_cart doesn't take tip/alt_phone — same cart fingerprints alike."""
    fp1 = fingerprint_cart(building=100001, lines=[_line()])
    fp2 = fingerprint_cart(building=100001, lines=[_line()])
    assert fp1 == fp2


def test_fingerprint_changes_on_different_lines() -> None:
    fp1 = fingerprint_cart(building=100001, lines=[_line(item_id=70)])
    fp2 = fingerprint_cart(building=100001, lines=[_line(item_id=71)])
    assert fp1 != fp2


def test_fingerprint_changes_on_different_building() -> None:
    fp1 = fingerprint_cart(building=100001, lines=[_line()])
    fp2 = fingerprint_cart(building=502498, lines=[_line()])
    assert fp1 != fp2


def test_fingerprint_invariant_to_line_order() -> None:
    a = _line(item_id=70)
    b = _line(item_id=71)
    fp1 = fingerprint_cart(building=100001, lines=[a, b])
    fp2 = fingerprint_cart(building=100001, lines=[b, a])
    assert fp1 == fp2


# --- find_pending_match --------------------------------------------------


def _pending(order_id: int, line_item_id: int, *, when: _dt.datetime | None = None,
             building: int = 100001) -> PendingOrder:
    when = when or _dt.datetime.now()
    return PendingOrder(
        ID=order_id,
        OrderDate=when.isoformat(timespec="seconds"),
        Building=building,
        Lines=[
            {
                "Cat": 1,
                "Size": 3,
                "Qty": 1,
                "Side1": {"MenuItem": line_item_id, "Toppings": []},
                "Side2": None,
                "Modifiers": [],
            }
        ],
    )


def test_find_pending_match_returns_recent_match() -> None:
    fp = fingerprint_cart(building=100001, lines=[_line()])
    pending = [_pending(123, 70)]
    match = find_pending_match(pending, fp)
    assert match is not None
    assert match.ID == 123


def test_find_pending_match_ignores_stale() -> None:
    fp = fingerprint_cart(building=100001, lines=[_line()])
    long_ago = _dt.datetime.now() - _dt.timedelta(hours=2)
    pending = [_pending(123, 70, when=long_ago)]
    assert find_pending_match(pending, fp) is None


def test_find_pending_match_ignores_different_cart() -> None:
    fp = fingerprint_cart(building=100001, lines=[_line(item_id=70)])
    pending = [_pending(123, 71)]  # different item_id
    assert find_pending_match(pending, fp) is None


def test_find_pending_match_returns_none_on_empty() -> None:
    fp = fingerprint_cart(building=100001, lines=[_line()])
    assert find_pending_match([], fp) is None


def test_default_idempotency_window_is_60s() -> None:
    assert DEFAULT_IDEMPOTENCY_WINDOW_SECONDS == 60.0
