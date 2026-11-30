"""Read-only access to the authenticated order-history endpoint.

``GET /api/OrderList/{page}/{pageSize}`` returns past orders for the
signed-in customer, newest-first, as a bare JSON array (no envelope,
no ``total``, no ``hasMore`` flag).

Pagination quirks (see ``docs/api-recon.md`` "OrderList — CONFIRMED"):

* ``page`` is 1-indexed; ``page=0`` behaves identically to ``page=1``.
* ``pageSize`` is server-capped at **50** and otherwise advisory. A bare
  ``/1`` (no pageSize) defaults to 10. The web SPA always asks for
  ``/1/10``.
* End-of-pagination is signalled by an empty list — there is no
  ``total`` field. Callers that want all history must page until
  ``len(result) < page_size``.

Strictly read-only. Submitting orders lives in :mod:`pagliacci.submit`.
"""

from __future__ import annotations

import logging

from pagliacci.client import Client
from pagliacci.exceptions import PagliacciError
from pagliacci.models import OrderHistoryItem

log = logging.getLogger("pagliacci.orders")

ORDER_LIST_PATH = "/api/OrderList/{page}/{page_size}"

DEFAULT_PAGE_SIZE = 10
"""Matches what the web SPA requests by default."""


def list_orders(
    client: Client,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> list[OrderHistoryItem]:
    """Fetch one page of the signed-in customer's order history.

    Returns an empty list when the requested page is past the end. The
    server caps ``page_size`` at 50; values above that are silently
    clamped upstream.
    """
    if page < 1:
        raise ValueError(f"page must be >= 1, got {page}")
    if page_size < 1:
        raise ValueError(f"page_size must be >= 1, got {page_size}")

    path = ORDER_LIST_PATH.format(page=page, page_size=page_size)
    log.debug("GET %s", path)
    resp = client.request("GET", path)
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"GET {path} returned {type(raw).__name__}, expected list"
        )
    return [OrderHistoryItem.model_validate(o) for o in raw]


__all__: list[str] = ["list_orders", "OrderHistoryItem", "DEFAULT_PAGE_SIZE"]
