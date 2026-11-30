"""Unit tests for ``pagliacci.scheduling``."""

from __future__ import annotations

import datetime as _dt

import pytest

from pagliacci.scheduling import (
    InvalidSlotError,
    format_slot_label,
    list_open_slots,
    normalize_slot,
    parse_slot,
    time_window_days,
    time_windows,
)


# --- parse_slot ----------------------------------------------------------


def test_parse_slot_naive_with_seconds() -> None:
    dt = parse_slot("2026-05-06T15:15:00")
    assert dt == _dt.datetime(2026, 5, 6, 15, 15)
    assert dt.tzinfo is None


def test_parse_slot_naive_without_seconds() -> None:
    dt = parse_slot("2026-05-06T15:15")
    assert dt == _dt.datetime(2026, 5, 6, 15, 15)


def test_parse_slot_rejects_timezone_aware() -> None:
    with pytest.raises(InvalidSlotError, match="must be naive"):
        parse_slot("2026-05-06T15:15:00Z")
    with pytest.raises(InvalidSlotError, match="must be naive"):
        parse_slot("2026-05-06T15:15:00-08:00")


def test_parse_slot_rejects_non_15_minute_boundary() -> None:
    for bad in ("2026-05-06T15:13:00", "2026-05-06T15:07:00", "2026-05-06T15:00:30"):
        with pytest.raises(InvalidSlotError, match="15-minute boundary"):
            parse_slot(bad)


def test_parse_slot_accepts_all_quarter_hours() -> None:
    for m in (0, 15, 30, 45):
        parse_slot(f"2026-05-06T15:{m:02d}:00")


def test_parse_slot_rejects_garbage() -> None:
    with pytest.raises(InvalidSlotError):
        parse_slot("not a date")
    with pytest.raises(InvalidSlotError):
        parse_slot("")


# --- normalize_slot ------------------------------------------------------


def test_normalize_slot_adds_seconds() -> None:
    assert normalize_slot("2026-05-06T15:15") == "2026-05-06T15:15:00"


def test_normalize_slot_preserves_canonical() -> None:
    assert normalize_slot("2026-05-06T15:15:00") == "2026-05-06T15:15:00"


# --- format_slot_label --------------------------------------------------


def test_format_slot_label_strips_leading_zero() -> None:
    assert format_slot_label("2026-05-06T15:15:00") == "3:15 PM"
    assert format_slot_label("2026-05-06T09:00:00") == "9:00 AM"
    assert format_slot_label("2026-05-06T00:30:00") == "12:30 AM"


# --- HTTP wrappers (mocked) ---------------------------------------------


def test_time_window_days_returns_list(httpx_mock) -> None:
    from pagliacci.client import DEFAULT_BASE_URL, Client

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindowDays/12/DEL",
        json=[{"Date": "2026-05-06T00:00:00", "Available": True}],
    )
    c = Client(customer_id="x", auth_token="t", store_id=12)
    out = time_window_days(c, 12, delivery=True)
    assert isinstance(out, list)
    assert out[0]["Available"] is True


def test_time_windows_returns_allowed_strings(httpx_mock) -> None:
    from pagliacci.client import DEFAULT_BASE_URL, Client

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/12/DEL/20260506",
        json={"Allowed": ["2026-05-06T15:00:00", "2026-05-06T15:15:00"]},
    )
    c = Client(customer_id="x", auth_token="t", store_id=12)
    out = time_windows(c, 12, delivery=True, date=_dt.date(2026, 5, 6))
    assert out == ["2026-05-06T15:00:00", "2026-05-06T15:15:00"]


def test_time_windows_pickup_uses_pick_path(httpx_mock) -> None:
    from pagliacci.client import DEFAULT_BASE_URL, Client

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/12/PICK/20260506",
        json={"Allowed": []},
    )
    c = Client(customer_id="x", auth_token="t", store_id=12)
    assert time_windows(c, 12, delivery=False, date=_dt.date(2026, 5, 6)) == []


# --- list_open_slots -----------------------------------------------------


def test_list_open_slots_assembles_windows(httpx_mock) -> None:
    from pagliacci.client import DEFAULT_BASE_URL, Client

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/12/DEL/20260506",
        json={
            "Allowed": [
                "2026-05-06T17:00:00",
                "2026-05-06T17:15:00",
                "2026-05-06T17:30:00",
            ]
        },
    )
    c = Client(customer_id="x", auth_token="t", store_id=12)
    out = list_open_slots(c, 12, delivery=True, date=_dt.date(2026, 5, 6))
    assert out["date"] == "2026-05-06"
    assert out["delivery"] is True
    assert out["store_id"] == 12
    slots = [w["slot"] for w in out["windows"]]
    assert slots == [
        "2026-05-06T17:00:00",
        "2026-05-06T17:15:00",
        "2026-05-06T17:30:00",
    ]
    assert out["windows"][0]["label"] == "5:00 PM"
    assert "next_available_date" not in out


def test_list_open_slots_empty_day_includes_next_available(httpx_mock) -> None:
    from pagliacci.client import DEFAULT_BASE_URL, Client

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/12/DEL/20260506",
        json={"Allowed": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindowDays/12/DEL",
        json=[
            {"Date": "2026-05-06T00:00:00", "Available": False},
            {"Date": "2026-05-07T00:00:00", "Available": True},
            {"Date": "2026-05-08T00:00:00", "Available": True},
        ],
    )
    c = Client(customer_id="x", auth_token="t", store_id=12)
    out = list_open_slots(c, 12, delivery=True, date=_dt.date(2026, 5, 6))
    assert out["windows"] == []
    assert out["next_available_date"] == "2026-05-07"


def test_list_open_slots_empty_day_no_next_available(httpx_mock) -> None:
    from pagliacci.client import DEFAULT_BASE_URL, Client

    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindows/12/DEL/20260506",
        json={"Allowed": []},
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/TimeWindowDays/12/DEL",
        json=[{"Date": "2026-05-06T00:00:00", "Available": False}],
    )
    c = Client(customer_id="x", auth_token="t", store_id=12)
    out = list_open_slots(c, 12, delivery=True, date=_dt.date(2026, 5, 6))
    assert out["windows"] == []
    assert "next_available_date" not in out
