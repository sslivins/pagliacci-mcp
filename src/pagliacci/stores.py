"""Read-only access to the Pagliacci store directory.

``GET https://pag-api.azurewebsites.net/api/Store`` is unauthenticated —
it returns the full 24-store directory with addresses, hours, amenities,
and IP-geolocated delivery/pickup ETAs. No login, no zip-code parameter,
no auth header required.

Because of that, ``list_stores()`` works two ways:

* without a ``Client`` — issues a one-shot anonymous GET.
* with a ``Client`` — reuses its httpx session (the server tolerates the
  redundant ``authorization`` header).

``find_stores()`` is a pure in-memory filter. There is no zip→lat/lon
lookup here: the Pagliacci API doesn't expose a "near-me" search and
pulling in pgeocode for a 200MB dependency would be silly. Use
``GPS.Latitude`` / ``GPS.Longitude`` if you need distance math.
"""

from __future__ import annotations

import logging

import httpx

from pagliacci.client import (
    DEFAULT_BASE_URL,
    DEFAULT_USER_AGENT,
    DEFAULT_VERSION_NUM,
    Client,
)
from pagliacci.exceptions import PagliacciError
from pagliacci.models import Store

log = logging.getLogger("pagliacci.stores")

STORE_PATH = "/api/Store"


def _build_oneshot_http(
    *,
    base_url: str = DEFAULT_BASE_URL,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout: float = 30.0,
) -> httpx.Client:
    """Construct a short-lived httpx.Client for an anonymous /api/Store call.

    Broken out so tests can monkeypatch the transport.
    """
    return httpx.Client(
        base_url=base_url.rstrip("/"),
        timeout=timeout,
        headers={"user-agent": user_agent},
    )


def list_stores(*, client: Client | None = None) -> list[Store]:
    """Fetch the full Pagliacci store directory.

    If ``client`` is provided, the request is routed through ``client.request()``
    so retries and rate-limit hooks apply. Otherwise a fresh anonymous
    ``httpx.Client`` is used.
    """
    if client is not None:
        log.debug("GET %s via authenticated Client (auth header is ignored)", STORE_PATH)
        resp = client.request("GET", STORE_PATH)
        raw = resp.json()
    else:
        log.debug("GET %s anonymously", STORE_PATH)
        with _build_oneshot_http() as http:
            try:
                resp = http.get(
                    STORE_PATH, headers={"version-num": DEFAULT_VERSION_NUM}
                )
            except httpx.HTTPError as e:
                raise PagliacciError(f"/api/Store network error: {e}") from e
            if resp.status_code >= 400:
                raise PagliacciError(
                    f"GET {STORE_PATH} -> HTTP {resp.status_code}: {resp.text[:200]}"
                )
            raw = resp.json()

    if not isinstance(raw, list):
        raise PagliacciError(
            f"GET {STORE_PATH} returned {type(raw).__name__}, expected list"
        )
    return [Store.model_validate(s) for s in raw]


def find_stores(
    stores: list[Store],
    *,
    zip_code: str | None = None,
    city: str | None = None,
    name: str | None = None,
    state: str | None = None,
) -> list[Store]:
    """Pure in-memory filter over a previously-fetched store list.

    All comparisons are case-insensitive. ``zip_code`` and ``state`` are
    exact match; ``city`` is exact match (case-insensitive); ``name`` is
    a substring match against the store display name (e.g. "ballard"
    matches "Ballard Locks - Silsul").
    """
    out: list[Store] = list(stores)
    if zip_code is not None:
        out = [s for s in out if s.Zip == zip_code]
    if state is not None:
        needle = state.casefold()
        out = [s for s in out if s.State.casefold() == needle]
    if city is not None:
        needle = city.casefold()
        out = [s for s in out if s.City.casefold() == needle]
    if name is not None:
        needle = name.casefold().strip()
        out = [s for s in out if needle in s.Name.casefold()]
    return out


__all__: list[str] = ["list_stores", "find_stores", "Store"]
