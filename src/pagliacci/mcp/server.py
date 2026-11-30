"""FastMCP server exposing the pagliacci client to LLM agents.

Tools are intentionally narrow:

* ``get_my_account`` — sanity check that auth is working.
* ``get_my_profile`` — phone, email, name, last-used building/store.
* ``list_categories`` — top-level menu sections.
* ``find_pizzas`` — filter pizza-shaped items by seasonal/vegan/vegetarian.
* ``get_pizza_details`` — sizes, default toppings, available toppings, prices.
* ``build_pizza`` — assemble a whole-pizza cart line from human-friendly names.
* ``build_half_and_half`` — assemble a two-half pizza cart line.
* ``price_cart`` — quote a cart of pre-built lines.
* ``place_order`` — verify-then-submit a real order. ``confirm=False``
  returns a quote + summary; ``confirm=True`` charges the chosen card.
* ``list_my_payment_methods`` — saved credit cards (read-only, no PAN).
* ``list_stores`` — full Pagliacci store directory (24 locations).
* ``find_stores`` — filter the store directory by zip / city / state / name.
* ``list_orders`` — paginated past-order history (delivery surfaces ``building_id``).
* ``list_my_buildings`` — saved delivery buildings; pass ``building_id`` to ``price_cart``.
* ``check_delivery_address`` — geocode an address and surface the
  ``building_id`` Pagliacci would assign (no side effects).
* ``add_building`` — save a new delivery address to the address book.
* ``update_building`` — rename / change instructions / change primary
  flag on an existing saved address.
* ``delete_building`` — remove a saved address.

``place_order`` requires explicit ``confirm=True`` to actually charge
the user; the default behavior runs the cart through verify and
returns the priced summary so the LLM can read it back. The tool
ALWAYS hits ``/api/OrderSend/verify`` first and refuses to submit if
verify rejects. There is no ``add_payment_method`` / ``add_card`` tool
by design — adding a card requires the raw PAN + CVV in chat, which
would persist them in conversation logs forever. Add cards on the
Pagliacci website instead.

Credentials are looked up via :mod:`pagliacci.mcp.credentials`. Each
field is read from its env var first, then from the OS keyring under
service name ``pagliacci-mcp``:

* ``PAGLIACCI_EMAIL`` / keyring username ``email`` — required.
* ``PAGLIACCI_PASSWORD`` / keyring username ``password`` — required.

There is no ``PAGLIACCI_STORE_ID`` setting — the store is inferred
once per process from the most-frequent store in the customer's recent
order history (falling back to ``DEFAULT_STORE_ID`` for new accounts).

Other env vars:

* ``PAGLIACCI_RATE_LIMIT_HZ`` — optional float, defaults to 1.0
  (one request per second ceiling at the MCP layer).
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import threading
import time
from typing import Any

from pydantic import BaseModel, Field

try:
    from fastmcp import FastMCP
except ImportError as e:  # pragma: no cover - exercised only without [mcp] extra
    raise ImportError(
        "fastmcp is not installed. Install the optional [mcp] extra: "
        "pip install 'pagliacci[mcp] @ git+https://github.com/sslivins/pagliacci-mcp.git'"
    ) from e

from pagliacci.builder import build_half_and_half as _lib_build_half_and_half
from pagliacci.builder import build_pizza as _lib_build_pizza
from pagliacci.buildings import (
    add_building as _lib_add_building,
)
from pagliacci.buildings import (
    delete_building as _lib_delete_building,
)
from pagliacci.buildings import (
    list_buildings as _lib_list_buildings,
)
from pagliacci.buildings import (
    lookup_address as _lib_lookup_address,
)
from pagliacci.buildings import (
    update_building as _lib_update_building,
)
from pagliacci.client import DEFAULT_STORE_ID, Client
from pagliacci.customer import get_customer_profile as _lib_get_customer_profile
from pagliacci.exceptions import (
    AuthError,
    OrderSubmitError,
    OrderVerifyError,
    PagliacciError,
    PaymentMethodError,
)
from pagliacci.mcp.credentials import get_credential
from pagliacci.menu import get_menu
from pagliacci.models import (
    Building,
    Category,
    CustomerProfile,
    Item,
    Menu,
    Side,
    Store,
    StoredCredit,
)
from pagliacci.models import OrderLine as ModelOrderLine
from pagliacci.orders import list_orders as _lib_list_orders
from pagliacci.payments import (
    find_card as _lib_find_card,
)
from pagliacci.payments import (
    list_stored_credits as _lib_list_stored_credits,
)
from pagliacci.payments import (
    primary_card as _lib_primary_card,
)
from pagliacci.pricing import price_order
from pagliacci.scheduling import (
    InvalidSlotError,
    normalize_slot,
)
from pagliacci.scheduling import (
    list_open_slots as _lib_list_open_slots,
)
from pagliacci.stores import find_stores as _lib_find_stores
from pagliacci.stores import list_stores as _lib_list_stores
from pagliacci.submit import (
    DEFAULT_IDEMPOTENCY_WINDOW_SECONDS,
)
from pagliacci.submit import (
    build_submit_request as _lib_build_submit_request,
)
from pagliacci.submit import (
    find_pending_match as _lib_find_pending_match,
)
from pagliacci.submit import (
    fingerprint_cart as _lib_fingerprint_cart,
)
from pagliacci.submit import (
    list_pending_orders as _lib_list_pending_orders,
)
from pagliacci.submit import (
    submit_order as _lib_submit_order,
)
from pagliacci.submit import (
    verify_order as _lib_verify_order,
)

log = logging.getLogger("pagliacci.mcp")

mcp = FastMCP("pagliacci")


# --- session state --------------------------------------------------------


class _Session:
    """Lazy, lock-protected client + cached menu.

    Logs in at first use, caches the parsed Menu, and re-logs in once on
    AuthError. Also enforces a soft request-rate ceiling to be polite to
    Pagliacci's servers.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._client: Client | None = None
        self._menu: Menu | None = None
        self._last_request_at: float = 0.0
        self._min_interval: float = 1.0 / float(
            os.environ.get("PAGLIACCI_RATE_LIMIT_HZ", "1.0")
        )
        self._store_inferred: bool = False

    # -- credentials / login ----------------------------------------------

    def _login(self) -> Client:
        email = get_credential("email", env_var="PAGLIACCI_EMAIL")
        password = get_credential("password", env_var="PAGLIACCI_PASSWORD")
        if not email or not password:
            raise AuthError(
                "Pagliacci credentials missing. Set PAGLIACCI_EMAIL and "
                "PAGLIACCI_PASSWORD in the environment, or store them with "
                "`python -m keyring set pagliacci-mcp email` and "
                "`python -m keyring set pagliacci-mcp password`."
            )
        log.info("logging in to pagliacci as %s", email)
        return Client.login(email, password, store_id=DEFAULT_STORE_ID)

    def _infer_store(self, client: Client) -> None:
        """Pick a store_id from the customer's order history.

        Counts the ``Store`` field across the most recent ~50 orders and
        sets ``client.store_id`` to the most-frequent value. Ties broken
        by recency (the first occurrence wins because order history is
        newest-first). New accounts with no history keep
        ``DEFAULT_STORE_ID``.
        """
        if self._store_inferred:
            return
        self._store_inferred = True
        try:
            orders = _lib_list_orders(client, page=1, page_size=50)
        except Exception as e:  # noqa: BLE001 - inference is best effort
            log.warning("could not infer store from order history: %s", e)
            return
        if not orders:
            log.info("no order history; keeping default store_id=%d", client.store_id)
            return

        counts: dict[int, int] = {}
        first_seen: dict[int, int] = {}
        for idx, o in enumerate(orders):
            counts[o.Store] = counts.get(o.Store, 0) + 1
            first_seen.setdefault(o.Store, idx)

        # max count, ties broken by smaller first_seen (more recent)
        best = min(counts, key=lambda s: (-counts[s], first_seen[s]))
        if best != client.store_id:
            log.info(
                "inferred store_id=%d from order history (was %d)",
                best,
                client.store_id,
            )
            client.store_id = best

    def client(self) -> Client:
        with self._lock:
            if self._client is None:
                self._client = self._login()
                self._infer_store(self._client)
            return self._client

    def reset(self) -> None:
        """Drop client + cached menu so the next call re-logs in."""
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:  # noqa: BLE001 - best effort
                    pass
            self._client = None
            self._menu = None
            self._store_inferred = False

    # -- menu cache --------------------------------------------------------

    def menu(self, *, refresh: bool = False) -> Menu:
        with self._lock:
            if self._menu is not None and not refresh:
                return self._menu
        # do the network call outside the lock
        self._throttle()
        m = get_menu(self.client())
        with self._lock:
            self._menu = m
        return m

    # -- rate limit --------------------------------------------------------

    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()


_session = _Session()


def _with_relogin_on_auth(fn: Any) -> Any:
    """Run fn(); on AuthError, reset the session once and retry."""
    try:
        return fn()
    except AuthError:
        log.warning("auth failed, re-logging in once")
        _session.reset()
        return fn()


# --- helpers --------------------------------------------------------------

# Pizza-shaped categories carry per-category toppings (WithToppings=True).
# In the captured menu this matches Pizza, Calzone, etc., and excludes
# fixed-recipe items like salads or desserts.
def _pizza_categories(menu: Menu) -> list[Category]:
    return [c for c in menu.Categories if c.WithToppings]


def _is_seasonal_item(item: Item, category: Category) -> bool:
    """A pizza is 'seasonal' if any of its default-recipe toppings are seasonal."""
    if getattr(item, "Seasonal", False) is True:
        return True
    extras = getattr(item, "model_extra", None) or {}
    if extras.get("Seasonal") is True:
        return True
    for tid in item.Parts:
        topping = category.find_topping(tid)
        if topping is not None and topping.Seasonal:
            return True
    return False


def _resolve_item(menu: Menu, name_or_id: str | int) -> tuple[Category, Item]:
    if isinstance(name_or_id, int) or (
        isinstance(name_or_id, str) and name_or_id.isdigit()
    ):
        target_id = int(name_or_id)
        for cat in _pizza_categories(menu):
            for it in cat.Items:
                if target_id == it.ID:
                    return cat, it
        raise PagliacciError(f"no pizza item with ID={target_id}")

    needle = str(name_or_id).casefold().strip()
    for cat in _pizza_categories(menu):
        for it in cat.Items:
            if it.Name.casefold() == needle:
                return cat, it
    # fall back to substring match
    for cat in _pizza_categories(menu):
        for it in cat.Items:
            if needle in it.Name.casefold():
                return cat, it
    raise PagliacciError(f"no pizza item matching {name_or_id!r}")


def _resolve_any_item(menu: Menu, name_or_id: str | int) -> tuple[Category, Item]:
    """Like ``_resolve_item`` but walks ALL categories (cookies, beverages, ...)."""
    if isinstance(name_or_id, int) or (
        isinstance(name_or_id, str) and name_or_id.isdigit()
    ):
        target_id = int(name_or_id)
        for cat in menu.Categories:
            for it in cat.Items:
                if target_id == it.ID:
                    return cat, it
        raise PagliacciError(f"no menu item with ID={target_id}")

    needle = str(name_or_id).casefold().strip()
    for cat in menu.Categories:
        for it in cat.Items:
            if it.Name.casefold() == needle:
                return cat, it
    for cat in menu.Categories:
        for it in cat.Items:
            if needle in it.Name.casefold():
                return cat, it
    raise PagliacciError(f"no menu item matching {name_or_id!r}")


def _topping_summary(category: Category) -> list[dict[str, Any]]:
    return [
        {
            "id": t.ID,
            "name": t.Name,
            "group": t.Group,
            "seasonal": t.Seasonal,
            "vegetarian": t.Vegetarian,
            "double_allowed": t.Double,
        }
        for t in category.Toppings
        if t.TopOK
    ]


def _category_prices(category: Category, item_id: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for size in category.Sizes:
        base = category.base_price(item_id, size.ID)
        topping_delta = next(
            (
                p.ToppingPrice
                for p in category.Prices
                if p.ItemID == item_id and p.SizeID == size.ID
            ),
            0.0,
        )
        out.append(
            {
                "size_id": size.ID,
                "size_name": size.Name,
                "serves": size.Serve,
                "base_price": base,
                "added_topping_price": topping_delta,
            }
        )
    return out


# --- input model for price_cart ------------------------------------------


class CartLineInput(BaseModel):
    """A pre-built cart line. The MCP server does not assemble pizzas from
    scratch — use ``build_pizza`` or ``build_half_and_half`` for that."""

    cat_id: int = Field(..., description="Category ID (Cat) from list_categories.")
    item_id: int = Field(..., description="Menu item ID (Side1) from get_pizza_details.")
    size_id: int = Field(..., description="Size ID from get_pizza_details.")
    qty: int = Field(1, ge=1, description="Quantity, default 1.")
    toppings: list[int] = Field(
        default_factory=list,
        description=(
            "Side1 topping IDs. Duplicate an ID for EXTRA. Negative ID "
            "removes a default. Empty = use the recipe defaults."
        ),
    )
    modifiers: list[int] = Field(default_factory=list)
    side2_item_id: int | None = Field(
        None,
        description=(
            "Optional second-half MenuItem for half-and-half pizzas. "
            "Must be from the same TwoSides category as item_id."
        ),
    )
    side2_toppings: list[int] = Field(
        default_factory=list,
        description="Side2 topping IDs (same wire semantics as toppings).",
    )


# --- tools ---------------------------------------------------------------


@mcp.tool
def get_my_account() -> dict[str, Any]:
    """Return basic account info for the signed-in customer.

    Useful as the first call to confirm credentials and the configured
    store are valid before doing anything else.
    """
    client = _with_relogin_on_auth(_session.client)
    return {
        "customer_id": client.customer_id,
        "store_id": client.store_id,
        "base_url": client.base_url,
    }


@mcp.tool
def list_categories() -> list[dict[str, Any]]:
    """List top-level menu categories (pizza, calzone, salads, etc.)."""
    menu = _with_relogin_on_auth(_session.menu)
    return [
        {
            "id": c.ID,
            "name": c.Name,
            "code": c.CategoryCode,
            "with_toppings": c.WithToppings,
            "item_count": len(c.Items),
        }
        for c in menu.Categories
    ]


@mcp.tool
def find_pizzas(
    seasonal: bool | None = None,
    vegan: bool | None = None,
    vegetarian: bool | None = None,
) -> list[dict[str, Any]]:
    """Find pizza-shaped items, optionally filtered by attribute.

    Each filter is tri-state: ``True`` requires the attribute, ``False``
    forbids it, ``None`` doesn't care. ``vegan`` implies ``vegetarian``
    in the menu data.
    """
    menu = _with_relogin_on_auth(_session.menu)
    out: list[dict[str, Any]] = []
    for cat in _pizza_categories(menu):
        for it in cat.Items:
            is_seasonal = _is_seasonal_item(it, cat)
            if seasonal is not None and is_seasonal != seasonal:
                continue
            if vegan is not None and it.Vegan != vegan:
                continue
            if vegetarian is not None and it.Vegetarian != vegetarian:
                continue
            out.append(
                {
                    "id": it.ID,
                    "name": it.Name,
                    "category_id": cat.ID,
                    "category_name": cat.Name,
                    "description": it.Description,
                    "vegan": it.Vegan,
                    "vegetarian": it.Vegetarian,
                    "seasonal": is_seasonal,
                }
            )
    return out


@mcp.tool
def get_pizza_details(name_or_id: str | int) -> dict[str, Any]:
    """Return sizes, prices, default recipe, and available toppings for a pizza.

    Accepts either the numeric Item ID or a (case-insensitive) name. Substring
    matches succeed if no exact match is found.
    """
    menu = _with_relogin_on_auth(_session.menu)
    cat, item = _resolve_item(menu, name_or_id)

    default_topping_ids = [abs(t) for t in item.Parts]
    default_toppings = [
        {"id": tid, "name": (t.Name if (t := cat.find_topping(tid)) else None)}
        for tid in default_topping_ids
    ]

    return {
        "id": item.ID,
        "name": item.Name,
        "description": item.Description,
        "category_id": cat.ID,
        "category_name": cat.Name,
        "vegan": item.Vegan,
        "vegetarian": item.Vegetarian,
        "seasonal": _is_seasonal_item(item, cat),
        "sizes": _category_prices(cat, item.ID),
        "default_toppings": default_toppings,
        "available_toppings": _topping_summary(cat),
        "modifiers": [{"id": m.ID, "name": m.Name} for m in cat.Modifiers],
        "notes": (
            "Toppings wire format: list of int IDs. Duplicate to add EXTRA "
            "(only if 'double_allowed'). Use NEGATIVE id to remove a default. "
            "Empty list = use the recipe defaults."
        ),
    }


def _resolve_category(menu: Menu, ref: str | int) -> Category:
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        target = int(ref)
        for c in menu.Categories:
            if target == c.ID:
                return c
        raise PagliacciError(f"no category with ID={target}")
    needle = str(ref).casefold().strip()
    for c in menu.Categories:
        if c.Name.casefold() == needle or c.CategoryCode.casefold() == needle:
            return c
    for c in menu.Categories:
        if needle in c.Name.casefold():
            return c
    raise PagliacciError(f"no category matching {ref!r}")


@mcp.tool
def list_items(category: str | int | None = None) -> list[dict[str, Any]]:
    """List menu items.

    With ``category`` (id, code, or name — case-insensitive substring): returns
    every item in that category with id, name, description, dietary flags, and
    a ``prices`` array of ``{size_id, size_name, price}``.

    Without ``category``: returns a directory of all categories with item
    counts. Drill in by passing one of those values back as ``category``.
    """
    menu = _with_relogin_on_auth(_session.menu)

    if category is None:
        return [
            {
                "category_id": c.ID,
                "category_name": c.Name,
                "code": c.CategoryCode,
                "item_count": len(c.Items),
                "with_toppings": c.WithToppings,
                "two_sides": c.TwoSides,
            }
            for c in menu.Categories
        ]

    cat = _resolve_category(menu, category)
    out: list[dict[str, Any]] = []
    for it in cat.Items:
        prices = [
            {
                "size_id": p.SizeID,
                "size_name": next(
                    (s.Name for s in cat.Sizes if p.SizeID == s.ID), str(p.SizeID)
                ),
                "price": p.Price,
            }
            for p in cat.Prices
            if p.ItemID == it.ID
        ]
        out.append(
            {
                "id": it.ID,
                "name": it.Name,
                "category_id": cat.ID,
                "category_name": cat.Name,
                "description": it.Description,
                "vegan": it.Vegan,
                "vegetarian": it.Vegetarian,
                "seasonal": _is_seasonal_item(it, cat) if cat.WithToppings else getattr(it, "Seasonal", False),
                "prices": prices,
            }
        )
    return out


@mcp.tool
def get_item_details(name_or_id: str | int) -> dict[str, Any]:
    """Return sizes, prices, and (for pizza-shaped categories) toppings/modifiers/recipe.

    Generic version of ``get_pizza_details``: works for cookies, gelato,
    beverages, salads, calzones, and anything else in the menu. Accepts a
    numeric Item ID or a (case-insensitive) name with substring fallback.
    """
    menu = _with_relogin_on_auth(_session.menu)
    cat, item = _resolve_any_item(menu, name_or_id)

    out: dict[str, Any] = {
        "id": item.ID,
        "name": item.Name,
        "description": item.Description,
        "category_id": cat.ID,
        "category_name": cat.Name,
        "vegan": item.Vegan,
        "vegetarian": item.Vegetarian,
        "seasonal": _is_seasonal_item(item, cat) if cat.WithToppings else getattr(item, "Seasonal", False),
        "sizes": _category_prices(cat, item.ID),
    }

    if cat.WithToppings:
        default_topping_ids = [abs(t) for t in item.Parts]
        out["default_toppings"] = [
            {"id": tid, "name": (t.Name if (t := cat.find_topping(tid)) else None)}
            for tid in default_topping_ids
        ]
        out["available_toppings"] = _topping_summary(cat)
        out["modifiers"] = [{"id": m.ID, "name": m.Name} for m in cat.Modifiers]
        out["notes"] = (
            "Toppings wire format: list of int IDs. Duplicate to add EXTRA "
            "(only if 'double_allowed'). Use NEGATIVE id to remove a default. "
            "Empty list = use the recipe defaults."
        )

    return out


@mcp.tool
def build_pizza(
    item: str | int,
    size: str | int | None = None,
    add: list[str | int] | None = None,
    extra: list[str | int] | None = None,
    remove: list[str | int] | None = None,
    qty: int = 1,
) -> dict[str, Any]:
    """Assemble one cart line from human-friendly names.

    Resolves item / size / topping references against the cached menu and
    returns a dict in the same shape as ``price_cart``'s ``lines[]`` entries
    (``cat_id``, ``item_id``, ``size_id``, ``qty``, ``toppings``, ``modifiers``)
    so an LLM can build several lines and pipe them straight into ``price_cart``.

    Topping semantics (wire format): ``add`` appends one entry per name,
    ``extra`` appends two entries (topping must be ``double_allowed`` per
    ``get_pizza_details``), ``remove`` appends a negative entry (the topping
    must be in the item's default recipe).

    Whole-pizza only — for two-half pizzas use ``build_half_and_half``.
    """
    menu = _with_relogin_on_auth(_session.menu)
    line = _lib_build_pizza(
        menu,
        item=item,
        size=size,
        add=add or [],
        extra=extra or [],
        remove=remove or [],
        qty=qty,
    )
    assert line.Side1 is not None  # build_pizza always populates Side1
    return {
        "cat_id": line.Cat,
        "item_id": line.Side1.MenuItem,
        "size_id": line.Size,
        "qty": line.Qty,
        "toppings": list(line.Side1.Toppings),
        "modifiers": list(line.Modifiers),
    }


@mcp.tool
def build_half_and_half(
    side1_item: str | int,
    side2_item: str | int,
    size: str | int | None = None,
    side1_add: list[str | int] | None = None,
    side1_extra: list[str | int] | None = None,
    side1_remove: list[str | int] | None = None,
    side2_add: list[str | int] | None = None,
    side2_extra: list[str | int] | None = None,
    side2_remove: list[str | int] | None = None,
    qty: int = 1,
) -> dict[str, Any]:
    """Assemble one half-and-half cart line from human-friendly names.

    Both sides must be from the same TwoSides=True category (only Pizza
    qualifies on the Pagliacci menu). Resolves item / size / topping
    references against the cached menu and returns a dict suitable for
    ``price_cart``'s ``lines[]`` (with ``side2_item_id`` and
    ``side2_toppings`` populated).

    Per-side topping semantics mirror ``build_pizza``: ``add`` appends one
    entry per name, ``extra`` appends two entries (topping must be
    ``double_allowed``), ``remove`` appends a negative entry (topping must
    be in that side's recipe defaults).
    """
    menu = _with_relogin_on_auth(_session.menu)
    line = _lib_build_half_and_half(
        menu,
        side1_item=side1_item,
        side2_item=side2_item,
        size=size,
        side1_add=side1_add or [],
        side1_extra=side1_extra or [],
        side1_remove=side1_remove or [],
        side2_add=side2_add or [],
        side2_extra=side2_extra or [],
        side2_remove=side2_remove or [],
        qty=qty,
    )
    assert line.Side1 is not None and line.Side2 is not None
    return {
        "cat_id": line.Cat,
        "item_id": line.Side1.MenuItem,
        "size_id": line.Size,
        "qty": line.Qty,
        "toppings": list(line.Side1.Toppings),
        "side2_item_id": line.Side2.MenuItem,
        "side2_toppings": list(line.Side2.Toppings),
        "modifiers": list(line.Modifiers),
    }


@mcp.tool
def price_cart(
    lines: list[CartLineInput],
    *,
    delivery: bool = False,
    delivery_building: int | None = None,
    tip: float = 0,
    scheduled_for: str | None = None,
) -> dict[str, Any]:
    """Quote a cart. Carryout by default; set ``delivery=True`` and provide
    ``delivery_building`` for a delivery quote.

    For a future-time order, pass ``scheduled_for`` as a naive
    store-local ISO-8601 datetime string (e.g. ``"2026-05-06T17:15:00"``).
    Use ``list_time_windows(...)`` to discover valid slot strings — only
    pass values you got from there. The pricing endpoint itself is
    time-agnostic, so the value is validated and echoed back on the
    quote (under ``scheduled_for``) but does not change the price.

    This is a price quote only. There is no submit-order tool in this
    server, by design.
    """
    if not lines:
        raise PagliacciError("price_cart requires at least one line")

    canonical_scheduled_for: str | None = None
    if scheduled_for is not None:
        try:
            canonical_scheduled_for = normalize_slot(scheduled_for)
        except InvalidSlotError as e:
            raise PagliacciError(str(e)) from e

    order_lines = [
        ModelOrderLine(
            Pos=i,
            Qty=ln.qty,
            Cat=ln.cat_id,
            Size=ln.size_id,
            Side1=Side(MenuItem=ln.item_id, Toppings=list(ln.toppings)),
            Side2=(
                Side(MenuItem=ln.side2_item_id, Toppings=list(ln.side2_toppings))
                if ln.side2_item_id is not None
                else None
            ),
            Modifiers=list(ln.modifiers),
        )
        for i, ln in enumerate(lines)
    ]

    def _do() -> Any:
        _session._throttle()  # noqa: SLF001 - intentional internal use
        return price_order(
            _session.client(),
            order_lines,
            delivery=delivery,
            building=delivery_building,
            tip=tip,
        )

    result = _with_relogin_on_auth(_do)
    out = result.model_dump(exclude_none=True)
    if canonical_scheduled_for is not None:
        out["scheduled_for"] = canonical_scheduled_for
    return out


# --- payment methods + customer profile (auth) ---------------------------

_payments_cache: list[StoredCredit] | None = None
_profile_cache: CustomerProfile | None = None


def _all_payment_methods(refresh: bool = False) -> list[StoredCredit]:
    """Module-level cache of the customer's saved cards.

    Cards change rarely (most accounts have 1-2). Cache is process-
    lifetime; pass ``refresh=True`` or restart the MCP server to refetch.
    """
    global _payments_cache
    if _payments_cache is None or refresh:
        _payments_cache = _with_relogin_on_auth(
            lambda: _lib_list_stored_credits(_session.client())
        )
    return _payments_cache


def _invalidate_payments_cache() -> None:
    """Drop the cached payment methods so the next call refetches."""
    global _payments_cache
    _payments_cache = None


def _customer_profile(refresh: bool = False) -> CustomerProfile:
    """Module-level cache of the customer profile."""
    global _profile_cache
    if _profile_cache is None or refresh:
        _profile_cache = _with_relogin_on_auth(
            lambda: _lib_get_customer_profile(_session.client())
        )
    return _profile_cache


def _profile_phone_digits() -> str:
    """Return the customer's profile phone with non-digits stripped."""
    try:
        prof = _customer_profile()
    except Exception:  # noqa: BLE001 - profile fetch is best-effort here
        return ""
    return "".join(ch for ch in (prof.Phone or "") if ch.isdigit())


def _payment_summary(
    card: StoredCredit,
    base_amount: float,
    tip: float,
) -> dict[str, Any]:
    """LLM-friendly view of which card is being charged for how much."""
    return {
        "payment_method_id": card.ID,
        "brand": card.Type,
        "last_four": card.LastFour,
        "primary": card.Primary,
        "base_amount": round(base_amount, 2),
        "tip": round(tip, 2),
        "tip_settled_at_delivery": True,
    }


def _payment_view(card: StoredCredit) -> dict[str, Any]:
    """LLM-friendly view of one saved card. PAN/token never exposed."""
    return {
        "payment_method_id": card.ID,
        "brand": card.Type,
        "last_four": card.LastFour,
        "name_on_card": card.Name,
        "expiry": card.Expire,
        "billing_zip": card.Zip,
        "primary": card.Primary,
        "delivery_eligible": card.Delivery,
        "pickup_eligible": card.Pickup,
        "gift_eligible": card.Gift,
        "allowed_buildings": list(card.Buildings),
        "needs_ccv": card.NeedsCCV,
        "usable_via_mcp": not card.NeedsCCV,
    }


def _resolve_payment_method(
    cards: list[StoredCredit],
    *,
    payment_method_id: int | None,
    delivery: bool,
    building: int | None,
) -> StoredCredit:
    """Pick + validate the card for this order. Raises on any disqualifier.

    * ``payment_method_id=None`` defaults to the primary card.
    * Refuses ``NeedsCCV=True`` cards (the MCP can't capture CVVs).
    * Refuses cards whose ``Delivery``/``Pickup`` flag doesn't match.
    * Logs (does NOT enforce) a building mismatch — the server's
      allow-list semantics aren't fully verified, so we let the server
      reject it instead of pre-empting.
    """
    if payment_method_id is None:
        chosen = _lib_primary_card(cards)
        if chosen is None:
            available = ", ".join(
                f"{c.ID} ({c.Type} •{c.LastFour})" for c in cards
            ) or "(none)"
            raise PaymentMethodError(
                "no primary card on file; pass payment_method_id explicitly. "
                f"Available cards: {available}"
            )
    else:
        chosen = _lib_find_card(cards, int(payment_method_id))
        if chosen is None:
            available = ", ".join(
                f"{c.ID} ({c.Type} •{c.LastFour})" for c in cards
            ) or "(none)"
            raise PaymentMethodError(
                f"payment_method_id={payment_method_id} not found. "
                f"Available cards: {available}"
            )

    if chosen.NeedsCCV:
        raise PaymentMethodError(
            f"card {chosen.ID} ({chosen.Type} •{chosen.LastFour}) requires "
            f"CVV re-entry, which the MCP can't capture. Pick a different "
            f"card or place this order via pagliacci.com."
        )
    if delivery and not chosen.Delivery:
        raise PaymentMethodError(
            f"card {chosen.ID} ({chosen.Type} •{chosen.LastFour}) is not "
            f"enabled for delivery orders."
        )
    if not delivery and not chosen.Pickup:
        raise PaymentMethodError(
            f"card {chosen.ID} ({chosen.Type} •{chosen.LastFour}) is not "
            f"enabled for pickup orders."
        )

    if (
        delivery
        and building is not None
        and chosen.Buildings
        and int(building) not in chosen.Buildings
    ):
        log.warning(
            "card %s building allow-list %s does not include building %s; "
            "submitting anyway and letting the server decide",
            chosen.ID, chosen.Buildings, building,
        )

    return chosen


@mcp.tool
def list_my_payment_methods() -> list[dict[str, Any]]:
    """List the signed-in customer's saved credit cards.

    Each entry includes ``payment_method_id`` (the integer to pass to
    ``place_order(payment_method_id=...)``), ``brand``, ``last_four``,
    ``primary`` flag, eligibility flags (``delivery_eligible``,
    ``pickup_eligible``, ``gift_eligible``), and ``usable_via_mcp``
    (False when ``needs_ccv`` is True — those cards can only be used
    via the Pagliacci website).

    The full PAN is never returned by the API and never exposed by this
    tool. There is intentionally no ``add_payment_method`` tool —
    adding a card requires the raw PAN + CVV, which would persist them
    in chat logs forever. Add cards on pagliacci.com.
    """
    return [_payment_view(c) for c in _all_payment_methods()]


@mcp.tool
def get_my_profile() -> dict[str, Any]:
    """Return the signed-in customer's profile.

    Includes ``name``, ``email``, ``phone``, ``last_method``
    (``"DELIVERY"`` / ``"PICKUP"``), ``last_building_id``,
    ``last_pickup_store_id``, and lifetime ``order_count``. Used by
    ``place_order`` to default the contact phone when ``alt_phone``
    isn't supplied.
    """
    p = _customer_profile()
    return {
        "name": p.Name,
        "email": p.Email,
        "phone": p.Phone,
        "last_method": p.LastMethod,
        "last_building_id": p.LastBuilding,
        "last_temp_building_id": p.LastTempBuilding,
        "last_pickup_store_id": p.LastPickupStore,
        "preferred_building_id": p.PreferredBuilding if p.PreferredBuilding > 0 else None,
        "preferred_store_id": p.PreferredStore if p.PreferredStore > 0 else None,
        "order_count": p.OrderCount,
    }


@mcp.tool
def place_order(
    lines: list[CartLineInput],
    *,
    delivery: bool = False,
    delivery_building: int | None = None,
    tip: float = 0,
    confirm: bool = False,
    scheduled_for: str | None = None,
    payment_method_id: int | None = None,
    delivery_instructions: str | None = None,
    alt_phone: str | None = None,
) -> dict[str, Any]:
    """Submit a real Pagliacci order. **Requires explicit confirmation.**

    Two-stage flow:

    * ``confirm=False`` (default) — prices the cart, validates the
      payment method, and runs the server-side dry-run
      (``POST /api/OrderSend/verify``). Returns ``status="awaiting_confirmation"``
      with a ``priced_cart``, ``payment_summary``, and
      ``ready_to_submit`` envelope so the LLM can read the totals and
      payment method back to the user. **No charge is made.**
    * ``confirm=True`` — re-runs verify, then hits the real submit
      (``POST /api/OrderSend``). Returns ``status="submitted"`` with the
      assigned ``order_id``, ``promise_time``, and totals. **The card is
      charged.**

    Required for ``confirm=True``:

    * ``payment_method_id`` — integer ``ID`` from
      ``list_my_payment_methods``. Defaults to the user's primary card
      when omitted. Cards with ``needs_ccv=True`` are refused (the MCP
      can't capture CVVs).
    * ``alt_phone`` — contact phone for the driver. Defaults to the
      customer's profile phone (from ``GET /api/Customer``) if not
      supplied. Required for delivery orders only.

    Idempotency: before submitting, the tool fingerprints the cart and
    scans pending orders. If the same cart shape was submitted in the
    last 60 seconds, the existing order is returned instead of
    re-submitting. This protects against retries on transient errors,
    not against deliberate duplicate orders.

    The ``confirm`` arg is the forcing function: callers must set it to
    ``True`` only after the user has explicitly confirmed they want to
    submit. Use ``price_cart`` (or this tool with ``confirm=False``)
    for quoting; never call ``place_order(confirm=True)`` to
    "validate" a cart.
    """
    if not lines:
        raise PagliacciError("place_order requires at least one line")

    if delivery and delivery_building is None:
        raise PagliacciError(
            "delivery=True requires delivery_building (use list_my_buildings)"
        )

    canonical_scheduled_for: str | None = None
    if scheduled_for is not None:
        try:
            canonical_scheduled_for = normalize_slot(scheduled_for)
        except InvalidSlotError as e:
            raise PagliacciError(str(e)) from e

    order_lines = [
        ModelOrderLine(
            Pos=i,
            Qty=ln.qty,
            Cat=ln.cat_id,
            Size=ln.size_id,
            Side1=Side(MenuItem=ln.item_id, Toppings=list(ln.toppings)),
            Side2=(
                Side(MenuItem=ln.side2_item_id, Toppings=list(ln.side2_toppings))
                if ln.side2_item_id is not None
                else None
            ),
            Modifiers=list(ln.modifiers),
        )
        for i, ln in enumerate(lines)
    ]

    # 1) Resolve the payment method (default to primary card) FIRST so a bad
    # card / NeedsCCV / wrong-eligibility short-circuits before we hit pricing.
    cards = _all_payment_methods()
    card = _resolve_payment_method(
        cards,
        payment_method_id=payment_method_id,
        delivery=delivery,
        building=delivery_building,
    )

    # 2) Resolve the contact phone (default to profile phone for delivery).
    resolved_phone = ""
    if delivery:
        if alt_phone is not None and alt_phone.strip():
            resolved_phone = "".join(ch for ch in alt_phone if ch.isdigit())
        else:
            resolved_phone = _profile_phone_digits()
        if not resolved_phone:
            raise PagliacciError(
                "delivery orders need a contact phone — supply alt_phone "
                "(digits only) or ensure the account profile has one"
            )

    # 3) Price the cart so we know the Total (and so verify has a sane Tip).
    def _do_price() -> Any:
        _session._throttle()  # noqa: SLF001
        return price_order(
            _session.client(),
            order_lines,
            delivery=delivery,
            building=delivery_building,
            tip=tip,
        )

    priced = _with_relogin_on_auth(_do_price)
    priced_dict = priced.model_dump(exclude_none=True)
    if canonical_scheduled_for is not None:
        priced_dict["scheduled_for"] = canonical_scheduled_for

    total = float(priced_dict.get("Total") or 0.0)
    quoted_tip = float(priced_dict.get("Tip") or tip or 0.0)
    base_amount = round(total - quoted_tip, 2)

    # 4) Resolve the building target — store_id for pickup, building_id for delivery.
    target_building = (
        int(delivery_building)
        if delivery and delivery_building is not None
        else int(_session.client().store_id)
    )

    # 5) Build the OrderSend body.
    submit_req = _lib_build_submit_request(
        delivery=delivery,
        building=target_building,
        lines=order_lines,
        payment_card_id=card.ID,
        base_amount=base_amount,
        tip=quoted_tip,
        alt_phone=resolved_phone,
        delivery_instructions=delivery_instructions or "",
        scheduled_for=canonical_scheduled_for,
    )

    payment_summary = _payment_summary(card, base_amount, quoted_tip)

    # 6) Always verify, regardless of confirm.
    def _do_verify() -> None:
        _session._throttle()  # noqa: SLF001
        _lib_verify_order(_session.client(), submit_req)

    try:
        _with_relogin_on_auth(_do_verify)
    except OrderVerifyError as e:
        return {
            "status": "verify_failed",
            "submitted": False,
            "message": str(e),
            "priced_cart": priced_dict,
            "payment_summary": payment_summary,
        }

    if not confirm:
        return {
            "status": "awaiting_confirmation",
            "submitted": False,
            "message": (
                f"About to charge ${base_amount:.2f} to "
                f"{card.Type} ending {card.LastFour}"
                + (f", tip ${quoted_tip:.2f} to driver" if quoted_tip else "")
                + ". Verify passed; call place_order again with confirm=True to submit."
            ),
            "priced_cart": priced_dict,
            "payment_summary": payment_summary,
            "ready_to_submit": True,
        }

    # 7) Idempotency guard: did we just submit this exact cart?
    fingerprint = _lib_fingerprint_cart(
        building=target_building,
        lines=order_lines,
        scheduled_for=canonical_scheduled_for,
    )

    def _do_pending() -> Any:
        _session._throttle()  # noqa: SLF001
        return _lib_list_pending_orders(_session.client())

    pending = _with_relogin_on_auth(_do_pending)
    duplicate = _lib_find_pending_match(
        pending,
        fingerprint,
        window_seconds=DEFAULT_IDEMPOTENCY_WINDOW_SECONDS,
    )
    if duplicate is not None:
        log.warning(
            "place_order idempotency: matching pending order %s found, "
            "skipping resubmit", duplicate.ID,
        )
        return {
            "status": "duplicate_pending",
            "submitted": False,
            "message": (
                f"An order with the same cart shape (#{duplicate.ID}) was "
                f"submitted in the last {int(DEFAULT_IDEMPOTENCY_WINDOW_SECONDS)}s; "
                f"returning that one instead of resubmitting."
            ),
            "order_id": duplicate.ID,
            "priced_cart": priced_dict,
            "payment_summary": payment_summary,
        }

    # 8) Real submit.
    def _do_submit() -> Any:
        _session._throttle()  # noqa: SLF001
        return _lib_submit_order(_session.client(), submit_req)

    try:
        result = _with_relogin_on_auth(_do_submit)
    except OrderSubmitError as e:
        return {
            "status": "submit_failed",
            "submitted": False,
            "message": str(e),
            "priced_cart": priced_dict,
            "payment_summary": payment_summary,
            "hint": (
                "Order may or may not have been placed; re-running "
                "place_order with confirm=True will check pending orders "
                "before resubmitting."
            ),
        }

    log.info(
        "place_order SUBMITTED order_id=%s nightly=%s promise=%s base=%s tip=%s",
        result.OrderID, result.NightlyID, result.PromiseTime,
        base_amount, quoted_tip,
    )

    return {
        "status": "submitted",
        "submitted": True,
        "message": (
            f"Order #{result.OrderID} placed. "
            f"Promise time: {result.PromiseTime}. "
            f"Charged ${base_amount:.2f} to {card.Type} ending {card.LastFour}"
            + (f", tip ${quoted_tip:.2f} to driver." if quoted_tip else ".")
        ),
        "order_id": result.OrderID,
        "nightly_id": result.NightlyID,
        "promise_time": result.PromiseTime,
        "is_pending": result.IsPending,
        "priced_cart": priced_dict,
        "payment_summary": payment_summary,
    }


# --- store directory tools (no auth) -------------------------------------

_stores_cache: list[Store] | None = None


def _store_summary(s: Store) -> dict[str, Any]:
    gps = s.GPS.model_dump() if s.GPS else None
    return {
        "id": s.ID,
        "name": s.Name,
        "address": s.Address,
        "city": s.City,
        "state": s.State,
        "zip": s.Zip,
        "phone": s.Phone,
        "delivery_mins": s.Delivery,
        "pickup_mins": s.Pickup,
        "gps": gps,
    }


def _all_stores() -> list[Store]:
    """Module-level cache of the store directory.

    The directory changes at most a few times a year; refetching it on
    every tool call would be wasteful. The cache is process-lifetime —
    restart the MCP server to refresh.
    """
    global _stores_cache
    if _stores_cache is None:
        _stores_cache = _lib_list_stores()
    return _stores_cache


@mcp.tool
def list_stores() -> list[dict[str, Any]]:
    """List all Pagliacci Pizza locations.

    Returns one summary dict per store (24 total) including id, name,
    address, city/state/zip, phone, GPS, and IP-geolocated delivery and
    pickup minute estimates. No authentication required.
    """
    return [_store_summary(s) for s in _all_stores()]


@mcp.tool
def find_stores(
    zip_code: str | None = None,
    city: str | None = None,
    state: str | None = None,
    name: str | None = None,
) -> list[dict[str, Any]]:
    """Filter the Pagliacci store directory.

    All filters are AND-ed together. Comparisons:

    * ``zip_code`` — exact match.
    * ``city`` — case-insensitive exact match.
    * ``state`` — case-insensitive exact match (e.g. ``"WA"``).
    * ``name`` — case-insensitive substring match (e.g. ``"ballard"``
      matches ``"Ballard Locks - Silsul"``).

    Returns the same summary dict shape as ``list_stores``.
    """
    matched = _lib_find_stores(
        _all_stores(),
        zip_code=zip_code,
        city=city,
        state=state,
        name=name,
    )
    return [_store_summary(s) for s in matched]


# --- order history -------------------------------------------------------


def _order_summary(order: Any) -> dict[str, Any]:
    """Compact JSON shape for one historical order.

    Mirrors the field naming used by ``_store_summary`` (snake_case keys,
    flattened nested data). Lines are reduced to the bits a caller actually
    needs to recognise an order: category, size, side names, qty, ext price.
    """
    lines: list[dict[str, Any]] = []
    for ln in order.Lines:
        sides: list[str] = []
        if ln.Side1 is not None and ln.Side1.MenuItem != -1:
            sides.append(ln.Side1.Name or str(ln.Side1.MenuItem))
        if ln.Side2 is not None and ln.Side2.MenuItem != -1:
            sides.append(ln.Side2.Name or str(ln.Side2.MenuItem))
        lines.append(
            {
                "qty": ln.Qty,
                "category": ln.CatName or str(ln.Cat),
                "size": ln.SizeName or str(ln.Size),
                "sides": sides,
                "price": ln.Price,
                "ext_price": ln.ExtPrice,
            }
        )
    summary: dict[str, Any] = {
        "id": order.ID,
        "order_date": order.OrderDate,
        "store_id": order.Store,
        "delivery": order.Delivery,
        "del_type": order.DelType,
        "status": order.StatusCode,
        "price": order.Price,
        "reward_points": order.RewardPoints,
        "summary": order.Summary,
        "lines": lines,
    }
    if order.Building and order.Building > 0:
        summary["building_id"] = order.Building
    if order.BuildingName:
        summary["building_name"] = order.BuildingName
    return summary


@mcp.tool
def list_orders(page: int = 1, page_size: int = 10) -> list[dict[str, Any]]:
    """List the signed-in customer's past orders, newest-first.

    Pagination is 1-indexed. ``page_size`` is server-capped at 50; the
    web client always asks for 10. End of history is signalled by an
    empty list (there is no ``total`` field in the upstream response).

    Returned dicts include order id, date, store, delivery flag,
    completion status, total price, reward points, the human-readable
    line summary (e.g. ``["1 Pizza", "1 Caesar"]``), and a per-line
    breakdown with category, size, side names, qty, and price.

    Delivery orders also include ``building_id`` and ``building_name``
    that can be passed straight back to ``price_cart(delivery=True,
    delivery_building=...)`` to re-order to the same place. Use
    ``list_my_buildings`` to discover other saved buildings.
    """
    orders = _with_relogin_on_auth(
        lambda: _lib_list_orders(
            _session.client(), page=page, page_size=page_size
        )
    )
    return [_order_summary(o) for o in orders]


# --- saved delivery buildings (auth) -------------------------------------

_buildings_cache: list[Building] | None = None


def _building_summary(b: Building) -> dict[str, Any]:
    return {
        "building_id": b.Building,
        "name": b.Name,
        "primary": b.Primary,
        "store_id": b.Store,
        "address": b.Address,
        "unit": b.Unit,
        "city": b.City,
        "state": b.State,
        "zip_code": b.Zip,
        "delivery_allowed": b.Allow,
        "instructions": b.Instructions,
    }


def _all_buildings(refresh: bool = False) -> list[Building]:
    """Module-level cache of the customer's saved delivery buildings.

    Saved buildings change rarely (a customer typically has 1-3). Cache is
    process-lifetime; pass ``refresh=True`` or restart the MCP server to
    refetch.
    """
    global _buildings_cache
    if _buildings_cache is None or refresh:
        _buildings_cache = _with_relogin_on_auth(
            lambda: _lib_list_buildings(_session.client())
        )
    return _buildings_cache


@mcp.tool
def list_my_buildings() -> list[dict[str, Any]]:
    """List the signed-in customer's saved delivery buildings (addresses).

    Each entry includes ``building_id`` (the integer to pass to
    ``price_cart(delivery=True, delivery_building=...)``), a friendly
    ``name``, the ``primary`` flag (exactly one is primary), the
    delivering ``store_id``, full address, and ``delivery_allowed``
    (false when delivery is currently unavailable).

    Workflow for a delivery quote:

    1. Call this tool to discover saved buildings.
    2. Pick one (usually the entry where ``primary`` is True, or match
       by ``name`` to a prior order's ``building_name`` from
       ``list_orders``).
    3. Pass that ``building_id`` to ``price_cart(delivery=True,
       delivery_building=<id>)``.

    To create / update / remove saved buildings, use ``add_building``,
    ``update_building``, and ``delete_building``. ``check_delivery_address``
    is a no-side-effect preflight that surfaces the ``building_id`` for an
    arbitrary street address.
    """
    return [_building_summary(b) for b in _all_buildings()]


# --- address-book mutations (auth) ---------------------------------------


def _invalidate_buildings_cache() -> None:
    """Drop the cached building list so the next read re-fetches."""
    global _buildings_cache
    _buildings_cache = None


def _find_cached_building(building_id: int) -> Building | None:
    if _buildings_cache is None:
        return None
    for b in _buildings_cache:
        if b.Building == building_id:
            return b
    return None


@mcp.tool
def check_delivery_address(
    address: str,
    zip_code: str,
    unit: str = "",
) -> list[dict[str, Any]]:
    """Geocode an address and check whether Pagliacci can deliver to it.

    No side effects — does not save anything. Use this to discover the
    ``building_id`` Pagliacci would assign to a street address before
    deciding whether to call ``add_building``. Most addresses resolve to
    a single match; apartments / multi-unit buildings may return more
    than one entry.

    Returns a list of dicts with the same shape as ``list_my_buildings``,
    but with ``primary`` and ``name`` left as their defaults (since the
    address isn't saved yet).

    Raises an error if the address isn't in any store's delivery zone.
    """

    def _do() -> list[Building]:
        return _lib_lookup_address(_session.client(), address, zip_code, unit=unit)

    matches = _with_relogin_on_auth(_do)
    return [_building_summary(b) for b in matches]


@mcp.tool
def add_building(
    address: str,
    zip_code: str,
    name: str,
    unit: str = "",
    instructions: str = "",
    primary: bool = False,
    drone_instructions: str = "",
) -> dict[str, Any]:
    """Save a new delivery address to the address book.

    Two-step flow under the hood: geocode the address (returns the
    server-assigned ``building_id``) then attach the friendly ``name``.
    The street, city, and zip cannot be edited later — to fix a typo
    you have to delete and re-add. Only ``name``, ``instructions``, and
    ``primary`` are mutable post-create.

    Setting ``primary=True`` makes this the new default delivery
    address; the prior primary is auto-demoted by the server.

    ``unit`` is the apartment / suite number, if any. ``instructions``
    is the per-address delivery note (e.g. "leave at door"). Use
    ``check_delivery_address`` first if you want to surface the
    ``building_id`` to the user before committing.

    Returns the new building's full ``list_my_buildings`` shape so the
    caller can immediately pass ``building_id`` to ``price_cart``.

    Raises an error if the address isn't in any store's delivery zone.
    """

    def _do() -> Building:
        client = _session.client()
        matches = _lib_lookup_address(client, address, zip_code, unit=unit)
        if not matches:
            raise PagliacciError(
                f"address geocode returned no matches: {address!r}, {zip_code}"
            )
        building = matches[0]
        _lib_add_building(
            client,
            building.Building,
            name,
            instructions=instructions,
            drone_instructions=drone_instructions,
            primary=primary,
        )
        return building

    geocoded = _with_relogin_on_auth(_do)
    _invalidate_buildings_cache()
    # Refresh the cache so the new entry shows the persisted name/primary
    # values, not the bare geocode response.
    refreshed = _all_buildings(refresh=True)
    for b in refreshed:
        if b.Building == geocoded.Building:
            return _building_summary(b)
    # Fallback: the API didn't echo it back in time. Synthesize a result
    # from what we sent.
    return {
        **_building_summary(geocoded),
        "name": name,
        "primary": primary,
        "instructions": instructions,
    }


@mcp.tool
def update_building(
    building_id: int,
    name: str | None = None,
    instructions: str | None = None,
    primary: bool | None = None,
) -> dict[str, Any]:
    """Update an existing saved delivery address.

    Only ``name``, ``instructions``, and ``primary`` are editable; the
    Pagliacci API does not allow changing the street / city / zip after
    creation (delete and re-add for that). Pass ``None`` for any field
    you don't want to change — the current value is read from the
    cached building list and re-sent verbatim.

    Setting ``primary=True`` demotes whichever entry was primary before;
    setting ``primary=False`` on the only primary leaves the account
    with no primary (use with care).

    Returns the updated building summary. Raises if ``building_id`` is
    not one of the customer's saved buildings.
    """
    # Pull current values from the cache (refreshing if absent) so we
    # can send a complete body for any partial-update request.
    buildings = _all_buildings()
    current = _find_cached_building(building_id)
    if current is None:
        # Cache miss — refresh once before giving up.
        buildings = _all_buildings(refresh=True)
        current = _find_cached_building(building_id)
    if current is None:
        known = sorted(b.Building for b in buildings)
        raise PagliacciError(
            f"unknown building_id {building_id}; saved buildings: {known}"
        )

    new_name = name if name is not None else current.Name
    new_instructions = instructions if instructions is not None else current.Instructions
    new_primary = primary if primary is not None else current.Primary
    drone = (current.model_extra or {}).get("DroneInstructions", "")

    def _do() -> None:
        _lib_update_building(
            _session.client(),
            building_id,
            new_name,
            instructions=new_instructions,
            drone_instructions=drone,
            primary=new_primary,
        )

    _with_relogin_on_auth(_do)
    _invalidate_buildings_cache()
    refreshed = _all_buildings(refresh=True)
    for b in refreshed:
        if b.Building == building_id:
            return _building_summary(b)
    raise PagliacciError(
        f"update_building({building_id}) succeeded but the building is no longer in the list"
    )


@mcp.tool
def delete_building(building_id: int) -> dict[str, Any]:
    """Remove a saved delivery address by ``building_id``.

    Works regardless of whether the address is the primary — if you
    delete the primary, the account is left without one until you set
    a new primary via ``update_building`` (or save a new address with
    ``primary=True``).

    Returns ``{"deleted": <building_id>}`` on success. Raises if the
    ID isn't one of the customer's saved buildings.
    """
    buildings = _all_buildings()
    if _find_cached_building(building_id) is None:
        buildings = _all_buildings(refresh=True)
        if _find_cached_building(building_id) is None:
            known = sorted(b.Building for b in buildings)
            raise PagliacciError(
                f"unknown building_id {building_id}; saved buildings: {known}"
            )

    def _do() -> None:
        _lib_delete_building(_session.client(), building_id)

    _with_relogin_on_auth(_do)
    _invalidate_buildings_cache()
    return {"deleted": building_id}


def _resolve_time_window_store(
    building_id: int | None, store_id: int | None, delivery: bool
) -> int:
    """Pick a store_id for a list_time_windows call.

    Precedence: explicit ``store_id`` > store of the named building >
    Primary building's store (delivery only) > the session's current store.
    """
    if store_id is not None:
        return store_id
    if building_id is not None:
        for b in _all_buildings():
            if b.Building == building_id:
                if b.Store is None:
                    raise PagliacciError(
                        f"building {building_id} has no associated store"
                    )
                return b.Store
        raise PagliacciError(
            f"building_id {building_id} not found in saved buildings; "
            "call list_my_buildings to discover valid IDs"
        )
    if delivery:
        for b in _all_buildings():
            if b.Primary and b.Store is not None:
                return b.Store
        raise PagliacciError(
            "delivery=True requires building_id or store_id; no Primary "
            "building with a store is on file"
        )
    return _session.client().store_id


@mcp.tool
def list_time_windows(
    building_id: int | None = None,
    store_id: int | None = None,
    delivery: bool = True,
    date: str | None = None,
) -> dict[str, Any]:
    """List open time windows for a future delivery or pickup order.

    Defaults to **today** (single day) — the 99% case is same-day. Pass
    ``date`` as ``YYYY-MM-DD`` for a future day (e.g. "next Saturday").

    Store resolution:

    * For ``delivery=True`` (default), pass ``building_id`` from
      ``list_my_buildings``. If omitted, falls back to the Primary
      building's store.
    * For ``delivery=False`` (pickup), pass ``store_id`` from
      ``list_stores``. If omitted, falls back to the customer's current
      store (the same one ``get_my_account`` reports).

    Each window's ``slot`` value is the exact string to pass to
    ``price_cart(..., scheduled_for=...)`` and (eventually)
    ``place_order``. The ``label`` is for human display only.

    When the requested day has zero open windows, ``windows`` is an
    empty list and a ``next_available_date`` hint is added (when one
    exists) so the caller can offer to check that day instead.
    """
    if date is None:
        target_date = _dt.date.today()
    else:
        try:
            target_date = _dt.date.fromisoformat(date)
        except ValueError as e:
            raise PagliacciError(
                f"date {date!r} must be YYYY-MM-DD: {e}"
            ) from e

    target_store = _resolve_time_window_store(building_id, store_id, delivery)

    def _do() -> Any:
        _session._throttle()  # noqa: SLF001 - intentional internal use
        return _lib_list_open_slots(
            _session.client(),
            target_store,
            delivery=delivery,
            date=target_date,
        )

    return _with_relogin_on_auth(_do)


# --- entry point ---------------------------------------------------------


def main() -> None:
    """Console-script entry point: ``pagliacci-mcp``."""
    logging.basicConfig(
        level=os.environ.get("PAGLIACCI_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    mcp.run()


if __name__ == "__main__":  # pragma: no cover
    main()
