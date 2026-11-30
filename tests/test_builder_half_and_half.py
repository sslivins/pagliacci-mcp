"""Tests for pagliacci.builder.build_half_and_half().

Builds an OrderLine with both Side1 and Side2 populated. Wire shape was
captured live 2026-05-06 — see
``tests/fixtures/order_price_half_and_half_origcheese_pep_brooklyn.json``
and the "Half-and-half (Side2) — CONFIRMED" section in docs/api-recon.md.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from pagliacci.builder import build_half_and_half
from pagliacci.exceptions import PagliacciError
from pagliacci.models import Menu, OrderLine

PIZZA_CAT = 1
SIZE_17 = 3
SIZE_13 = 2
ITEM_CHEESE = 69
ITEM_BROOKLYN = 114
TOP_PEPPERONI = 135
TOP_MUSHROOMS = 132
TOP_MOZZARELLA = 145

# Calzone has TwoSides=True too — useful for cross-category negative tests.
CALZONE_CAT = 46
ITEM_CALZONE = 3303

FIXTURE = (
    pathlib.Path(__file__).parent
    / "fixtures"
    / "order_price_half_and_half_origcheese_pep_brooklyn.json"
)


@pytest.fixture(scope="module")
def menu(menu_cache_raw) -> Menu:
    return Menu.from_raw(menu_cache_raw)


@pytest.fixture(scope="module")
def captured_line() -> dict:
    """The Lines[0] entry from the live OrderPrice POST capture."""
    body = json.loads(FIXTURE.read_text())
    return body["request"]["Lines"][0]


# --- happy-path: matches the captured wire body ---------------------------


def test_matches_captured_wire_body(menu: Menu, captured_line: dict) -> None:
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size='17"',
        side1_add=["Pepperoni"],
    )
    assert isinstance(line, OrderLine)
    # Compare the wire-shaped dump to the live capture, field-by-field.
    dumped = line.model_dump(exclude_none=True)
    assert dumped["Cat"] == captured_line["Cat"] == PIZZA_CAT
    assert dumped["Size"] == captured_line["Size"] == SIZE_17
    assert dumped["Qty"] == captured_line["Qty"] == 1
    assert dumped["Side1"]["MenuItem"] == captured_line["Side1"]["MenuItem"]
    assert dumped["Side1"]["Toppings"] == captured_line["Side1"]["Toppings"]
    assert dumped["Side2"]["MenuItem"] == captured_line["Side2"]["MenuItem"]
    assert dumped["Side2"]["Toppings"] == captured_line["Side2"]["Toppings"]
    assert dumped["Globals"] == captured_line["Globals"] == []
    assert dumped["Modifiers"] == captured_line["Modifiers"] == []


# --- happy-path basics ----------------------------------------------------


def test_resolve_by_id(menu: Menu) -> None:
    line = build_half_and_half(
        menu,
        side1_item=ITEM_CHEESE,
        side2_item=ITEM_BROOKLYN,
        size=SIZE_17,
    )
    assert line.Cat == PIZZA_CAT
    assert line.Size == SIZE_17
    assert line.Side1.MenuItem == ITEM_CHEESE
    assert line.Side2.MenuItem == ITEM_BROOKLYN
    assert line.Side1.Toppings == []
    assert line.Side2.Toppings == []


def test_no_toppings_emits_empty_lists(menu: Menu) -> None:
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size='17"',
    )
    assert line.Side1.Toppings == []
    assert line.Side2.Toppings == []


def test_qty_passes_through(menu: Menu) -> None:
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size='17"',
        qty=2,
    )
    assert line.Qty == 2


def test_default_size_when_omitted(menu: Menu) -> None:
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size=None,
    )
    pizza_cat = next(c for c in menu.Categories if c.ID == PIZZA_CAT)
    expected = pizza_cat.DefaultSize or pizza_cat.Sizes[0].ID
    assert line.Size == expected


# --- per-side topping wire emission ---------------------------------------


def test_side1_add_only_does_not_touch_side2(menu: Menu) -> None:
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size='17"',
        side1_add=["Pepperoni"],
    )
    assert line.Side1.Toppings == [TOP_PEPPERONI]
    assert line.Side2.Toppings == []


def test_side2_add_only_does_not_touch_side1(menu: Menu) -> None:
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size='17"',
        side2_add=["Mushrooms"],
    )
    assert line.Side1.Toppings == []
    assert line.Side2.Toppings == [TOP_MUSHROOMS]


def test_per_side_remove_add_extra_independent(menu: Menu) -> None:
    # Wire-order convention (per side): removes, adds, extras.
    line = build_half_and_half(
        menu,
        side1_item="Original Cheese",
        side2_item="Brooklyn Bridge",
        size='17"',
        side1_remove=["Mozzarella"],
        side1_add=["Mushrooms"],
        side1_extra=["Pepperoni"],
        side2_add=["Pepperoni"],
    )
    assert line.Side1.Toppings == [
        -TOP_MOZZARELLA,
        TOP_MUSHROOMS,
        TOP_PEPPERONI,
        TOP_PEPPERONI,
    ]
    assert line.Side2.Toppings == [TOP_PEPPERONI]


# --- error cases ----------------------------------------------------------


def test_unknown_side1_item_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="item not found"):
        build_half_and_half(
            menu,
            side1_item="Definitely Not A Pizza",
            side2_item="Brooklyn Bridge",
            size='17"',
        )


def test_unknown_side2_item_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="item not found"):
        build_half_and_half(
            menu,
            side1_item="Original Cheese",
            side2_item="Definitely Not A Pizza",
            size='17"',
        )


def test_mixed_categories_rejected(menu: Menu) -> None:
    # Pizza item on Side1, Calzone item on Side2 — SPA never offers this; reject.
    with pytest.raises(PagliacciError, match="same category"):
        build_half_and_half(
            menu,
            side1_item=ITEM_CHEESE,
            side2_item=ITEM_CALZONE,
            size='17"',
        )


def test_non_two_sides_category_rejected(menu: Menu) -> None:
    # If a category has TwoSides=False, half-and-half isn't supported.
    # Find any non-TwoSides category with at least one item, if one exists.
    bad_cat = next(
        (c for c in menu.Categories if not c.TwoSides and len(c.Items) >= 2),
        None,
    )
    if bad_cat is None:
        pytest.skip("no non-TwoSides category with ≥2 items in fixture")
    items = bad_cat.Items
    with pytest.raises(PagliacciError, match="TwoSides"):
        build_half_and_half(
            menu,
            side1_item=items[0].ID,
            side2_item=items[1].ID,
            size=None,
        )


def test_unknown_size_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="size"):
        build_half_and_half(
            menu,
            side1_item="Original Cheese",
            side2_item="Brooklyn Bridge",
            size="42-inch",
        )


def test_unknown_topping_on_side1_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="topping"):
        build_half_and_half(
            menu,
            side1_item="Original Cheese",
            side2_item="Brooklyn Bridge",
            size='17"',
            side1_add=["Unobtainium"],
        )


def test_unknown_topping_on_side2_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="topping"):
        build_half_and_half(
            menu,
            side1_item="Original Cheese",
            side2_item="Brooklyn Bridge",
            size='17"',
            side2_add=["Unobtainium"],
        )


def test_remove_non_default_on_side1_raises(menu: Menu) -> None:
    # Pepperoni isn't part of Original Cheese's default toppings.
    with pytest.raises(PagliacciError, match="not a default"):
        build_half_and_half(
            menu,
            side1_item="Original Cheese",
            side2_item="Brooklyn Bridge",
            size='17"',
            side1_remove=["Pepperoni"],
        )


def test_qty_zero_or_negative_rejected(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="qty"):
        build_half_and_half(
            menu,
            side1_item="Original Cheese",
            side2_item="Brooklyn Bridge",
            size='17"',
            qty=0,
        )
