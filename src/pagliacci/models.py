"""Pydantic models for the Pagliacci API.

All models use ``extra='allow'`` because the upstream MenuCache and
OrderPrice payloads carry a long tail of fields we do not need today
(stores availability, image URLs, sort orders, etc). We pin only the
fields we actually use; everything else passes through untouched.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Lenient(BaseModel):
    """Base for every model in this package. Tolerates unknown fields."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


# --- MenuCache models -----------------------------------------------------


class Topping(_Lenient):
    ID: int
    Name: str
    Description: str | None = None
    Seasonal: bool = False
    SeasonalEndDate: str | None = None
    Vegetarian: bool = False
    Group: str | None = None
    """Free-form grouping label (e.g. "Veggie", "Meat", "Cheese", "Base Sauce")."""
    Sort: int | None = None
    TopOK: bool = True
    Double: bool = False
    """Server allows the topping to be added twice (EXTRA) when True."""


class Modifier(_Lenient):
    ID: int
    Name: str
    Description: str | None = None
    Sort: int | None = None


class Size(_Lenient):
    ID: int
    Name: str
    Serve: str | None = None


class Price(_Lenient):
    ItemID: int
    SizeID: int
    Price: float
    ToppingPrice: float = 0.0


class Item(_Lenient):
    ID: int
    """Identity == ``MenuItem`` value sent on the wire to OrderPrice."""
    Name: str
    Description: str | None = None
    Vegetarian: bool = False
    Vegan: bool = False
    Default: bool = False
    Group: str | None = None
    Parts: list[int] = Field(default_factory=list)
    """Recipe defaults, encoded as NEGATIVE topping IDs.

    The pricing engine auto-applies these when the wire ``Toppings`` list
    is empty. To remove a default topping, send its negative ID in the
    user-supplied ``Toppings`` list (same sign convention).
    """


class Category(_Lenient):
    ID: int
    """Identity == ``Cat`` value sent on the wire to OrderPrice."""
    Name: str
    CategoryCode: str | None = None
    WithToppings: bool = False
    TwoSides: bool = False
    """Half-and-half supported on this category. Not used in v0.1."""
    DefaultSize: int | None = None
    Sizes: list[Size] = Field(default_factory=list)
    Items: list[Item] = Field(default_factory=list)
    Toppings: list[Topping] = Field(default_factory=list)
    Modifiers: list[Modifier] = Field(default_factory=list)
    Globals: list[Any] = Field(default_factory=list)
    Prices: list[Price] = Field(default_factory=list)

    def find_item(self, item_id: int) -> Item | None:
        return next((it for it in self.Items if item_id == it.ID), None)

    def find_topping(self, topping_id: int) -> Topping | None:
        tid = abs(topping_id)
        return next((t for t in self.Toppings if tid == t.ID), None)

    def base_price(self, item_id: int, size_id: int) -> float | None:
        for p in self.Prices:
            if p.ItemID == item_id and p.SizeID == size_id:
                return p.Price
        return None


class Menu(_Lenient):
    """Wrapper around the top-level MenuCache list."""

    Categories: list[Category] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, raw: list[dict[str, Any]]) -> Menu:
        return cls(Categories=[Category.model_validate(c) for c in raw])

    def find_category(self, cat_id: int) -> Category | None:
        return next((c for c in self.Categories if cat_id == c.ID), None)

    def find_category_by_name(self, name: str) -> Category | None:
        needle = name.casefold()
        return next((c for c in self.Categories if c.Name.casefold() == needle), None)


# --- Store directory model -----------------------------------------------


class Coords(_Lenient):
    """Latitude/longitude pair from /api/Store ``GPS``."""

    Latitude: float
    Longitude: float


class Store(_Lenient):
    """A single Pagliacci location from ``GET /api/Store``.

    The /api/Store endpoint is unauthenticated and returns the full 24-store
    directory in one shot. ``Delivery`` and ``Pickup`` are caller-IP-geolocated
    minute estimates (strings, not ints). The store *list* is the same
    regardless of caller IP. Many ride-along fields (``Hours``, ``Amenities``,
    ``Slices``, ``Images``, etc.) are tolerated via ``extra='allow'``.
    """

    ID: int
    Name: str
    Address: str
    City: str
    State: str
    Zip: str
    GPS: Coords | None = None
    Phone: str | None = None
    Delivery: str | None = None
    """Estimated delivery time in minutes from the *caller's* IP. String."""
    Pickup: str | None = None
    """Estimated pickup time in minutes from the *caller's* IP. String."""


class Building(_Lenient):
    """A saved delivery building from ``GET /api/AddressName``.

    Authenticated endpoint — returns the customer's saved delivery
    addresses. ``Building`` is the integer ID that
    ``price_cart(delivery=True, delivery_building=...)`` expects.
    Exactly one entry has ``Primary=True``. Drone fields
    (``DroneStore``, ``DroneLikely``, ``DroneInstructions``) and
    ``Extra`` ride along via ``extra='allow'`` but are not exposed.
    """

    Building: int
    """Building ID — pass to ``price_cart(delivery_building=...)``."""
    Name: str = ""
    """Friendly label, e.g. ``"Most Recent"`` or ``"Home"``."""
    Primary: bool = False
    Store: int | None = None
    """Store ID that delivers to this building."""
    Address: str = ""
    Unit: str = ""
    City: str = ""
    State: str = ""
    Zip: str = ""
    Allow: bool = True
    """False when delivery is currently disallowed for this building."""
    Instructions: str = ""


# --- OrderPrice request models -------------------------------------------


class Side(_Lenient):
    """One half of an order line. v0.1 only ever populates Side1."""

    MenuItem: int
    Toppings: list[int] = Field(default_factory=list)
    """Plain int list. EXTRA = duplicate the ID. Negative = remove default.

    Server enforces per-topping caps via ``Topping.Double``.
    """


class OrderLine(_Lenient):
    Pos: int = 0
    Qty: int = 1
    Cat: int
    Size: int
    Side1: Side
    Side2: Side | None = None
    """Half-and-half. Wire shape confirmed; see docs/api-recon.md "Half-and-half"."""
    Globals: list[int] = Field(default_factory=list)
    Modifiers: list[int] = Field(default_factory=list)


class OrderRequest(_Lenient):
    """Body of a POST to /api/OrderPrice.

    NOT an order-submission payload — there is no submit endpoint in
    this package. This is purely a price-quote request.
    """

    Delivery: bool = False
    DelType: str = "CAR"
    Building: int
    """Store ID for carryout quotes; delivery-building ID for delivery."""
    Store: int | None = None
    """Pickup store ID. Carryout quotes without it are refused with HTTP 400
    "A valid store location is needed to calculate order prices."."""
    Lines: list[OrderLine]
    Slices: list[Any] = Field(default_factory=list)
    RewardValue: float = 0
    DiscountList: list[Any] = Field(default_factory=list)
    Tip: float = 0


# --- Stored payment-method models ----------------------------------------


class StoredCredit(_Lenient):
    """One saved credit card from ``GET /api/StoredCredit``.

    The ``ID`` field is the integer the order-submit endpoint expects as
    ``Payments[].Account`` (sent on the wire as a string). The PAN itself
    is never returned — only the brand, last-four, and an opaque token.
    """

    ID: int
    """Integer card id; equals ``OrderSend.Payments[].Account`` (as str)."""
    Type: str = ""
    """Card brand: ``"Visa"`` / ``"MasterCard"`` / ``"Amex"`` / ``"Discover"``."""
    LastFour: str = ""
    """Last four digits of the PAN, as a string (preserves leading zeros)."""
    Name: str = ""
    """Cardholder name."""
    Expire: str = ""
    """Expiry as ``"MM/YYYY"``."""
    Zip: str = ""
    """Billing zip code."""
    Primary: bool = False
    """Default card for new orders."""
    Delivery: bool = True
    """Card may be used on delivery orders."""
    Pickup: bool = False
    """Card may be used on pickup orders."""
    Gift: bool = False
    """Card may be used on gift orders."""
    Buildings: list[int] = Field(default_factory=list)
    """Allowed delivery buildings; empty/missing = any."""
    NeedsCCV: bool = False
    """When True, the UI re-prompts for CVV on each use. The MCP can't
    capture CVVs, so cards with NeedsCCV=True are unusable here."""


# --- Customer profile model ----------------------------------------------


class CustomerProfile(_Lenient):
    """Account profile from ``GET /api/Customer/{customer_id}``.

    The customer id used in the path is the same integer that
    :class:`pagliacci.client.Client` extracts at login.
    """

    ID: int
    Phone: str = ""
    Email: str = ""
    Name: str = ""
    Condiment: str = ""
    """Default condiment code (e.g. ``"CP"`` = crushed pepper)."""
    LastMethod: str = ""
    """``"DELIVERY"`` or ``"PICKUP"`` — most-recent fulfilment method."""
    LastBuilding: int | None = None
    LastTempBuilding: int | None = None
    LastPickupStore: int | None = None
    LastPickupStore2: int | None = None
    PreferredBuilding: int = -1
    PreferredStore: int = -1
    OrderCount: int = 0


# --- OrderSend (real submit) request + response models -------------------


class Payment(_Lenient):
    """One payment leg on an order submission.

    The captured live order used a single ``Type="Stored"`` payment for
    the whole order minus tip (tip is settled out-of-band via
    ``TipTime`` per the order-history payload). ``Account`` is the
    StoredCredit ``ID`` rendered as a string.
    """

    Type: str = "Stored"
    """``"Stored"`` for saved cards. Other server-supported types
    (``"Cash"``, ``"Check"``, ``"Door"``) are not exercised by this
    package."""
    Base: float
    """Dollars charged to this payment. Sums (across ``Payments[]``)
    must equal the order's pre-tip total (Subtotal + Tax + Delivery)."""
    Account: str
    """Token for ``Type="Stored"``: the StoredCredit ``ID`` as a string."""


class OrderSubmitRequest(_Lenient):
    """Body of a POST to ``/api/OrderSend`` (and ``/api/OrderSend/verify``).

    Verify and submit take the **identical** body shape; only the path
    differs. The verify response is empty on success — its purpose is
    purely a 2xx/4xx gate.
    """

    Delivery: bool
    DelType: str = "CAR"
    """``"CAR"`` for delivery; ``"PICK"`` for pickup."""
    Building: int
    """Saved-building ID for delivery; store ID for pickup."""
    Store: int | None = None
    """Pickup store ID (set for pickup orders, like quotes)."""
    Guide: str = ""
    """Per-order driver instructions (free-form)."""
    TempAddress: bool = False
    """True when ``Building`` is a one-shot (non-saved) address. Always
    False from this package — we only support saved buildings."""
    AltPhone: str = ""
    """Alternate contact phone (digits only)."""
    IsTimed: bool = False
    """True for scheduled (future-time) orders; pair with ``Timing``."""
    Timing: str | None = None
    """Slot string from ``GET /api/TimeWindows`` when ``IsTimed=True``;
    omitted otherwise."""
    RewardValue: float = 0
    Lines: list[OrderLine]
    Slices: list[Any] = Field(default_factory=list)
    Coupons: list[Any] = Field(default_factory=list)
    Payments: list[Payment]
    Tip: float = 0


class OrderSubmitResponse(_Lenient):
    """201-response body from a successful ``POST /api/OrderSend``."""

    OrderID: int
    NightlyID: int = 0
    PromiseTime: str = ""
    PickupEarly: bool = False
    IsPending: bool = False


class PendingOrder(_Lenient):
    """One row of ``GET /api/OrderListPending``.

    Same shape as ``OrderHistoryItem`` (the server reuses it) but only
    the fields the idempotency check needs are pinned here. Everything
    else passes through via ``extra='allow'``.
    """

    ID: int
    OrderDate: str = ""
    Building: int | None = None
    Price: float = 0.0
    Lines: list[Any] = Field(default_factory=list)



# --- OrderPrice response model -------------------------------------------


class PriceResult(_Lenient):
    """Response from /api/OrderPrice. Lenient — unknown fields pass through."""

    Total: float | None = None
    SubTotal: float | None = None
    Tax: float | None = None
    DeliveryFee: float | None = None


# --- OrderList (read-only history) response models ------------------------


class OrderHistorySide(_Lenient):
    """One half of a historical order line as returned by /api/OrderList.

    Distinct from :class:`Side` (the OrderPrice *request* shape): history
    payloads also carry a display ``Name`` and use ``MenuItem == -1`` to
    mark "no second half" on single-side lines (salads, calzones, etc.).
    """

    MenuItem: int
    """Item ID, or ``-1`` when this side is unused (single-side line)."""
    Toppings: list[int] = Field(default_factory=list)
    Name: str = ""


class OrderHistoryLine(_Lenient):
    Qty: int = 1
    Cat: int
    CatName: str = ""
    Size: int
    SizeName: str = ""
    Side1: OrderHistorySide
    Side2: OrderHistorySide | None = None
    """Half-and-half second side, or a ``MenuItem == -1`` stub on single-side lines."""
    Price: float = 0.0
    """Unit price."""
    ExtPrice: float = 0.0
    """Extended price (Qty × Price), as billed."""


class OrderHistoryItem(_Lenient):
    """One past order from /api/OrderList. Lenient — many ride-along fields."""

    ID: int
    OrderDate: str
    """Local time, ISO-ish, no timezone suffix (e.g. "2026-05-01T17:00:00")."""
    Store: int
    Delivery: bool = False
    DelType: str = ""
    Status: int | None = None
    StatusCode: str = ""
    Price: float = 0.0
    RewardPoints: int = 0
    Summary: list[str] = Field(default_factory=list)
    """Human-readable line summary, e.g. ``["1 Pizza", "1 Caesar"]``."""
    Lines: list[OrderHistoryLine] = Field(default_factory=list)
    Cloneable: bool = False
    Building: int | None = None
    """Saved building ID for delivery orders. None / 0 / -1 for carryout."""
    BuildingName: str = ""
    """Friendly building label (e.g. ``"Most Recent"``). Empty for carryout."""
