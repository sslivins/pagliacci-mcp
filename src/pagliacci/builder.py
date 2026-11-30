"""Build wire-format OrderLine objects from human-friendly inputs.

Pure / menu-driven — no network calls. Resolves item, size, and topping
names against a parsed :class:`pagliacci.models.Menu`, validates against
the wire-format rules confirmed in ``docs/api-recon.md`` (Toppings sign
convention, EXTRA-only-on-Double, removes-only-on-recipe-defaults), and
emits an :class:`pagliacci.models.OrderLine` ready to hand to
:func:`pagliacci.pricing.price_order`.

Whole-pizza orders use :func:`build_pizza`; half-and-half pizzas use
:func:`build_half_and_half` (Side1 + Side2 sibling objects on the same
line, sharing ``Cat`` and ``Size``; only categories with ``TwoSides=True``
support this).
"""

from __future__ import annotations

from pagliacci.exceptions import PagliacciError
from pagliacci.models import Category, Item, Menu, OrderLine, Side, Topping


def build_pizza(
    menu: Menu,
    *,
    item: str | int,
    size: str | int | None = None,
    add: list[str | int] | None = None,
    extra: list[str | int] | None = None,
    remove: list[str | int] | None = None,
    qty: int = 1,
) -> OrderLine:
    """Construct a single :class:`OrderLine` for a whole pizza (or pizza-shaped item).

    Args:
        menu: A parsed :class:`Menu` (typically from :func:`pagliacci.menu.get_menu`).
        item: Item name (case-insensitive, exact then substring match) or numeric ID.
        size: Size name (case-insensitive substring; ``"13"`` matches ``'13"'``)
              or numeric ID. ``None`` → category ``DefaultSize`` if set, otherwise
              the first listed size for the category.
        add: Toppings to add at REGULAR quantity (each → one wire entry).
        extra: Toppings to add at EXTRA quantity (each → two wire entries).
               The topping must be flagged ``Double=True`` server-side.
        remove: Default toppings (from ``Item.Parts``) to suppress (each → one
                negative wire entry).
        qty: Number of this line, ≥1.

    Returns:
        :class:`OrderLine` with ``Side1`` populated; ``Side2`` always ``None``.
    """
    if qty < 1:
        raise PagliacciError(f"qty must be ≥1, got {qty}")

    cat, it = _resolve_item(menu, item)
    size_id = _resolve_size(cat, size)

    add_list = list(add or [])
    extra_list = list(extra or [])
    remove_list = list(remove or [])

    # Resolve every topping reference up-front so we fail fast with a useful
    # name rather than mid-emission with a numeric id.
    removes: list[Topping] = [_resolve_topping(cat, t) for t in remove_list]
    adds: list[Topping] = [_resolve_topping(cat, t) for t in add_list]
    extras: list[Topping] = [_resolve_topping(cat, t) for t in extra_list]

    default_topping_ids = {abs(p) for p in it.Parts}
    for t in removes:
        if t.ID not in default_topping_ids:
            raise PagliacciError(
                f"topping {t.Name!r} (id={t.ID}) is not a default of "
                f"{it.Name!r}; cannot remove what isn't there"
            )

    for t in extras:
        if not t.Double:
            raise PagliacciError(
                f"topping {t.Name!r} (id={t.ID}) cannot be added EXTRA "
                f"(Double=False on this topping)"
            )

    # Wire emission order: removes first (negative IDs), then adds (single
    # entries), then extras (doubled entries). The pricing engine doesn't
    # appear to care about order, but a stable order makes diffing easier.
    toppings: list[int] = []
    toppings.extend(-t.ID for t in removes)
    toppings.extend(t.ID for t in adds)
    for t in extras:
        toppings.extend([t.ID, t.ID])

    return OrderLine(
        Pos=0,
        Qty=qty,
        Cat=cat.ID,
        Size=size_id,
        Side1=Side(MenuItem=it.ID, Toppings=toppings),
    )


def build_half_and_half(
    menu: Menu,
    *,
    side1_item: str | int,
    side2_item: str | int,
    size: str | int | None = None,
    side1_add: list[str | int] | None = None,
    side1_extra: list[str | int] | None = None,
    side1_remove: list[str | int] | None = None,
    side2_add: list[str | int] | None = None,
    side2_extra: list[str | int] | None = None,
    side2_remove: list[str | int] | None = None,
    qty: int = 1,
) -> OrderLine:
    """Construct a half-and-half :class:`OrderLine` (Side1 + Side2).

    ``Cat`` and ``Size`` are shared at the line level — both sides must
    resolve to the same category, and that category must have
    ``TwoSides=True`` (only Pizza in the live menu, as of 2026-05-06).
    Per-side toppings follow the same wire conventions as
    :func:`build_pizza`: removes (negative IDs), then adds (single
    entries), then extras (doubled entries).

    Args:
        menu: A parsed :class:`Menu`.
        side1_item: First-half item name or numeric ID.
        side2_item: Second-half item name or numeric ID.
        size: Shared size; ``None`` falls back to the category default.
        side1_add / side1_extra / side1_remove: Topping ops for Side1.
        side2_add / side2_extra / side2_remove: Topping ops for Side2.
        qty: Number of this line, ≥1.

    Returns:
        :class:`OrderLine` with both ``Side1`` and ``Side2`` populated.
    """
    if qty < 1:
        raise PagliacciError(f"qty must be ≥1, got {qty}")

    cat1, it1 = _resolve_item(menu, side1_item)
    cat2, it2 = _resolve_item(menu, side2_item)

    if cat1.ID != cat2.ID:
        raise PagliacciError(
            f"half-and-half requires both sides to be in the same category; "
            f"got {it1.Name!r} in {cat1.Name!r} and {it2.Name!r} in {cat2.Name!r}"
        )
    cat = cat1
    if not cat.TwoSides:
        raise PagliacciError(
            f"category {cat.Name!r} does not support half-and-half "
            f"(TwoSides=False)"
        )

    size_id = _resolve_size(cat, size)

    side1_toppings = _emit_side_toppings(
        cat, it1,
        add=side1_add or [],
        extra=side1_extra or [],
        remove=side1_remove or [],
    )
    side2_toppings = _emit_side_toppings(
        cat, it2,
        add=side2_add or [],
        extra=side2_extra or [],
        remove=side2_remove or [],
    )

    return OrderLine(
        Pos=0,
        Qty=qty,
        Cat=cat.ID,
        Size=size_id,
        Side1=Side(MenuItem=it1.ID, Toppings=side1_toppings),
        Side2=Side(MenuItem=it2.ID, Toppings=side2_toppings),
    )


def _emit_side_toppings(
    cat: Category,
    it: Item,
    *,
    add: list[str | int],
    extra: list[str | int],
    remove: list[str | int],
) -> list[int]:
    removes: list[Topping] = [_resolve_topping(cat, t) for t in remove]
    adds: list[Topping] = [_resolve_topping(cat, t) for t in add]
    extras: list[Topping] = [_resolve_topping(cat, t) for t in extra]

    default_topping_ids = {abs(p) for p in it.Parts}
    for t in removes:
        if t.ID not in default_topping_ids:
            raise PagliacciError(
                f"topping {t.Name!r} (id={t.ID}) is not a default of "
                f"{it.Name!r}; cannot remove what isn't there"
            )

    for t in extras:
        if not t.Double:
            raise PagliacciError(
                f"topping {t.Name!r} (id={t.ID}) cannot be added EXTRA "
                f"(Double=False on this topping)"
            )

    out: list[int] = []
    out.extend(-t.ID for t in removes)
    out.extend(t.ID for t in adds)
    for t in extras:
        out.extend([t.ID, t.ID])
    return out


# --- resolution helpers ---------------------------------------------------


def _resolve_item(menu: Menu, ref: str | int) -> tuple[Category, Item]:
    if isinstance(ref, int):
        for cat in menu.Categories:
            it = cat.find_item(ref)
            if it is not None:
                return cat, it
        raise PagliacciError(f"item not found: id={ref}")

    needle = ref.casefold()
    # Exact name first.
    for cat in menu.Categories:
        for it in cat.Items:
            if it.Name.casefold() == needle:
                return cat, it
    # Then substring fallback.
    for cat in menu.Categories:
        for it in cat.Items:
            if needle in it.Name.casefold():
                return cat, it
    raise PagliacciError(f"item not found: {ref!r}")


def _resolve_size(cat: Category, ref: str | int | None) -> int:
    if ref is None:
        if cat.DefaultSize is not None:
            return cat.DefaultSize
        if cat.Sizes:
            return cat.Sizes[0].ID
        raise PagliacciError(
            f"category {cat.Name!r} has no sizes; cannot pick a default"
        )

    if isinstance(ref, int):
        if any(s.ID == ref for s in cat.Sizes):
            return ref
        raise PagliacciError(
            f"size id={ref} not valid for category {cat.Name!r}; "
            f"valid ids: {[s.ID for s in cat.Sizes]}"
        )

    needle = ref.casefold()
    # Exact name match.
    for s in cat.Sizes:
        if s.Name.casefold() == needle:
            return s.ID
    # Substring (handles user typing "13" against '13"').
    for s in cat.Sizes:
        if needle in s.Name.casefold():
            return s.ID
    raise PagliacciError(
        f"size {ref!r} not valid for category {cat.Name!r}; "
        f"valid sizes: {[s.Name for s in cat.Sizes]}"
    )


def _resolve_topping(cat: Category, ref: str | int) -> Topping:
    if isinstance(ref, int):
        t = cat.find_topping(ref)
        if t is None:
            raise PagliacciError(
                f"topping id={ref} not valid for category {cat.Name!r}"
            )
        return t

    needle = ref.casefold()
    for t in cat.Toppings:
        if t.Name.casefold() == needle:
            return t
    for t in cat.Toppings:
        if needle in t.Name.casefold():
            return t
    raise PagliacciError(
        f"topping {ref!r} not found in category {cat.Name!r}"
    )
