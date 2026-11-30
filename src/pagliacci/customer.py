"""Customer profile endpoint (read-only library wrapper).

``GET /api/Customer/{customer_id}`` returns the signed-in user's
profile: phone, email, name, last-used building/store, and lifetime
order count. The ``customer_id`` in the path is the same integer that
:class:`pagliacci.client.Client` extracts and stashes during login —
callers should pass ``client.customer_id``.

The fields are mildly PII (phone, email, full name); MCP exposure is
gated to explicit caller intent, not auto-attached to other tools.
"""

from __future__ import annotations

import logging

from pagliacci.client import Client
from pagliacci.models import CustomerProfile

log = logging.getLogger("pagliacci.customer")

CUSTOMER_PATH = "/api/Customer/{customer_id}"


def get_customer_profile(client: Client) -> CustomerProfile:
    """Fetch the profile of the signed-in customer.

    Uses ``client.customer_id`` for the path segment. Coerces the
    customer id to int defensively — login stores it as a string in
    some auth flows, but the path expects digits either way.
    """
    cid = int(client.customer_id)
    path = CUSTOMER_PATH.format(customer_id=cid)
    log.debug("GET %s", path)
    resp = client.request("GET", path)
    return CustomerProfile.model_validate(resp.json())


__all__: list[str] = ["get_customer_profile", "CustomerProfile"]
