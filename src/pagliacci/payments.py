"""Saved-credit-card endpoints (read-only library wrappers).

The Pagliacci API exposes saved cards via two paths:

* ``GET    /api/StoredCredit``      — list saved cards (this module)
* ``POST   /api/StoredCredit``      — create (requires PCI-tokenized PAN
  via ``tokenizer.pagliacci.com``; intentionally NOT wrapped here)
* ``PUT    /api/StoredCredit/{id}`` — update (Expire/Zip/Primary only)
* ``DELETE /api/StoredCredit/{id}`` — remove

The MCP layer deliberately exposes only ``list`` (and may later expose
``delete``/``update``). Adding a card requires the raw PAN + CVV to
flow through the conversation, which would persist them in chat logs
forever — that's the kind of data exfiltration the PCI-isolated
tokenizer subdomain was designed to prevent on Pagliacci's side. Adding
new cards belongs on pagliacci.com, not in this package.

The integer ``ID`` returned here is the same value the order-submit
endpoint expects under ``Payments[].Account`` (rendered as a string).
"""

from __future__ import annotations

import logging

from pagliacci.client import Client
from pagliacci.exceptions import PagliacciError
from pagliacci.models import StoredCredit

log = logging.getLogger("pagliacci.payments")

STORED_CREDIT_PATH = "/api/StoredCredit"


def list_stored_credits(client: Client) -> list[StoredCredit]:
    """Fetch the signed-in customer's saved credit cards."""
    log.debug("GET %s", STORED_CREDIT_PATH)
    resp = client.request("GET", STORED_CREDIT_PATH)
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"GET {STORED_CREDIT_PATH} returned {type(raw).__name__}, expected list"
        )
    return [StoredCredit.model_validate(c) for c in raw]


def primary_card(cards: list[StoredCredit]) -> StoredCredit | None:
    """Return the entry flagged ``Primary=True``, or None if absent."""
    for c in cards:
        if c.Primary:
            return c
    return None


def find_card(cards: list[StoredCredit], card_id: int) -> StoredCredit | None:
    """Return the card with the given ``ID``, or None if absent."""
    for c in cards:
        if card_id == c.ID:
            return c
    return None


__all__: list[str] = [
    "list_stored_credits",
    "primary_card",
    "find_card",
    "StoredCredit",
]
