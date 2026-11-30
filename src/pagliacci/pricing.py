"""Pricing helpers built on top of :class:`pagliacci.client.Client`.

Quoting only — submitting an order lives in :mod:`pagliacci.submit`.
"""

from __future__ import annotations

from pagliacci.client import Client
from pagliacci.models import OrderLine, OrderRequest, PriceResult


def price_order(
    client: Client,
    lines: list[OrderLine],
    *,
    delivery: bool = False,
    building: int | None = None,
    tip: float = 0,
) -> PriceResult:
    """POST /api/OrderPrice for the given lines and return a :class:`PriceResult`.

    For carryout, ``building`` defaults to the client's ``store_id``.
    For delivery, callers must supply a delivery-building ID.
    """
    if building is None:
        if delivery:
            raise ValueError("delivery quotes require a building ID")
        building = client.store_id

    req = OrderRequest(
        Delivery=delivery,
        DelType="CAR" if delivery else "PICK",
        Building=building,
        Store=None if delivery else building,
        Lines=lines,
        Tip=tip,
    )
    resp = client.request(
        "POST", "/api/OrderPrice", json=req.model_dump(exclude_none=True)
    )
    return PriceResult.model_validate(resp.json())


def quote_store(client: Client, lines: list[OrderLine]) -> dict:
    """POST /api/QuoteStore/{store_id} — bare cart summary for the badge counter."""
    payload = {
        "Lines": [line.model_dump(exclude_none=True) for line in lines],
    }
    resp = client.request(
        "POST", f"/api/QuoteStore/{client.store_id}", json=payload
    )
    return resp.json()
