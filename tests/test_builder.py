"""Tests for pagliacci.builder.build_pizza().

Pure function over a parsed Menu — no HTTP. Uses the live MenuCache snapshot
fixture so the test pizza ("Original Cheese", id=69, parts=[-145, -3560, -448])
exercises the same wire-format invariants documented in docs/api-recon.md.
"""

from __future__ import annotations

import pytest

from pagliacci.builder import build_half_and_half, build_pizza
from pagliacci.exceptions import PagliacciError
from pagliacci.models import Menu, OrderLine

# Pizza category sanity numbers from menu_cache.json snapshot:
#   Cat 1 "Pizza", sizes 1=11", 2=13", 3=17"
#   Item 69 "Original Cheese" parts=[-145 Mozzarella, -3560 Oregano, -448 Pizza Sauce]
#   Topping 135 Pepperoni Double=True; 132 Mushrooms Double=True
PIZZA_CAT = 1
ITEM_CHEESE = 69
SIZE_13 = 2
TOP_MOZZARELLA = 145
TOP_OREGANO = 3560
TOP_PEPPERONI = 135
TOP_MUSHROOMS = 132


@pytest.fixture(scope="module")
def menu(menu_cache_raw) -> Menu:
    return Menu.from_raw(menu_cache_raw)


# --- happy-path basics ----------------------------------------------------


def test_bare_build_uses_recipe_defaults(menu: Menu) -> None:
    line = build_pizza(menu, item="Original Cheese", size='13"')
    assert isinstance(line, OrderLine)
    assert line.Cat == PIZZA_CAT
    assert line.Size == SIZE_13
    assert line.Qty == 1
    assert line.Side1.MenuItem == ITEM_CHEESE
    # Empty Toppings = server applies item.Parts defaults.
    assert line.Side1.Toppings == []
    assert line.Side2 is None


def test_resolve_item_and_size_by_id(menu: Menu) -> None:
    line = build_pizza(menu, item=ITEM_CHEESE, size=SIZE_13)
    assert line.Cat == PIZZA_CAT
    assert line.Size == SIZE_13
    assert line.Side1.MenuItem == ITEM_CHEESE


def test_size_partial_match_strips_quotes(menu: Menu) -> None:
    # User-friendly: "13" should match the size named '13"'.
    line = build_pizza(menu, item="Original Cheese", size="13")
    assert line.Size == SIZE_13


def test_qty_passes_through(menu: Menu) -> None:
    line = build_pizza(menu, item="Original Cheese", size="13", qty=3)
    assert line.Qty == 3


# --- topping wire emission ------------------------------------------------


def test_add_regular_appends_topping_once(menu: Menu) -> None:
    line = build_pizza(menu, item="Original Cheese", size="13", add=["Pepperoni"])
    assert line.Side1.Toppings == [TOP_PEPPERONI]


def test_add_extra_doubles_topping(menu: Menu) -> None:
    line = build_pizza(menu, item="Original Cheese", size="13", extra=["Pepperoni"])
    assert line.Side1.Toppings == [TOP_PEPPERONI, TOP_PEPPERONI]


def test_extra_of_a_recipe_topping_adds_it_once(menu: Menu) -> None:
    # The recipe already has it once; a second entry would be "used too many times".
    line = build_pizza(menu, item="Original Cheese", size="13", extra=["Mozzarella"])
    assert line.Side1.Toppings == [TOP_MOZZARELLA]
    half = build_half_and_half(
        menu, side1_item="Original Cheese", side2_item="Original Cheese",
        size="13", side2_extra=["Mozzarella"],
    )
    assert half.Side2.Toppings == [TOP_MOZZARELLA]


def test_remove_default_emits_negative_id(menu: Menu) -> None:
    line = build_pizza(
        menu, item="Original Cheese", size="13", remove=["Mozzarella"]
    )
    assert line.Side1.Toppings == [-TOP_MOZZARELLA]


def test_remove_then_add_preserves_order_remove_first(menu: Menu) -> None:
    # Wire-order convention: removes first, then adds, then extras.
    line = build_pizza(
        menu,
        item="Original Cheese",
        size="13",
        remove=["Mozzarella"],
        add=["Mushrooms"],
        extra=["Pepperoni"],
    )
    assert line.Side1.Toppings == [
        -TOP_MOZZARELLA,
        TOP_MUSHROOMS,
        TOP_PEPPERONI,
        TOP_PEPPERONI,
    ]


def test_topping_resolution_by_id_works(menu: Menu) -> None:
    line = build_pizza(
        menu, item="Original Cheese", size="13", add=[TOP_PEPPERONI]
    )
    assert line.Side1.Toppings == [TOP_PEPPERONI]


def test_topping_name_match_is_case_insensitive(menu: Menu) -> None:
    line = build_pizza(menu, item="original cheese", size="13", add=["pepperoni"])
    assert line.Side1.MenuItem == ITEM_CHEESE
    assert line.Side1.Toppings == [TOP_PEPPERONI]


# --- error cases ----------------------------------------------------------


def test_unknown_item_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="item not found"):
        build_pizza(menu, item="Definitely Not A Pizza", size="13")


def test_unknown_size_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="size"):
        build_pizza(menu, item="Original Cheese", size="42-inch")


def test_unknown_topping_raises(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="topping"):
        build_pizza(menu, item="Original Cheese", size="13", add=["Unobtainium"])


def test_extra_on_non_double_topping_raises(menu: Menu) -> None:
    # Find a topping in the Pizza category whose Double flag is False.
    pizza_cat = next(c for c in menu.Categories if c.ID == PIZZA_CAT)
    non_double = next((t for t in pizza_cat.Toppings if not t.Double), None)
    if non_double is None:
        pytest.skip("no non-double topping in Pizza category to exercise this path")
    with pytest.raises(PagliacciError, match="EXTRA"):
        build_pizza(
            menu, item="Original Cheese", size="13", extra=[non_double.Name]
        )


def test_remove_non_default_topping_raises(menu: Menu) -> None:
    # Pepperoni is not in Original Cheese's Parts — can't "remove" what isn't there.
    with pytest.raises(PagliacciError, match="not a default"):
        build_pizza(
            menu, item="Original Cheese", size="13", remove=["Pepperoni"]
        )


def test_qty_zero_or_negative_rejected(menu: Menu) -> None:
    with pytest.raises(PagliacciError, match="qty"):
        build_pizza(menu, item="Original Cheese", size="13", qty=0)
    with pytest.raises(PagliacciError, match="qty"):
        build_pizza(menu, item="Original Cheese", size="13", qty=-1)


def test_default_size_when_omitted(menu: Menu) -> None:
    # When size is None, fall back to category DefaultSize if set, else first size.
    line = build_pizza(menu, item="Original Cheese", size=None)
    pizza_cat = next(c for c in menu.Categories if c.ID == PIZZA_CAT)
    expected = pizza_cat.DefaultSize or pizza_cat.Sizes[0].ID
    assert line.Size == expected
