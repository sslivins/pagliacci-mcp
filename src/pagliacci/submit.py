"""Order verify + submit endpoints — the live order-placement path.

Two endpoints, **identical** request body, different paths:

* ``POST /api/OrderSend/verify`` — server-side dry-run. 200 on success
  (empty body), non-2xx on rejection. No order is placed. Used as a
  pre-submit gate so we can surface validation errors before charging
  anyone.
* ``POST /api/OrderSend``        — the real submit. 201 on success,
  returns ``{OrderID, NightlyID, PromiseTime, PickupEarly, IsPending}``.

The MCP layer enforces an "always verify before submit" flow.

Idempotency
-----------
Pagliacci's API exposes no idempotency key. A retry after a network
blip can in principle double-submit. The mitigation here:

1. Compute a deterministic fingerprint of the cart (``Building`` +
   sorted ``Lines`` + ``scheduled_for``).
2. Before retrying a submit that previously errored, scan
   ``GET /api/OrderListPending`` for an order with a matching
   fingerprint placed in the recent past.
3. If a match is found, return that order ID instead of re-submitting.

Callers that want bulletproof idempotency should call
:func:`find_pending_match` themselves before retrying.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging

from pagliacci.client import Client
from pagliacci.exceptions import (
    OrderSubmitError,
    OrderVerifyError,
    PagliacciError,
)
from pagliacci.models import (
    OrderLine,
    OrderSubmitRequest,
    OrderSubmitResponse,
    Payment,
    PendingOrder,
)

log = logging.getLogger("pagliacci.submit")

ORDER_SEND_PATH = "/api/OrderSend"
ORDER_VERIFY_PATH = "/api/OrderSend/verify"
ORDER_LIST_PENDING_PATH = "/api/OrderListPending"

DEFAULT_IDEMPOTENCY_WINDOW_SECONDS = 60.0


def build_submit_request(
    *,
    delivery: bool,
    building: int,
    lines: list[OrderLine],
    payment_card_id: int,
    base_amount: float,
    tip: float = 0.0,
    alt_phone: str = "",
    delivery_instructions: str = "",
    scheduled_for: str | None = None,
) -> OrderSubmitRequest:
    """Assemble an :class:`OrderSubmitRequest` from order parameters.

    ``base_amount`` is the dollar amount charged to the card — i.e.
    Subtotal + Tax + Delivery, **NOT** including tip. (Tip is settled
    separately at delivery time per the captured wire shape.) Callers
    typically derive this from ``price_order(...).Total - tip``.

    ``payment_card_id`` is the StoredCredit ``ID`` (int). It's rendered
    as a string on the wire under ``Payments[].Account``.

    ``scheduled_for``, when supplied, must be a slot string previously
    returned by ``GET /api/TimeWindows`` (naive ISO-8601 store-local).
    None means ASAP.

    For pickup, pass ``delivery=False`` and set ``building`` to the
    pickup store ID; ``alt_phone`` and ``delivery_instructions`` are
    irrelevant for pickup but tolerated (server ignores).
    """
    is_timed = scheduled_for is not None
    return OrderSubmitRequest(
        Delivery=delivery,
        DelType="CAR" if delivery else "PICK",
        Building=building,
        Store=None if delivery else building,
        Guide=delivery_instructions if delivery else "",
        TempAddress=False,
        AltPhone=alt_phone if delivery else "",
        IsTimed=is_timed,
        Timing=scheduled_for if is_timed else None,
        RewardValue=0,
        Lines=lines,
        Slices=[],
        Coupons=[],
        Payments=[
            Payment(
                Type="Stored",
                Base=round(base_amount, 2),
                Account=str(payment_card_id),
            )
        ],
        Tip=tip,
    )


def verify_order(client: Client, req: OrderSubmitRequest) -> None:
    """Hit ``POST /api/OrderSend/verify``.

    Returns ``None`` on success (the server returns an empty 200).
    Raises :class:`OrderVerifyError` with the response detail on any
    non-2xx — and the real submit MUST NOT be attempted in that case.
    """
    body = req.model_dump(exclude_none=True)
    log.debug(
        "POST %s building=%s lines=%d tip=%s timed=%s",
        ORDER_VERIFY_PATH,
        req.Building,
        len(req.Lines),
        req.Tip,
        req.IsTimed,
    )
    try:
        client.request("POST", ORDER_VERIFY_PATH, json=body)
    except PagliacciError as e:
        raise OrderVerifyError(f"order verify rejected: {e}") from e


def submit_order(client: Client, req: OrderSubmitRequest) -> OrderSubmitResponse:
    """Hit ``POST /api/OrderSend`` (the **real** submit).

    Callers must have already gotten a clean :func:`verify_order` for
    the same body. Returns the parsed :class:`OrderSubmitResponse` on
    success. Raises :class:`OrderSubmitError` on non-2xx — but note the
    order may or may not have been placed; callers should check
    :func:`list_pending_orders` (or :func:`find_pending_match`) before
    retrying.
    """
    body = req.model_dump(exclude_none=True)
    log.info(
        "POST %s SUBMIT building=%s lines=%d tip=%s base=%s timed=%s",
        ORDER_SEND_PATH,
        req.Building,
        len(req.Lines),
        req.Tip,
        req.Payments[0].Base if req.Payments else None,
        req.IsTimed,
    )
    try:
        resp = client.request("POST", ORDER_SEND_PATH, json=body)
    except PagliacciError as e:
        raise OrderSubmitError(f"order submit failed: {e}") from e
    return OrderSubmitResponse.model_validate(resp.json())


def list_pending_orders(client: Client) -> list[PendingOrder]:
    """Fetch ``GET /api/OrderListPending``.

    Returns an empty list when the server returns 404 ("no pending
    orders") — that's the documented "none" signal, not an error.
    """
    log.debug("GET %s", ORDER_LIST_PENDING_PATH)
    try:
        resp = client.request("GET", ORDER_LIST_PENDING_PATH)
    except PagliacciError as e:
        msg = str(e)
        if " 404" in msg or "HTTP 404" in msg:
            return []
        raise
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"GET {ORDER_LIST_PENDING_PATH} returned {type(raw).__name__}, expected list"
        )
    return [PendingOrder.model_validate(o) for o in raw]


def fingerprint_cart(
    *,
    building: int,
    lines: list[OrderLine],
    scheduled_for: str | None = None,
) -> str:
    """Stable hash of the cart-shape fields that identify a unique order.

    Includes ``Building``, sorted line tuples, and ``scheduled_for``.
    Excludes tip and alt_phone — those can legitimately differ between
    a retry attempt and the original submit. SHA-256 hex digest, full
    length (callers can truncate for display).
    """
    line_keys = sorted(
        (
            int(ln.Cat),
            int(ln.Size),
            int(ln.Qty),
            int(ln.Side1.MenuItem),
            tuple(sorted(int(t) for t in ln.Side1.Toppings)),
            int(ln.Side2.MenuItem) if ln.Side2 is not None else -1,
            tuple(sorted(int(t) for t in (ln.Side2.Toppings if ln.Side2 else []))),
            tuple(sorted(int(m) for m in ln.Modifiers)),
        )
        for ln in lines
    )
    payload = json.dumps(
        {
            "building": int(building),
            "scheduled_for": scheduled_for,
            "lines": line_keys,
        },
        sort_keys=True,
        default=list,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _pending_fingerprint(order: PendingOrder) -> str:
    """Re-derive the fingerprint of a pending order for matching.

    The ``OrderListPending`` response carries denormalized lines (with
    ``CatName``/``SizeName``/per-side ``Name``) — we strip back down to
    the same fields :func:`fingerprint_cart` uses.
    """
    line_keys = []
    for ln in order.Lines:
        if not isinstance(ln, dict):
            continue
        side1 = ln.get("Side1") or {}
        side2 = ln.get("Side2") or {}
        side2_item = int(side2.get("MenuItem", -1))
        line_keys.append(
            (
                int(ln.get("Cat", -1)),
                int(ln.get("Size", -1)),
                int(ln.get("Qty", 1)),
                int(side1.get("MenuItem", -1)),
                tuple(sorted(int(t) for t in side1.get("Toppings", []))),
                side2_item,
                tuple(sorted(int(t) for t in side2.get("Toppings", []))),
                tuple(sorted(int(m) for m in ln.get("Modifiers", []))),
            )
        )
    line_keys.sort()
    timing = getattr(order, "Timing", None)
    payload = json.dumps(
        {
            "building": int(order.Building) if order.Building is not None else -1,
            "scheduled_for": timing or None,
            "lines": line_keys,
        },
        sort_keys=True,
        default=list,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def find_pending_match(
    pending: list[PendingOrder],
    fingerprint: str,
    *,
    window_seconds: float = DEFAULT_IDEMPOTENCY_WINDOW_SECONDS,
    now: _dt.datetime | None = None,
) -> PendingOrder | None:
    """Return a pending order whose fingerprint matches, within the window.

    The "window" is measured against the pending order's ``OrderDate``
    (naive ISO-8601, store-local). Orders older than ``window_seconds``
    don't count — they're more likely intentional repeats than retries.

    If ``OrderDate`` can't be parsed, the entry is treated as
    in-window (server didn't return a usable timestamp, so we err on
    the side of dedup).
    """
    if now is None:
        now = _dt.datetime.now()
    for order in pending:
        if _pending_fingerprint(order) != fingerprint:
            continue
        try:
            placed = _dt.datetime.fromisoformat(order.OrderDate)
        except (ValueError, TypeError):
            return order
        delta = abs((now - placed).total_seconds())
        if delta <= window_seconds:
            return order
    return None


__all__: list[str] = [
    "build_submit_request",
    "verify_order",
    "submit_order",
    "list_pending_orders",
    "fingerprint_cart",
    "find_pending_match",
    "DEFAULT_IDEMPOTENCY_WINDOW_SECONDS",
    "ORDER_SEND_PATH",
    "ORDER_VERIFY_PATH",
    "ORDER_LIST_PENDING_PATH",
]
