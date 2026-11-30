"""Menu-browsing helpers built on top of :class:`pagliacci.client.Client`.

Thin by design — anything more elaborate (filtering, search) belongs in
the MCP server layer.
"""

from __future__ import annotations

from pagliacci.client import Client
from pagliacci.exceptions import PagliacciError
from pagliacci.models import Category, Item, Menu


def get_menu(client: Client, *, store_id: int | None = None) -> Menu:
    """GET /api/MenuCache/{store_id} and return a parsed :class:`Menu`."""
    sid = store_id if store_id is not None else client.store_id
    resp = client.request("GET", f"/api/MenuCache/{sid}")
    raw = resp.json()
    if not isinstance(raw, list):
        raise PagliacciError(
            f"unexpected MenuCache shape: {type(raw).__name__}"
        )
    return Menu.from_raw(raw)


def get_category(menu: Menu, code_or_name: int | str) -> Category:
    """Look up a category by numeric ID or case-insensitive name."""
    cat: Category | None
    if isinstance(code_or_name, int):
        cat = menu.find_category(code_or_name)
    else:
        cat = menu.find_category_by_name(code_or_name)
    if cat is None:
        raise PagliacciError(f"category not found: {code_or_name!r}")
    return cat


def get_item(menu: Menu, item_id: int) -> Item:
    """Find an item by ID across all categories."""
    for cat in menu.Categories:
        item = cat.find_item(item_id)
        if item is not None:
            return item
    raise PagliacciError(f"item not found: ID={item_id}")
