"""Saved-buildings (delivery address book) endpoints.

The address book is two endpoints' worth of surface:

* ``GET    /api/AddressName``                — list saved buildings
* ``POST   /api/AddressInfo``                — geocode + delivery-zone
  validation. Returns the integer ``Building`` ID for an address (or 404
  if the address isn't in any store's delivery zone).
* ``POST   /api/AddressName``                — attach a friendly name to
  a Building from ``AddressInfo`` (i.e. *create* a saved address).
* ``PUT    /api/AddressName``                — update an existing saved
  address. Only ``Name`` / ``Instructions`` / ``DroneInstructions`` /
  ``Primary`` are mutable post-create; the street/city/zip themselves
  are not editable through this endpoint.
* ``DELETE /api/AddressName/{building_id}``  — remove a saved address.

The ``Building`` integer is server-assigned at geocode time and is the
only stable handle for an address — it's what
``price_cart(delivery=True, delivery_building=...)`` expects.

Exactly one entry per account has ``Primary=True``. Setting
``Primary=True`` on a different building demotes the previous primary;
the API enforces the singleton.

Wire shape on POST/PUT bodies (same for both)::

    {"Building": 100003,
     "Name": "Home",
     "Instructions": "Leave at door.",
     "DroneInstructions": "",
     "Primary": false}
"""

from __future__ import annotations

import logging

from pagliacci.client import Client
from pagliacci.exceptions import OutOfDeliveryAreaError, PagliacciError
from pagliacci.models import Building

log = logging.getLogger("pagliacci.buildings")

ADDRESS_NAME_PATH = "/api/AddressName"
ADDRESS_INFO_PATH = "/api/AddressInfo"


# --- read ---------------------------------------------------------------


def list_buildings(client: Client) -> list[Building]:
    """Fetch the signed-in customer's saved delivery buildings."""
    log.debug("GET %s", ADDRESS_NAME_PATH)
    resp = client.request("GET", ADDRESS_NAME_PATH)
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"GET {ADDRESS_NAME_PATH} returned {type(raw).__name__}, expected list"
        )
    return [Building.model_validate(b) for b in raw]


def primary_building(buildings: list[Building]) -> Building | None:
    """Return the entry flagged ``Primary=True``, or None if absent."""
    for b in buildings:
        if b.Primary:
            return b
    return None


# --- geocode + zone check ----------------------------------------------


def lookup_address(
    client: Client,
    address: str,
    zip_code: str,
    *,
    unit: str = "",
) -> list[Building]:
    """Geocode an address and return the matching delivery building(s).

    Hits ``POST /api/AddressInfo``. Returns one ``Building`` per geocode
    match — usually a single entry, but the upstream allows multiple
    (e.g. apartment buildings with units). The returned ``Building.Building``
    integer is server-assigned and is what ``add_building`` requires.

    Raises :class:`OutOfDeliveryAreaError` when the address isn't in any
    store's delivery zone (the API returns 404 in that case).
    """
    body = {"Address": address, "Unit": unit, "Zip": zip_code}
    log.debug("POST %s addr=%r zip=%s unit=%r", ADDRESS_INFO_PATH, address, zip_code, unit)
    try:
        resp = client.request("POST", ADDRESS_INFO_PATH, json=body)
    except PagliacciError as e:
        msg = str(e)
        if " 404" in msg or "HTTP 404" in msg:
            raise OutOfDeliveryAreaError(
                f"address not in any delivery zone: {address!r}, {zip_code}"
            ) from e
        raise
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"POST {ADDRESS_INFO_PATH} returned {type(raw).__name__}, expected list"
        )
    return [Building.model_validate(b) for b in raw]


# --- write --------------------------------------------------------------


def _name_body(
    building_id: int,
    name: str,
    instructions: str,
    drone_instructions: str,
    primary: bool,
) -> dict[str, object]:
    return {
        "Building": building_id,
        "Name": name,
        "Instructions": instructions,
        "DroneInstructions": drone_instructions,
        "Primary": primary,
    }


def add_building(
    client: Client,
    building_id: int,
    name: str,
    *,
    instructions: str = "",
    drone_instructions: str = "",
    primary: bool = False,
) -> None:
    """Attach a friendly name to a previously-looked-up Building.

    ``building_id`` must come from :func:`lookup_address` — it's the
    server-assigned integer for the geocoded address. The same ID is
    later passed to ``price_cart(delivery_building=...)``.

    Setting ``primary=True`` makes this the new default delivery address
    and the API demotes whichever entry was primary before.
    """
    body = _name_body(building_id, name, instructions, drone_instructions, primary)
    log.debug(
        "POST %s building=%s name=%r primary=%s",
        ADDRESS_NAME_PATH, building_id, name, primary,
    )
    client.request("POST", ADDRESS_NAME_PATH, json=body)


def update_building(
    client: Client,
    building_id: int,
    name: str,
    *,
    instructions: str = "",
    drone_instructions: str = "",
    primary: bool = False,
) -> None:
    """Update name / instructions / primary on an existing saved address.

    Street / city / zip are NOT editable through this endpoint — the
    Pagliacci UI itself instructs users to delete and re-create. Only
    the four fields above ride on the wire.
    """
    body = _name_body(building_id, name, instructions, drone_instructions, primary)
    log.debug(
        "PUT %s building=%s name=%r primary=%s",
        ADDRESS_NAME_PATH, building_id, name, primary,
    )
    client.request("PUT", ADDRESS_NAME_PATH, json=body)


def delete_building(client: Client, building_id: int) -> None:
    """Remove a saved address by Building ID.

    Works regardless of whether the address is primary — callers should
    set a different primary first if they care about the resulting state.
    """
    path = f"{ADDRESS_NAME_PATH}/{building_id}"
    log.debug("DELETE %s", path)
    client.request("DELETE", path)


__all__: list[str] = [
    "list_buildings",
    "primary_building",
    "lookup_address",
    "add_building",
    "update_building",
    "delete_building",
    "Building",
]
