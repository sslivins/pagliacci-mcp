"""Tests for pydantic models against the live MenuCache snapshot.

These are intentionally lightweight — the goal is to (a) prove the
schema parses real data and (b) lock in the wire-format invariants
that came out of Phase 0 recon.
"""

from __future__ import annotations

from typing import Any

import pytest

from pagliacci.models import (
    Category,
    Item,
    Menu,
    OrderLine,
    OrderRequest,
    PriceResult,
    Side,
)


# --- MenuCache parsing ----------------------------------------------------


def test_menu_parses_full_snapshot(menu_cache_raw: list[dict[str, Any]]) -> None:
    menu = Menu.from_raw(menu_cache_raw)
    assert len(menu.Categories) == len(menu_cache_raw)
    assert all(isinstance(c, Category) for c in menu.Categories)


def test_menu_allows_unknown_fields_on_category(
    menu_cache_raw: list[dict[str, Any]],
) -> None:
    raw = [{**menu_cache_raw[0], "FutureField": {"surprise": True}}]
    menu = Menu.from_raw(raw)
    assert menu.Categories[0].model_extra is not None
    assert menu.Categories[0].model_extra["FutureField"] == {"surprise": True}


def test_find_category_by_name_is_case_insensitive(
    menu_cache_raw: list[dict[str, Any]],
) -> None:
    menu = Menu.from_raw(menu_cache_raw)
    cat = menu.find_category_by_name("calzone")
    assert cat is not None
    assert cat.Name == "Calzone"


# --- Calzone-specific Phase 0 invariants ---------------------------------


@pytest.fixture(scope="module")
def calzone(menu_cache_raw: list[dict[str, Any]]) -> Category:
    menu = Menu.from_raw(menu_cache_raw)
    cat = menu.find_category_by_name("Calzone")
    assert cat is not None, "Calzone category missing from snapshot"
    return cat


def test_calzone_category_id_is_46(calzone: Category) -> None:
    assert calzone.ID == 46


def test_calzone_item_id_matches_menuitem_identity(calzone: Category) -> None:
    """Phase 0 invariant: Item.ID is the MenuItem value sent on the wire."""
    item = calzone.find_item(3303)
    assert item is not None
    assert item.ID == 3303


def test_calzone_parts_are_negative_ids(calzone: Category) -> None:
    """Phase 0 invariant: Parts encodes recipe defaults as negative IDs."""
    item = calzone.find_item(3303)
    assert item is not None
    assert item.Parts, "Calzone has a default recipe"
    assert all(p < 0 for p in item.Parts)


def test_calzone_base_price_lookup(calzone: Category) -> None:
    assert calzone.base_price(3303, 48) == 14.0


def test_pepperoni_is_doubleable(calzone: Category) -> None:
    """Phase 0 invariant: Topping.Double=True permits EXTRA (qty 2)."""
    pep = calzone.find_topping(320)
    assert pep is not None
    assert pep.Double is True


# --- Wire request shape ---------------------------------------------------


def test_side_toppings_default_empty() -> None:
    side = Side(MenuItem=3303)
    assert side.Toppings == []


def test_extra_topping_is_encoded_by_duplication() -> None:
    """REGULAR=one, EXTRA=duplicate. Frontend {id, quantity} is SPA-only."""
    side = Side(MenuItem=3303, Toppings=[320, 320])
    assert side.model_dump()["Toppings"] == [320, 320]


def test_remove_default_topping_uses_negative_id() -> None:
    side = Side(MenuItem=3303, Toppings=[-293])
    assert side.model_dump()["Toppings"] == [-293]


def test_orderrequest_round_trip_matches_known_good_payload() -> None:
    """The exact body that returned 200 OK in Phase 0 recon."""
    req = OrderRequest(
        Delivery=True,
        DelType="CAR",
        Building=100001,
        Lines=[
            OrderLine(
                Pos=0,
                Qty=1,
                Cat=46,
                Size=48,
                Side1=Side(MenuItem=3303, Toppings=[320, 290, -293]),
                Modifiers=[1609],
            ),
        ],
    )
    dumped = req.model_dump(exclude_none=True)
    assert dumped["Lines"][0]["Side1"]["Toppings"] == [320, 290, -293]
    assert dumped["Lines"][0]["Modifiers"] == [1609]
    assert dumped["Lines"][0]["Cat"] == 46
    assert dumped["Lines"][0]["Size"] == 48
    assert dumped["Building"] == 100001
    assert "Side2" not in dumped["Lines"][0]


# --- PriceResult tolerates anything ---------------------------------------


def test_price_result_accepts_unknown_fields() -> None:
    pr = PriceResult.model_validate(
        {
            "Total": 23.16,
            "SubTotal": 18.0,
            "Tax": 1.93,
            "DeliveryFee": 3.23,
            "SomeNewServerField": [1, 2, 3],
        }
    )
    assert pr.Total == 23.16
    assert pr.model_extra is not None
    assert pr.model_extra["SomeNewServerField"] == [1, 2, 3]


def test_item_with_no_parts_is_valid() -> None:
    Item.model_validate({"ID": 1, "Name": "Plain"})
