"""Exception hierarchy for pagliacci.

Kept deliberately small. Add a new class only when callers need to
distinguish an error programmatically.
"""

from __future__ import annotations


class PagliacciError(Exception):
    """Base class for all errors raised by this package."""


class AuthError(PagliacciError):
    """Login failed, or the server rejected the auth header (401/403)."""


class OutOfDeliveryAreaError(PagliacciError):
    """Address geocode succeeded but no store delivers to it.

    Raised by :func:`pagliacci.buildings.lookup_address` when
    ``POST /api/AddressInfo`` returns 404. Distinguishes "address is bad
    / out of zone" from a generic transport error so callers can show
    a useful message.
    """


class PaymentMethodError(PagliacciError):
    """The chosen payment method can't be used for this order.

    Raised before hitting the server when the card fails client-side
    eligibility checks: wrong type for delivery/pickup, ``NeedsCCV``
    set (the MCP can't capture CVVs), or the card ID doesn't exist.
    """


class OrderVerifyError(PagliacciError):
    """``POST /api/OrderSend/verify`` returned non-2xx.

    Raised by :func:`pagliacci.submit.verify_order` when the server
    rejects the order body during the dry-run pre-submit check. The
    real submit is NOT attempted in that case.
    """


class OrderSubmitError(PagliacciError):
    """``POST /api/OrderSend`` returned non-2xx.

    Raised by :func:`pagliacci.submit.submit_order` when the real submit
    fails after a successful verify. The order may or may not have been
    placed — callers should check ``GET /api/OrderListPending`` before
    retrying. :func:`pagliacci.submit.find_pending_match` automates that
    check via cart fingerprint.
    """
