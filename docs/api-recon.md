# Pagliacci API recon — internal notes

> **As-of: 2026-05-06. No maintenance promise.** This document is a snapshot of the
> Pagliacci backend's behavior at the date above, captured by reverse-engineering the
> www.pagliacci.com Angular SPA via browser network capture while signed in. Any
> field, endpoint, or shape can change without notice. If this doc is older than a few
> months, assume it's wrong and recapture before believing it.

## Backend

- API root: `https://pag-api.azurewebsites.net/api/` (Azure App Service, classic .NET REST)
- Frontend: `https://www.pagliacci.com` (Angular SPA with SSR)
- Default store in URLs: `308` (Ballard fallback). Sample delivery store used here: `381`.
- Mode codes: `PICK` = pickup, `DEL` = delivery (3 chars, not 4).

## Auth

Custom bearer-style header on every authenticated call:

```
authorization: PagliacciAuth {customerId}|{tokenGuid}
version-num: 1.3
accept: application/json, text/plain, */*
content-type: application/json
```

- `customerId` — decimal string, e.g. `1234567`
- `tokenGuid` — uppercase GUID, e.g. `00000000-0000-0000-0000-000000000000`
- `version-num: 1.3` may be enforced — untested by omitting

### Login

`POST /api/Login` — request body:

```json
{
  "Email": "user@example.com",
  "Password": "plaintext",
  "Device": {
    "ID": "websession-00000",
    "Name": "Microsoft Edge 147.0.0.0 W",
    "Platform": "web"
  }
}
```

- Password sent plaintext in HTTPS body. No client-side hashing.
- `Device.ID` looks per-session. A Python client can register as
  `{"ID":"py-pag-<uuid>", "Name":"py-pagliacci", "Platform":"python"}` and get its
  own token rather than sharing the browser's.
- **Response body shape: inferred minimum is `{customerId, authToken}`** — see
  "Login response shape" below. Sufficient to build the auth header.

## Endpoints

### Public (no auth)

- `GET /api/Store` — list of all 24 stores with full metadata. **No auth**, just
  `version-num: 1.3`. See "Stores — CONFIRMED" below for full schema. Cached
  snapshot at `tests/fixtures/stores.json`.
- `GET /api/MenuTop/{storeId}` — top-level menu structure.
- `GET /api/MenuCache/{storeId}` — full catalog. Cached snapshot at
  `tests/fixtures/menu_cache.json` (store 381, ~160 KB).
- `GET /api/MenuSlices` — slice-by-slice menu.
- `GET /api/QuoteStore` — quote-related lookup.
- `GET /api/TimeWindows` — pickup/delivery time slots.
- `GET /api/Version` — feature flags. Cached snapshot at `tests/fixtures/version.json`.
  Currently: `OrderReview: Y`, `TimedOrders: Y`, `AlcoholDelivery: N`, tip presets,
  internal version `1.8.0`.
- `GET /api/TimeWindowDays/{store}/{mode}` — available days
- `GET /api/TimeWindows/{store}/{mode}/{YYYYMMDD}` — slots for one day

### Authenticated

- `GET /api/Customer/{customerId}` — customer profile
- `GET /api/AddressName` — saved addresses
- `GET /api/StoredCredit` — account balance
- `GET /api/RewardCard` — rewards
- `GET /api/StoredCoupons` — coupons (404 if none)
- `GET /api/OrderList/{page}/{perPage}` — paginated order history
- `GET /api/OrderListPending` — pending orders (404 = none)
- `GET /api/OrderListItem/{itemId}` — single order detail

### Mutating (5 total — all read/price/scratchpad, none submit an order)

- `POST /api/Login` — auth
- `POST /api/ProductPrice` — price one configured product (modal preview)
- `POST /api/OrderSuggestion` — upsell engine; takes full Lines[]
- `POST /api/OrderPrice` — price entire order; takes full Lines[]
- `POST /api/QuoteStore/{storeId}` — bare cart summary for badge counter

**The order-submit endpoint is intentionally NOT cataloged.** Likely `POST /api/Order`
or `POST /api/Submit`, but never invoked during recon and never used by this client.
Payment processor identity is also intentionally not captured. The structural
absence of submit/payment knowledge is the primary safety property of this project.

## Cart model

**The cart is client-side.** Despite the server-quote infrastructure (`Building`
IDs, `QuoteBuilding`), the line content (MenuItem + Toppings + Globals + Modifiers)
lives entirely in the SPA's JS state. The server quote is a coordination handle —
the SPA re-sends the full Lines[] array on every price/suggestion call.

There is **no** `/api/ProductSave`, `/api/QuoteLine`, or `/api/AddToCart` endpoint.
`OrderPrice` and `OrderSuggestion` implicitly carry the line state via their `Lines[]`
argument; `QuoteStore` updates a lightweight summary used by the badge counter.

### Confirmed cart-add sequence

When user clicks "Add to Cart" in the customizer modal:

1. `POST /api/ProductPrice` — final price preview for the configured product
2. `POST /api/OrderSuggestion` — full Lines[] (with new line appended) → upsell response
3. `POST /api/OrderPrice` — full Lines[] → total/tax/etc.
4. `POST /api/QuoteStore/{store}` — bare summary `{Cart:[{Qty,Cat,Size}], Slices:false}`

### `POST /api/QuoteStore/{storeId}` body

```json
{
  "Cart": [
    {"Qty": 1, "Cat": 46, "Size": 48}
  ],
  "Slices": false
}
```

Returns store-level timing only:

```json
{"ID": 381, "Delivery": "30", "Drone": "X", "Pickup": "15"}
```

Times in minutes as strings. `Drone: "X"` = unavailable.

### `POST /api/ProductPrice` body

```json
{
  "Delivery": false,
  "Store": 381,
  "Cat": 46,
  "Size": 48,
  "Side1": { "MenuItem": 3303, "Toppings": [] },
  "Globals": [],
  "Modifiers": []
}
```

### `POST /api/OrderPrice` body

Same shape as `OrderSuggestion`, plus tax/tip/discount fields:

```json
{
  "Delivery": true, "DelType": "CAR", "Building": 100001,
  "Lines": [
    { "Pos": 0, "Qty": 1, "Cat": 46, "Size": 48,
      "Side1": { "MenuItem": 3303, "Toppings": [] },
      "Globals": [], "Modifiers": [] }
  ],
  "Slices": [], "RewardValue": 0, "DiscountList": [], "Tip": 0
}
```

### Configured-product object (canonical line shape)

```jsonc
{
  "Cat": 46,            // Category.ID
  "Size": 48,           // Category.Sizes[].ID
  "Side1": {            // Whole pizza = single side. Half/half = also Side2 (sibling object, NOT a Sides[] array). See "Half-and-half — CONFIRMED" below.
    "MenuItem": 3303,   // Distinct from Item.ID — see "MenuItem vs Item.ID" below
    "Toppings": []      // [{Topping, Side, Mode}] — exact shape TBD
  },
  "Globals": [],        // pizza-wide modifiers (e.g. extra cheese on whole pie)
  "Modifiers": []       // order-line modifiers
}
```

## MenuCache schema

`GET /api/MenuCache/{storeId}` returns an array of categories.

### Category

```jsonc
{
  "ID": 46,                  // <- cart's "Cat"
  "Name": "Calzone",
  "CategoryCode": "MAINDISH",
  "WithToppings": true,
  "TwoSides": true,
  "CheckSize": true,
  "DefaultSize": 3,
  "AgeRestricted": false,
  "MaxPerOrder": 10,
  "DroneUse": false,
  "Sizes": [{"ID": 48, "Name": "Regular"}],   // <- cart's "Size"
  "Items": [{"ID": 3303, "Name": "Calzone", ...}]
}
```

Sample category IDs (store 381):

- 1 Pizza (3 sizes: 11"/13"/17", 31 items)
- 4 Pagliaccio
- 5 Breadsticks
- 46 Calzone (1 size, 1 item)
- 65 Marinara, 90 Dressing, 92 Gelato
- 132 Gift Card, 277 Wine, 278 Beer & Cider
- 344 Pizza Sauce, 345 Caesar Salad, 351 Sicilian, 354 Tableware,
  356 Cookies, 357 Gear, 359 Cheese, 360 Red Pepper

### Item (pizza example)

```jsonc
{
  "ID": 69, "Name": "Original Cheese", "Description": "...",
  "Vegetarian": true, "Vegan": true, "Default": true,
  "Group": "Create Your Own",          // UI grouping label
  "Sort": 1999,
  "Parts": [-145, -3560, -448],        // signed topping IDs ("recipe")
  "VeganOption": {"145": 28107},       // topping-ID -> vegan-substitute topping-ID
  "Sizes": [],                         // empty for pizzas (3 pizza sizes live on category)
  "DroneSizes": [],
  "Stores": [381, ...],
  "Highlight": [145],                  // topping IDs to flag as "key" in UI
  "ItemImage": "...", "ThumbnailImage": "...",

  // Optional — present only on seasonal items:
  "Seasonal": true,
  "SeasonalEndDate": "2026-05-14T00:00:00"
}
```

- `Parts` is the recipe — **negative** topping IDs that the pricing engine applies
  automatically when `Side1.Toppings: []`. See "Toppings — CONFIRMED" below for the
  decoded sign convention and worked examples.
- `VeganOption` lets `find_pizzas(vegan=True)` work even on non-vegan items by
  substituting toppings.
- `Seasonal` + `SeasonalEndDate` mark limited-time pizzas. As of 2026-05-05 two are
  active: **BBQ Chicken Primo** and **The Argentine** (both end 2026-05-14).

### MenuItem vs Item.ID

**`MenuItem` IS `Item.ID`.** Identity mapping. The number `69` in the SPA URL
`/order/products/69` is a *separate* SPA router slug, not the same field.
See "MenuItem ↔ Item.ID — CONFIRMED" near the bottom of this document.

### Pricing

Per-item prices come from `POST /api/ProductPrice` and `POST /api/OrderPrice` —
**not** from MenuCache. MenuCache is structure only.

## Toppings — CONFIRMED (2026-05-06)

`Toppings[]` and `Modifiers[]` on the wire are **plain integer arrays** of topping/modifier
IDs from MenuCache. Verified by direct `OrderPrice` calls against a Calzone (Cat 46,
MenuItem 3303), comparing `Lines[0].BasePrice` deltas.

Sign convention:

| Wire format | Meaning | Example |
|---|---|---|
| `[]` | Use the recipe defaults from `Item.Parts` | Calzone → $14 (mozzarella only) |
| `[320]` | Add Pepperoni once (REGULAR) | $14 → $16 |
| `[320, 320]` | Add Pepperoni twice (= "EXTRA") | $14 → $18 |
| `[320, 320, 320]` | **400** `"Pepperoni is used too many times."` (capped at 2 because `Topping.Double:true`) |
| `[320, 290]` | Pepperoni + Mushrooms | $14 → $18 |
| `[-293]` | Remove default Mozzarella (no charge) | $14 |
| `[-293, 320]` | Swap Mozzarella → Pepperoni | $16 |

**Quantity is encoded by repetition**, not by an object field. Server enforces per-topping
caps via `Topping.Double` (true = max 2; false = max 1).

**Modifiers** behave the same way: `Modifiers: [1609]` = Lightly Baked applied. Object
form `{ID: 1609}` is rejected with 400. So both arrays are `list[int]`.

### PAGCART (frontend cart) vs wire format

The browser SPA stores cart state in `localStorage["PAGCART"]` using a richer
shape (camelCase, with explicit `quantity:"REGULAR"|"EXTRA"`):

```jsonc
"side1Toppings": [
  { "id": 293, "quantity": "REGULAR" },   // Mozzarella
  { "id": 292, "quantity": "REGULAR" }    // Sauce Base
]
```

This is **purely a frontend abstraction.** The backend wire format is the plain int
array described above. The SPA materializes recipe defaults (which are stored as
*negative* IDs in `Item.Parts`) into positive `{id, quantity:"REGULAR"}` entries in
PAGCART; on its way to the server it collapses back to a list of bare ints, with
removals re-introducing the negative sign and EXTRA expanding to a duplicate ID.

### `Parts[]` sign convention — CONFIRMED

`Item.Parts` stores the recipe defaults as **negative** topping IDs. The pricing
engine treats:

- `Toppings: []` → use the recipe (the negatives in `Parts` are auto-applied).
- `Toppings: [-N]` → suppress recipe topping `N` (a "no Mozzarella" instruction).
- `Toppings: [+N]` → add topping `N` (REGULAR by default; second occurrence = EXTRA).

So the user can either accept all defaults (cheapest payload), or send a delta list
of removals + additions.

## MenuItem ↔ Item.ID — CONFIRMED

**`Item.ID` IS the `MenuItem` value sent in pricing requests.** Identity mapping.
Verified against Calzone: `MenuCache[Cat 46].Items[0].ID == 3303`, and the
`OrderPrice.Lines[0].Side1.MenuItem == 3303` for the same item.

The number `69` in the SPA URL `/order/products/69` is a *separate* SPA router
identifier (Original Cheese pizza) — distinct from `Item.ID`. We never have to
resolve URL slugs; we only need `MenuCache → Item.ID → MenuItem`.

## Half-and-half (Side2) — CONFIRMED (2026-05-06)

Captured live via Playwright + network inspector. Half-and-half pizzas use TWO
sibling objects on the OrderLine — `Side1` and `Side2` — NOT a `Sides[]` array.

**Pizza configured:** Original Cheese (item 69) + Pepperoni (topping 135) on Side1,
Brooklyn Bridge specialty (item 114) on Side2, 17" (Size=3, Cat=1).

**Wire body** (`POST /api/OrderPrice` → 200):

```jsonc
{
  "Delivery": true, "DelType": "CAR", "Building": 100001,
  "Lines": [{
    "Pos": 0, "Qty": 1, "Cat": 1, "Size": 3,
    "Globals": [], "Modifiers": [],
    "Side1": {"MenuItem":  69, "Toppings": [135]},
    "Side2": {"MenuItem": 114, "Toppings": []   }
  }],
  "Slices": [], "RewardValue": 0, "DiscountList": [], "Tip": 0
}
```

Fixture: `tests/fixtures/order_price_half_and_half_origcheese_pep_brooklyn.json`.

### Rules

- `Side1` and `Side2` are **sibling objects**, each with its own `MenuItem` and
  `Toppings[]`. There is no `Sides[]` array, no per-side `Side` discriminator on
  individual toppings, no top-level `MenuItem` on the line.
- `Cat` and `Size` live at the **line** level, shared across both sides. The SPA
  does not expose mixed sizes or mixed categories — consistent with `Category.TwoSides`
  being a category-level flag.
- Per-side `Toppings[]` follows the same plain-int convention documented in
  "Toppings — CONFIRMED": each int is a `Topping.ID`, duplicate = EXTRA, negative =
  remove a recipe default.
- `Side2` is only valid when the category has `TwoSides: true` (Pizza, Calzone in
  store 381). Sending `Side2` on a non-`TwoSides` category is undefined; don't.
- Both sides must resolve against the same `Cat`. Mixing a Pizza item into Side1 and
  a Calzone item into Side2 is not exposed in the UI; treat as invalid.

### Pricing (1 data point — needs confirmation)

- Plain half-and-half (Original Cheese 17" + Brooklyn Bridge 17") = **$31.99**
  - Whole Original Cheese 17" = $26.99; whole Brooklyn Bridge 17" = $36.99
  - Average = exactly $31.99 → **avg-of-the-two-wholes** is the leading hypothesis
    (not max, not sum/2-rounded).
- Adding 1 pepperoni to Side1 only → **$33.99** (delta = $2.00)
  - Whole-pizza pepperoni topping is $4.00, so a single-side topping = half price.
- **Open:** capture a second combo (different sides, multi-topping, EXTRA on one side)
  to confirm avg-vs-max and per-side topping pricing before finalizing the rule.



`POST /api/Login` response body was not directly captured (cookies persisted across
this session) but the resulting auth state is fully visible:

```
document.cookie:
  customerId=1234567;
  authToken=00000000-0000-0000-0000-000000000000
```

The `Authorization: PagliacciAuth {customerId}|{authToken}` header is constructed
in JS from these two cookie values. So the login response **must** yield at least
`customerId` (int) and `authToken` (uppercase GUID), which the SPA either reads
from the response body or directly as `Set-Cookie` headers. Either way, the
client we build only needs those two values to authenticate everything else.

A fresh-login capture (logout → login → inspect response) is a nice-to-have but
not blocking — the inferred minimum is sufficient to implement `Client.login()`.

## Stores — CONFIRMED (2026-05-06)

`GET https://pag-api.azurewebsites.net/api/Store`

- **No auth required.** Just `version-num: 1.3` and a normal browser UA.
- No query params, no body. Response is server-side IP-geolocated only insofar
  as `Delivery` / `Pickup` ETAs are computed for the caller's IP. The store
  *list itself* is the same 24 stores regardless.
- Returns 24 entries, each with full metadata:

| Field         | Type            | Notes                                                   |
|---------------|-----------------|---------------------------------------------------------|
| `ID`          | int             | Same ID used by `OrderPrice.Building` (e.g. 381).       |
| `Name`        | str             | "Mercer Island"                                         |
| `Address`     | str             | Single-line ("3077 78th Avenue SE")                     |
| `City`        | str             |                                                         |
| `State`       | str             | "WA"                                                    |
| `Zip`         | str             | 5-digit                                                 |
| `GPS`         | obj             | `{Latitude, Longitude}` (decimal)                       |
| `Map`         | str             | Google Maps search URL                                  |
| `Phone`       | str             | Formatted "(206) 726-1717"                              |
| `Hours`       | list[obj]       | `{Day:0–6, Open, Close, Deliver}` (Sun=0)               |
| `Delivery`    | str             | Estimated delivery minutes from caller's IP             |
| `Pickup`      | str             | Estimated pickup wait minutes                           |
| `Drone`       | str             | Always "X" today (unused channel)                       |
| `Info`        | str             | Free-form blurb (often empty)                           |
| `SellsSlices` | bool            |                                                         |
| `AppSlices`   | bool            |                                                         |
| `Slices`      | list[obj]       | Featured slices (id+name+thumbnail)                     |
| `Amenities`   | list[obj]       | `{Code, Display}` — WIFI, PATIO, TV, SPIRIT, etc.       |
| `Seats`       | int             | 0 for delivery-only outlets                             |
| `Images`      | list[obj]       | Storefront images                                       |

Cached snapshot: `tests/fixtures/stores.json` (~50 KB). Store 381 = Mercer Island.

Other endpoints we noticed but don't use:

- `GET /api/QuoteStore` (no auth) — slimmed-down `[{ID, Delivery, Drone, Pickup}]`
  for IP-geolocated ETA-only queries. Strict subset of `/api/Store`. Skip.
- Contentful CDN (`cdn.contentful.com/spaces/xlz6ggc5ewpj/...`) — the SPA's
  marketing CMS for store pages. Bearer token in the JS bundle. Strict subset
  of `/api/Store` minus delivery ETAs, plus rich-text marketing copy. Skip.

There is no zip-code or address parameter. For "what stores are near my zip"
queries, compute great-circle distance client-side from `GPS.{Latitude,Longitude}`.

## OrderList — CONFIRMED (2026-05-06)

`GET /api/OrderList/{page}/{pageSize}` — paginated order history, **auth required**.

- Path params: `page` is **1-indexed** (page 0 behaves identically to page 1).
  `pageSize` is **server-capped at 50** and otherwise ignored — `/1/3` still
  returns 10 (the apparent server default), `/1/100` returns 50 (the cap).
  The SPA always requests `/1/10`. Treat `pageSize` as advisory.
- Headers: standard `authorization: PagliacciAuth {customerId}|{authToken}` +
  `version-num: 1.3`. Cookies alone (`credentials: 'include'`) → 401.
- Response: bare JSON array of order summaries. **No envelope, no metadata, no
  total-count field.** Caller pages until the array length < pageSize. Newest
  first (descending `OrderDate` / `ID`).
- `GET /api/OrderListPending` → 404 in the wild — server has no pending orders
  to report. Ignore for v0.3.

### Order summary shape

```json
{
  "Item": 1,                        // 1-based index within this page (positional, not stable)
  "ID": 40000001,                   // stable order id
  "Nightly": 197,                   // some kind of internal seq, ignore
  "OrderDate": "2026-05-01T17:00:00",  // local time, no tz suffix
  "Store": 381,
  "Delivery": true,
  "DelType": "CAR",                 // "CAR" / "WLK" / "" — irrelevant for read-only
  "Status": 7,                      // int; pair with StatusCode
  "StatusCode": "Completed",        // human label
  "Review": "Never",                // "Never" / "Yes" / "No"
  "Comments": true,                 // had customer comments?
  "Summary": ["1 Pizza", "1 Caesar"],  // pre-rendered short labels — handy for one-line display
  "Price": 57.89,
  "GiftValue": false,
  "RewardPoints": 262,
  "TipTime": 0,
  "Building": 100001,               // saved-address id (private — internal ref, not the address itself)
  "BuildingName": "Most Recent",
  "ShareURL": "",
  "Cloneable": true,
  "Flights": [],
  "Lines": [ /* see below */ ]
}
```

### Order line shape

Each `Lines[]` entry mirrors the `OrderPrice` line shape we already use for
pricing — `Side1`/`Side2` are the same half-pizza shape captured under
"Half-and-half — CONFIRMED":

```json
{
  "Qty": 1,
  "Cat": 1,
  "CatName": "Pizza",
  "Size": 3,
  "SizeName": "17\"",
  "Availability": "Available",
  "Globals": [],
  "Modifiers": [],
  "Side1": { "MenuItem": 6559, "Toppings": [], "Name": "Margherita" },
  "Side2": { "MenuItem": 70,   "Toppings": [], "Name": "Extra Pepperoni" },
  "Price": 31.49,
  "ExtPrice": 31.49,
  "SizeGlyph": { "Dark": "...", "Light": "...", "LightSmall": "...", "LightLarge": "..." }
}
```

- `Side2.MenuItem == -1` → single-pizza line (not a half-and-half). `Name == ""`.
- `Toppings[]` reflects user-applied toppings on that side using the same wire
  convention as `OrderPrice` (positive ID = add, duplicate ID = extra,
  negative ID = removed default).
- `ExtPrice = Price * Qty` for line totals.

## Open questions

- Exact `POST /api/Login` response body shape (cookies vs body — only matters if the
  body carries fields we want to expose, e.g. display name; nice-to-have)
- Anti-bot protections (rate limits? captcha?) — assume yes; mitigations already in plan
- Half-and-half pricing rule — single data point so far; need a second combo to
  confirm avg vs max vs sum/2 (see "Half-and-half — CONFIRMED" below).

## Customizer UI hints (not API)

- Default toppings (Mozzarella, Oregano, Pizza Sauce Base on Original Cheese) render
  with TWO sibling buttons each — almost certainly half/half-side toggles or
  +/− quantity (extra/none).
- "Add More Toppings" expander → tabbed picker (Meat / Veggie / Spice / Base Sauce).
  Each cell is a `div` (not `button`); clicking accumulates Angular state without a
  network roundtrip.
- "Reset Selections" button → restore default toppings only.

---

## `GET /api/AddressName` — saved delivery buildings (v0.4.0 probe)

**Auth:** required. Same `PagliacciAuth {customer_id}|{token}` header used
elsewhere. No query params.

**Response:** JSON array of dicts, one per saved address. Two on the test
account at probe time. Field shape:

| Field | Type | Notes |
| --- | --- | --- |
| `Building` | int | The integer ID `price_cart(delivery_building=...)` wants. |
| `Name` | str | Friendly label (e.g. `"Most Recent"`). |
| `Primary` | bool | Exactly one entry is the primary. |
| `Store` | int | Which store delivers here (matches `stores[i].ID`). |
| `DroneStore` | int | `-1` when drone delivery isn't an option. |
| `DroneLikely` | bool | |
| `Address` / `Unit` / `City` / `State` / `Zip` | str | Mailing components. |
| `Allow` | bool | Whether delivery is currently available to this address. |
| `Instructions` | str | Customer-supplied delivery notes. |
| `DroneInstructions` | str | |
| `Extra` | int | Unknown semantics; always `0` so far. |

**Modeled in v0.4.0** as `pagliacci.models.Building`. The MCP tool
`list_my_buildings` returns a sanitized subset (drops the `Drone*` and
`Extra` fields). Cached on `_session._buildings` for the session
lifetime, same pattern as `_menu` and `_stores`.


## Address-book CRUD — CONFIRMED (2026-05-06, v0.7.0 prep)

Captured passively via Playwright on www.pagliacci.com address-book page.
All four ops use the same `PagliacciAuth` header. The friendly-name
`AddressName` resource is the entity the user manages; `AddressInfo` is a
geocode/zone-check helper that mints the `Building` integer.

### `POST /api/AddressInfo` — geocode + delivery-zone validation
```http
POST /api/AddressInfo
Content-Type: application/json
{"Address":"123 Example St","Unit":"","Zip":"98040"}
```
**200** → JSON array of geocoded matches. The first hit is what the UI
uses; multiple results possible for ambiguous inputs (apt buildings, etc).
Same shape as a `GET /api/AddressName` row minus the user-supplied
`Name`/`Primary`/`Instructions`/`DroneInstructions` fields:
```json
[{"Building":100003,"Store":381,"DroneStore":-1,"DroneLikely":false,
  "Address":"123 Example St","Unit":"","City":"Mercer Island",
  "State":"WA","Zip":"98040","Allow":true,"Extra":0}]
```
**404** → address not in any store's delivery zone, or unrecognized.
The UI displays *"The address cannot be verified as entered, or it's not
in our delivery area."*

The `Building` integer here is server-assigned and is what gets echoed
back to `POST /api/AddressName` to attach a friendly name.

### `POST /api/AddressName` — create (attach friendly name to a Building)
```http
POST /api/AddressName
Content-Type: application/json
{"Building":100003,"Name":"test-delete-me",
 "Instructions":"...","DroneInstructions":"","Primary":false}
```
**200** on success. `Primary: true` makes it the new default and demotes
whichever address was primary before. Body fields:

| Field | Type | Notes |
| --- | --- | --- |
| `Building` | int | From `AddressInfo` response. |
| `Name` | str | Friendly label, user-chosen. |
| `Instructions` | str | Driver notes. |
| `DroneInstructions` | str | Empty for non-drone. |
| `Primary` | bool | Exactly one address is primary at any time. |

### `PUT /api/AddressName` — update existing
Same body shape as POST. `Building` identifies which row to update.
The `Address`/`City`/`Zip` themselves are NOT editable here — the UI
shows *"To revise, please delete this Address and create a new one."*
Only `Name`, `Instructions`, `DroneInstructions`, and `Primary` are
mutable post-create.

### `DELETE /api/AddressName/{building_id}` — remove
```http
DELETE /api/AddressName/100003
```
**200** on success. No body. Path-segment `building_id`, not a query
param. Works regardless of whether the address is primary.

### Full add-flow client-side sequence (UI replay)
1. User types address → `POST /api/AddressInfo` to validate.
2. Form enables Save only if step 1 returned 200.
3. User clicks Save → `POST /api/AddressName` with the `Building` from
   step 1's response + the user-supplied `Name`/`Instructions`/`Primary`.
4. List re-fetches via `GET /api/AddressName`.

### MCP tool plan (Phase B follow-up)
- `add_building(address, zip, unit="", name, instructions="", primary=False)`
  → wraps the two-step create, returns the new `Building` ID. Fail
  cleanly on `AddressInfo` 404 with a "not in delivery area" error.
- `update_building(building_id, name=None, instructions=None, primary=None)`
  → PUT. Pulls current row from cache, applies provided overrides, sends.
  Document that street/city/zip aren't editable.
- `delete_building(building_id)` → straight DELETE. Surface a warning
  if it's the primary (caller may want to set a different primary first).
- All three invalidate the cached buildings list on success.


## TimeWindowDays / TimeWindows / OrderSend — CONFIRMED (2026-05-13, v0.6.0 reverse-engineering)

Reverse-engineered via Playwright on www.pagliacci.com to add scheduled
(future-time) ordering. Reads ship as `list_time_windows`; the submit body
is documented for the eventual real `place_order` flip.

### `GET /api/TimeWindowDays/{store}/{DEL|PICK}` — slot day index
**Auth required.** Returns days in the upcoming ~7-day window with an
`Available: bool` flag indicating whether *any* slots are still open.
Use this to surface a "next available date" hint when the requested day
is closed/booked.

### `GET /api/TimeWindows/{store}/{DEL|PICK}/{YYYYMMDD}` — slots for one day
**Auth required.** `store` is the integer store ID (e.g. `381`).
`DEL` = delivery, `PICK` = pickup. `YYYYMMDD` is store-local.

Returns:
```json
{ "Allowed": ["2026-05-06T15:15:00", "2026-05-06T15:30:00", ...] }
```

Each `Allowed[]` entry is a **naive** ISO-8601 datetime in store-local
time (Pacific), on a 15-minute boundary. **No timezone suffix.** The string
is the canonical wire value — pass it back unchanged as `Timing` on
`OrderSend`.

### `POST /api/OrderSend` — real order submit
Per the bundle (`main.BPDM6VAU.js`) the request body shape is:

```js
{
  Delivery, DelType, Store, Building, Guide, TempAddress, AltPhone,
  IsTimed: timeWindow?.future ?? false,
  Timing:  timeWindow?.future ? timeWindow.apiStringRepresentation : undefined,
  RewardValue: 0, ReceiverName, Lines, Slices, Coupons, Payments, Tip
}
```

Where the slot mapping is literally:

```js
r.Allowed.map(a => ({date: new Date(a), apiValue: a}))
```

So `Timing` is the raw string from `Allowed[]`, e.g.
`"2026-05-06T15:15:00"`. ASAP = `IsTimed: false` and `Timing` omitted.

### `POST /api/OrderSend/verify` — dry-run validation
Same body as `OrderSend` but does **not** place an order. Returns the
same validation errors. Useful for safe end-to-end testing of the submit
path without producing a real order.

### What `OrderPrice` does NOT carry
The pricing endpoint has no `IsTimed` / `Timing` field. Pricing is
time-agnostic; fees and availability that depend on the chosen window are
computed server-side at submit time. So `price_cart` does not need a
slot to quote — but the MCP tool still accepts `scheduled_for` and
echoes it onto the priced cart so the LLM has a single mental model.


## Real-order capture — CONFIRMED (2026-05-08, end-to-end live order)

Captured a complete delivery order via passive Playwright recon. The JS
bundle reverse-engineering above is now confirmed against the wire, plus
several new endpoints/shapes filled in. Order ID, building ID, card ID,
and phone scrubbed below where they'd be PII.

### `POST /api/OrderSend` — real submit (CONFIRMED on the wire)
**Status: 201 Created** on success. Request body:

```json
{
  "Delivery": true,
  "DelType": "CAR",
  "Building": <building_id:int>,
  "Guide": "",
  "TempAddress": false,
  "AltPhone": "<10-digit:str>",
  "IsTimed": true,
  "Timing": "2026-05-08T17:15:00",
  "RewardValue": 0,
  "Lines": [
    {"Pos": 0, "Qty": 1, "Cat": 1, "Size": 3, "Globals": [], "Modifiers": [],
     "Side1": {"MenuItem": 70,   "Toppings": []},
     "Side2": {"MenuItem": 2904, "Toppings": []}},
    {"Pos": 1, "Qty": 1, "Cat": 4, "Size": 12, "Globals": [], "Modifiers": [],
     "Side1": {"MenuItem": 196, "Toppings": []}}
  ],
  "Slices": [],
  "Coupons": [],
  "Payments": [
    {"Type": "Stored", "Base": 58.44, "Account": "<card_id:str>"}
  ],
  "Tip": 10.6
}
```

**Response (201):**
```json
{
  "OrderID":     <int>,            // canonical order id
  "NightlyID":   <int>,            // store's nightly sequence number
  "PromiseTime": "2026-05-08T17:15:00",
  "PickupEarly": false,
  "IsPending":   false
}
```

#### Field notes
- `Building` — required for delivery (use `Store` instead for pickup, per JS bundle).
- `Guide` — driver guide text. Empty string in this capture.
- `TempAddress` — false for saved buildings; true for one-shot addresses.
- `AltPhone` — alternate contact phone, digits only.
- `IsTimed` + `Timing` — scheduled delivery (already shipped in v0.6.0).
  ASAP would be `IsTimed: false` and `Timing` omitted.
- `RewardValue` — Pagliacci Rewards $ to redeem. 0 = none.
- `ReceiverName` — *not present in this capture* (delivery-to-self). The
  JS bundle includes it; likely required when delivering on someone
  else's behalf.
- `Lines[*].Pos` — line position; 0-indexed sequential.
- `Lines[*].Cat` — `1` = Pizza, `4` = Pagliaccio (already documented).
- `Lines[*].Side1`/`Side2` — half-and-half via two MenuItems on a pizza
  (here: MenuItem 70 = Extra Pepperoni half, 2904 = The Rocket half).
  Salads use only `Side1`.
- `Slices`, `Coupons` — empty arrays; not exercised here.
- `Payments[]` — array, sums to `Total` (Subtotal+Tax+DelCharge+Tip).
  - `Type: "Stored"` = saved credit card. `Account` is the **CardId**, a
    string of digits — opaque token for the saved card, NOT the card
    number itself. Other observed types (per JS bundle, not seen here):
    `"Cash"`, `"Check"`, `"Door"` (pay-at-door).
  - `Base` — exact dollars charged to that payment method. Server
    re-validates; if it disagrees with its own subtotal calc, OrderSend
    rejects.
- `Tip` — dollars (not a percentage). Server uses verbatim.

### `POST /api/OrderSend/verify` — dry-run (CONFIRMED)
- Body shape **identical** to `OrderSend`.
- Returns **200 OK** with **empty response body** on success.
- On rejection (not exercised here) it presumably returns a non-2xx with
  an error envelope; need a deliberate-bad-input recon to confirm.
- Frontend hits this once, immediately before the real submit, then
  shows the user the final price/ETA. No idempotency key was observed
  on either verify or submit.

### `POST /api/OrderPrice` — incremental cart pricing
This is the per-keystroke pricing endpoint the cart UI calls as the
user edits. It is **not** the same as `OrderSend/verify` — it returns
just totals, not order placement. Captured request body:

```json
{
  "Delivery": true, "DelType": "CAR", "Building": <building_id>,
  "Lines": [...same Line shape as OrderSend...],
  "Slices": [], "RewardValue": 0, "DiscountList": [],
  "Tip": 10.6,
  "CheckTiming": true,                    // optional
  "TimedAt": "2026-05-08T17:15:00"        // optional, paired with CheckTiming
}
```

Response:
```json
{
  "DeliveryCharge": 7.00,
  "Subtotal":       52.98,
  "Discount":       0,
  "Tax":            5.46,
  "Tip":            10.6,
  "Total":          69.04,
  "RewardValue":    0,
  "MaxRewardValue": 0,
  "Lines": [
    {"Pos": 0, "BasePrice": 31.99, "DiscPrice": 31.99, "Qty": 1, "FlightPos": -1},
    {"Pos": 1, "BasePrice": 13.99, "DiscPrice": 13.99, "Qty": 1, "FlightPos": -1}
  ],
  "AgeRestricted": false,
  "PickupEarly":   false,
  "AsPending":     false,
  "Coupons":       []
}
```

`CheckTiming`+`TimedAt` are optional — present once the user picks a
scheduled slot. Without them, server prices for ASAP.

### `GET /api/OrderListPending` — active orders for caller
- Returns **404** when there are no pending orders.
- Returns **200** with an **array** of pending-order summaries while one
  is in progress. Same shape as `OrderList/{page}/{count}` entries
  (already documented).

### `GET /api/OrderListItem/{order_id}` — full detail of one order
Confirmed return shape (single object):

```json
{
  "ID": <int>, "Nightly": <int>, "OrderDate": "2026-05-08T17:15:00",
  "Store": 381, "Building": <int>, "BuildingName": "Most Recent",
  "Delivery": true, "DelType": "CAR",
  "Status": 1, "StatusCode": "Received",
  "Review": "Never", "Comments": true,
  "DeliveryCharge": 7.00, "Subtotal": 52.98, "Discount": 0,
  "AppliedRewards": 0, "Tax": 5.46, "Total": 58.44,
  "GiftValue": false, "RewardPoints": 0, "TipTime": 0,
  "ShareURL": "",
  "Lines": [...same line shape with denormalized CatName/SizeName/Name...]
}
```

`Total` here = `Subtotal + DeliveryCharge + Tax` — note the **tip is
NOT included** in this `Total` (the captured order had a $10.60 tip
that doesn't appear in OrderListItem.Total = 58.44, despite OrderSend
having received `Tip: 10.6`). The OrderSend `Payments[0].Base` matches
this `Total` exactly. Tip presumably charged separately at delivery
time (`TipTime`).

### `GET /api/AddressInfo/{building_id}` — building lookup by ID (NEW)
Different shape from the `POST /api/AddressInfo` we already documented
(that one geocodes a freeform address). The **GET** form takes the
Building ID in the path and returns the canonical address row:

```http
GET /api/AddressInfo/<building_id>
```
```json
[{
  "Building":     <int>,
  "Store":        381,
  "DroneStore":   -1,
  "DroneLikely":  false,
  "Address":      "<street>",
  "Unit":         "",
  "City":         "Mercer Island",
  "State":        "WA",
  "Zip":          "98040",
  "Allow":        true,
  "Extra":        0
}]
```

Returns an array (always length 1 for a valid Building). Useful for
re-fetching the routing/store assignment of a saved building without
geocoding.

### Gaps still open after this capture

- **`/api/PaymentMethods` was NEVER called.** The saved-card list
  surfaced in the checkout dropdown, but no separate XHR fetched it
  *during the order flow*. **RESOLVED** in a follow-up navigation —
  see "StoredCredit / RewardCard / StoredCoupons" below.

- **No cancel-order endpoint exists** in the consumer UI (confirmed by
  user inspecting the order page). So `cancel_order` is out of scope
  unless we find an admin/CSR-only endpoint.

- **No CSRF / idempotency headers** observed — auth cookie alone is
  enough. That's good for the MCP wrapper but slightly worrying for
  retry semantics: if a submit times out, retrying could double-order.
  The MCP `place_order` should fingerprint the cart (Lines+Building+Tip
  hash) and check `OrderListPending` before retrying on transient
  errors.


## StoredCredit / RewardCard / StoredCoupons — CONFIRMED (2026-05-08)

Captured by navigating to the Account → Payment Methods page and
clicking Edit. None of these fire during the regular order flow —
the saved-card dropdown at checkout is populated from a SPA cache
seeded earlier (probably at login or first account page visit).

### `GET /api/StoredCredit` — saved credit cards
**Auth required.** Returns an **array** of saved cards:

```json
[{
  "ID":       <int>,             // == OrderSend Payments[].Account
  "Type":     "Visa",            // brand: Visa / MasterCard / Amex / Discover
  "LastFour": "4242",            // string, may have leading zeros
  "Name":     "<cardholder>",    // string, may include spaces
  "Expire":   "12/2030",         // "MM/YYYY"
  "Zip":      "98040",           // billing zip
  "Primary":  true,              // default for new orders
  "Delivery": true,              // usable for delivery orders
  "Pickup":   false,             // usable for pickup orders
  "Gift":     false,             // usable for gift orders
  "Buildings":[<building_id>...],// allowed delivery buildings; empty = all
  "NeedsCCV": false              // true => prompt CVV on each use
}]
```

#### Field notes
- `ID` is the same opaque token used on `OrderSend`'s
  `Payments[].Account`. This endpoint is the missing link from card
  metadata → that integer.
- `Type` is the brand. Strings observed: `"Visa"`. Other brands not
  yet sampled but the field is presumably the standard four.
- `LastFour` is a **string**, not int — preserves leading zeros.
- `Buildings[]` is per-card allow-list. Empty/missing presumably means
  "any". Useful gate for `place_order` validation: refuse to use a card
  whose `Buildings` doesn't include the chosen `Building` (or warn).
- `Delivery`/`Pickup`/`Gift` are independent eligibility flags. A
  delivery-only card on a pickup order should be rejected client-side
  before we even hit `OrderSend/verify`.
- `NeedsCCV` — if true, the UI prompts for CVV. The CVV does **not**
  appear to flow on `OrderSend.Payments[]` in our capture (no `CCV`
  field present). Likely sent on a separate verification call we
  haven't exercised, or as an extra field on `Payments[]` only when
  required. **TODO:** confirm by adding a card with `NeedsCCV=true`
  and reordering.
- No `Add card` / `Update card` / `Delete card` endpoints captured yet.
  The edit page may PUT to `/api/StoredCredit/{id}` and POST to
  `/api/StoredCredit` by analogy with AddressName, but unconfirmed.
  (The current capture only opened the edit form, didn't save.)

### `GET /api/RewardCard` — Pagliacci Rewards balance
**Auth required.** Returns a single object:

```json
{
  "CardNumber":       "<19-digit:str>",  // rewards card account id
  "MemberSince":      "2020-01-01T00:00:00",
  "Points":           0,                 // current point balance
  "PointsUntilReward":0,                 // points until next reward $
  "Value":            7.42,              // redeemable $ available now
  "ValueAsPoints":    742,               // Value expressed as points
  "PointsExpire":     "2025-05-08T00:00:00-07:00",  // next expiry date
  "ExpiresSoon": [                       // points expiring per month
    {"Month": 4, "Year": 2027, "Points": 480, "Value": 4.80},
    {"Month": 5, "Year": 2027, "Points": 262, "Value": 2.62}
  ]
}
```

This is the source for `RewardValue` on `OrderSend` — the user can
redeem up to `Value` dollars on a single order. `OrderPrice` echoes
`MaxRewardValue` which presumably equals (or is capped below) this.

### `GET /api/StoredCoupons` — saved coupons
**Auth required.** **404** when the user has none (this account had
none, so shape unknown). By analogy with `OrderListPending` (also
404=none, 200=array), this is presumably an array when populated.

### MCP tool plan (Phase B follow-up — UNBLOCKED)
- `list_my_payment_methods()` → `GET /api/StoredCredit`. Returns
  scrubbed view: id, brand, last4, name, expiry, primary, delivery,
  pickup, allowed_buildings, needs_ccv. Skip CardNumber (we never get
  it; just to be explicit).
- `get_my_rewards()` → `GET /api/RewardCard`. Returns value, points,
  expiry, expiring-soon breakdown.
- `list_my_coupons()` → `GET /api/StoredCoupons`. 404 → empty list.
- All three should be cached per-session like `_buildings_cache`,
  refreshed on demand and after a successful `place_order`.


## StoredCredit CRUD — CONFIRMED (2026-05-08)

Captured by adding, editing, and deleting a real test card. Pagliacci
uses **proper PCI tokenization**: the raw PAN only goes to a separate
`tokenizer.pagliacci.com` host, which returns an opaque token. The CMS
proper (`pag-api.azurewebsites.net`) only ever sees the token, never
the card number.

### `POST https://tokenizer.pagliacci.com/api/CreateToken` — tokenize PAN
**Different host** (`tokenizer.pagliacci.com`, not pag-api). Sent
**before** the StoredCredit POST.

```http
POST https://tokenizer.pagliacci.com/api/CreateToken?code=<uuid>
Content-Type: application/json
Origin: https://www.pagliacci.com
```
```json
{
  "cardNumber":      "<PAN:str>",
  "expirationYear":  2030,
  "expirationMonth": 5,
  "storeId":         10
}
```

Response 200:
```json
{
  "success":      true,
  "token":        "<19-digit:str>",   // -> StoredCredit.Account
  "lastFour":     "<4-digit:str>",
  "vendor":       "MC",               // -> StoredCredit.CardType
  "errorMessage": null
}
```

#### Notes
- `code` query param is a per-page UUID (looks session-scoped). Source
  not yet identified — may be embedded in the page HTML or a separate
  bootstrap call. **TODO** if we ever expose this server-side.
- `storeId: 10` looks like a fixed Pagliacci internal merchant id, not
  the user's local store. Same value across captures.
- `vendor` strings observed: `"MC"`. Other expected: `"VISA"`, `"AMEX"`,
  `"DISC"` (analogy with the GET StoredCredit `Type` field's full names
  — note these are abbreviated here).
- On failure, `success:false` + `errorMessage:str` (not exercised).

### `POST /api/StoredCredit` — save tokenized card
Called **after** CreateToken. The CMS never sees the raw PAN — only
the token from step 1.

```json
{
  "Account":   "<token from CreateToken>",
  "Name":      "<cardholder>",
  "Expire":    "01/2031",          // "MM/YYYY" string
  "Zip":       "98040",
  "CCV":       "<3-4 digit:str>",  // one-shot; not stored
  "Primary":   false,
  "Format":    "Token",            // tells server Account is a token
  "CardType":  "MC",               // brand abbrev from CreateToken.vendor
  "LastFour":  "1111"              // from CreateToken.lastFour
}
```

Response **201 Created** with empty body. The new card's integer `ID`
is *not* returned; need to refresh `GET /api/StoredCredit` to pick it
up. (Compare AddressName which also doesn't return the new ID.)

#### Notes
- `Format: "Token"` is required — without it the server presumably
  expects `Account` to be a raw PAN, which we should never send.
- `CCV` is sent at creation time only; subsequent uses don't re-send
  CCV unless `NeedsCCV: true` is later set on the row.
- `Primary: true` would make this the new default and (presumably)
  un-primary the previous default.
- No `Delivery`/`Pickup`/`Gift`/`Buildings` in the create body — they
  default server-side (observed defaults: Delivery=true, Pickup=false
  in the GET response after add).

### `PUT /api/StoredCredit/{id}` — update existing card (partial)
```http
PUT /api/StoredCredit/1000001
```
```json
{
  "Expire":  "01/2031",
  "Zip":     "98040",
  "Primary": false
}
```

**200** on success, no body. Only **partial fields** observed in the
UI's PUT — `Expire`, `Zip`, `Primary`. The captured PUT didn't include
`Delivery`/`Pickup`/`Gift`/`Buildings`/`Name`/`CardType`/`LastFour`/
`Account`. Hypothesis (consistent with AddressName behavior): only
`Expire`, `Zip`, `Primary` are user-mutable; brand/last4/token are
immutable post-create; eligibility flags & buildings may be admin-only
or controlled via separate endpoints. **Need a deliberate test** that
toggles Pickup to confirm whether it ever surfaces in the PUT body.

### `DELETE /api/StoredCredit/{id}` — remove card
```http
DELETE /api/StoredCredit/1000001
```
**200** on success, no body. Path-segment `id`, no query params.
Identical pattern to `DELETE /api/AddressName/{id}`. Works on
non-primary cards; behavior on the primary card not tested (would
likely 4xx unless another card exists or no orders depend on it).

### MCP tool plan — payment CRUD (Phase B+)
**Strong recommendation: only ship the read-only and DELETE tools.**
- ✅ `list_my_payment_methods()` — GET, safe.
- ✅ `delete_payment_method(payment_id)` — DELETE, safe.
- ⚠️ `update_payment_method(...)` — PUT. Edit existing cards (Expire/
  Zip/Primary). Safe-ish but limited utility; ship if asked.
- ❌ **DO NOT ship `add_payment_method`.** Adding a card requires the
  raw PAN + CCV to flow through the MCP, which means typing those into
  chat — they then live in conversation logs forever. Even though the
  PCI-isolated tokenizer subdomain protects Pagliacci's side, *we*
  would be exfiltrating cardholder data into our LLM logs. The
  pagliacci.com web UI is the right place to add cards.


## Customer profile — CONFIRMED (2026-05-08)

### `GET /api/Customer/{customer_id}` — user profile
**Auth required.** Fired when navigating into the Account page.

```json
{
  "ID":                <int>,           // customer_id (path-segment)
  "Phone":             "<10-digit:str>",
  "Email":             "<email>",
  "Name":              "<full name>",
  "Condiment":         "CP",            // default condiment code (e.g. "CP" = crushed pepper)
  "LastMethod":        "DELIVERY",      // "DELIVERY" | "PICKUP"
  "LastPickupStore":   381,             // most-recent pickup store id
  "LastPickupStore2":  245,             // 2nd-most-recent pickup store
  "LastBuilding":      <building_id>,   // most-recent delivery building
  "LastTempBuilding":  <building_id>,   // most-recent one-shot delivery address
  "PreferredBuilding": -1,              // -1 = none set
  "PreferredStore":    -1,              // -1 = none set
  "OrderCount":        262              // lifetime orders
}
```

The `customer_id` itself comes from somewhere we haven't pinned — likely
the auth/session bootstrap or a cookie. A `whoami` MCP tool could
expose this profile, but `OrderCount` plus name/email/phone is mildly
PII so we'd want to gate exposure behind explicit user request.

### MCP tool plan
- `get_my_profile()` → wraps this. Returns scrubbed dict (skip
  internal Customer ID by default; expose phone/email/name only when
  asked).

