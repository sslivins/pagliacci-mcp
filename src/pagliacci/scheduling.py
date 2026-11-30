"""Scheduled / future delivery + pickup slot enumeration.

Pagliacci offers a 15-minute grid of future ordering windows. The
website surfaces this through two endpoints:

* ``GET /api/TimeWindowDays/{store}/{DEL|PICK}`` — which calendar
  dates have any open windows for the given store and order type.
  Returns a list of day descriptors with at least ``Date`` (a
  ``YYYY-MM-DDTHH:MM:SS`` naive ISO-8601 string in store-local time)
  and ``Available`` (``bool``).
* ``GET /api/TimeWindows/{store}/{DEL|PICK}/{YYYYMMDD}`` — open slots
  for one day. Returns ``{"Allowed": ["2026-05-06T15:15:00", ...]}``
  — naive ISO-8601 store-local strings on 15-minute boundaries.

The values inside ``Allowed`` are the same strings that the website
later sends as the ``Timing`` field on ``POST /api/OrderSend`` when
``IsTimed`` is true. This module only reads time windows; it never calls
``OrderSend`` (see :mod:`pagliacci.submit`).
"""

from __future__ import annotations

import datetime as _dt
import logging
from typing import Any

from pagliacci.client import Client
from pagliacci.exceptions import PagliacciError

log = logging.getLogger("pagliacci.scheduling")

#: Slot grid (minutes). Pagliacci only offers 15-minute increments.
SLOT_GRID_MINUTES = 15


def _otype(delivery: bool) -> str:
    return "DEL" if delivery else "PICK"


def time_window_days(client: Client, store_id: int, *, delivery: bool) -> list[dict[str, Any]]:
    """Fetch the per-day availability descriptor for a store and order type.

    Returns the raw list as Pagliacci hands it back — typically one
    entry per upcoming day with ``Date`` and ``Available`` keys (plus
    ride-along fields). Caller decides how to interpret.
    """
    path = f"/api/TimeWindowDays/{store_id}/{_otype(delivery)}"
    log.debug("GET %s", path)
    resp = client.request("GET", path)
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"GET {path} returned {type(raw).__name__}, expected list"
        )
    return raw


def time_windows(
    client: Client, store_id: int, *, delivery: bool, date: _dt.date
) -> list[str]:
    """Fetch the open ``Allowed`` slot strings for a single day.

    Returns the raw ISO-8601 strings (e.g. ``"2026-05-06T15:15:00"``)
    in the order the API returned them. Returns an empty list if the
    day has no open windows.
    """
    path = f"/api/TimeWindows/{store_id}/{_otype(delivery)}/{date.strftime('%Y%m%d')}"
    log.debug("GET %s", path)
    resp = client.request("GET", path)
    body = resp.json()
    if not isinstance(body, dict):
        raise PagliacciError(
            f"GET {path} returned {type(body).__name__}, expected dict"
        )
    allowed = body.get("Allowed") or []
    if not isinstance(allowed, list):
        raise PagliacciError(
            f"GET {path} 'Allowed' field is {type(allowed).__name__}, expected list"
        )
    return [str(s) for s in allowed]


# --- slot value parsing / formatting --------------------------------------


class InvalidSlotError(PagliacciError):
    """The supplied ``scheduled_for`` slot string isn't a valid Pagliacci slot."""


def parse_slot(value: str) -> _dt.datetime:
    """Parse a Pagliacci slot string into a naive ``datetime``.

    Accepts ``YYYY-MM-DDTHH:MM`` or ``YYYY-MM-DDTHH:MM:SS`` — the
    naive store-local form returned by ``/api/TimeWindows``.

    Raises :class:`InvalidSlotError` if the value is timezone-aware,
    not a 15-minute multiple, or unparseable. We deliberately do NOT
    enforce "must be in the future" — timezone differences between
    the caller's machine and the store would produce false rejections,
    and the server validates this anyway at submit time.
    """
    if not isinstance(value, str) or not value:
        raise InvalidSlotError(
            f"slot must be a non-empty string, got {value!r}"
        )
    try:
        dt = _dt.datetime.fromisoformat(value)
    except ValueError as e:
        raise InvalidSlotError(
            f"slot {value!r} is not ISO-8601 (expected 'YYYY-MM-DDTHH:MM[:SS]'): {e}"
        ) from e
    if dt.tzinfo is not None:
        raise InvalidSlotError(
            f"slot {value!r} must be naive (store-local), no timezone suffix allowed"
        )
    if dt.minute % SLOT_GRID_MINUTES != 0 or dt.second != 0 or dt.microsecond != 0:
        raise InvalidSlotError(
            f"slot {value!r} must fall on a {SLOT_GRID_MINUTES}-minute boundary "
            "with zero seconds"
        )
    return dt


def normalize_slot(value: str) -> str:
    """Parse + canonicalize a slot string to ``YYYY-MM-DDTHH:MM:SS``.

    Pagliacci's ``OrderSend`` body wants the seconds-suffixed form.
    Accepts the shorter ``YYYY-MM-DDTHH:MM`` for caller convenience.
    """
    return parse_slot(value).strftime("%Y-%m-%dT%H:%M:%S")


def format_slot_label(value: str | _dt.datetime) -> str:
    """Render a slot as a human-friendly time-only label, e.g. ``"3:15 PM"``."""
    dt = value if isinstance(value, _dt.datetime) else parse_slot(value)
    label = dt.strftime("%I:%M %p").lstrip("0")
    return label


# --- high-level slot enumeration ------------------------------------------


def _parse_day_date(raw: Any) -> _dt.date | None:
    """Pull a ``date`` out of a ``TimeWindowDays`` entry's ``Date`` field."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return _dt.datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def list_open_slots(
    client: Client,
    store_id: int,
    *,
    delivery: bool,
    date: _dt.date | None = None,
) -> dict[str, Any]:
    """Return open windows for one day, plus a ``next_available_date`` hint.

    ``date`` defaults to today (store-local — same as the caller's
    machine for our single-tenant Seattle case).

    Shape::

        {
          "date": "2026-05-06",
          "delivery": True,
          "store_id": 12,
          "windows": [
            {"slot": "2026-05-06T15:15:00", "label": "3:15 PM"},
            ...
          ],
          # Only present when "windows" is empty AND a later open day exists:
          "next_available_date": "2026-05-07",
        }
    """
    if date is None:
        date = _dt.date.today()

    raw_slots = time_windows(client, store_id, delivery=delivery, date=date)
    windows = [
        {"slot": s, "label": format_slot_label(s)}
        for s in raw_slots
        # Defensively skip anything we can't parse rather than 500 the tool.
        if _safe_parseable(s)
    ]

    out: dict[str, Any] = {
        "date": date.isoformat(),
        "delivery": delivery,
        "store_id": store_id,
        "windows": windows,
    }
    if not windows:
        next_date = _next_available_date(client, store_id, delivery=delivery, after=date)
        if next_date is not None:
            out["next_available_date"] = next_date.isoformat()
    return out


def _safe_parseable(slot: str) -> bool:
    try:
        parse_slot(slot)
    except InvalidSlotError:
        log.warning("dropping unparseable slot %r from time_windows response", slot)
        return False
    return True


def _next_available_date(
    client: Client, store_id: int, *, delivery: bool, after: _dt.date
) -> _dt.date | None:
    """Find the earliest day strictly after ``after`` that has any open slots.

    Uses the cheap ``TimeWindowDays`` endpoint — does not expand each day
    unless it claims to be ``Available``.
    """
    try:
        days = time_window_days(client, store_id, delivery=delivery)
    except PagliacciError as e:
        log.warning("could not look up next_available_date: %s", e)
        return None
    candidates: list[_dt.date] = []
    for entry in days:
        if not isinstance(entry, dict):
            continue
        if entry.get("Available") is False:
            continue
        d = _parse_day_date(entry.get("Date"))
        if d is None or d <= after:
            continue
        candidates.append(d)
    return min(candidates) if candidates else None


__all__ = [
    "InvalidSlotError",
    "SLOT_GRID_MINUTES",
    "format_slot_label",
    "list_open_slots",
    "normalize_slot",
    "parse_slot",
    "time_window_days",
    "time_windows",
]
