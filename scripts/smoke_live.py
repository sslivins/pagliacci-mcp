#!/usr/bin/env python
"""Hand-run, read-only smoke test against the LIVE Pagliacci API.

Gated behind ``PAGLIACCI_LIVE=1`` so it never runs in CI or by accident.
Hits two endpoints end-to-end:

  1. GET  /api/MenuCache/{store_id}   - browse the menu
  2. POST /api/OrderPrice             - quote a single hand-built cart

This is a PRICE QUOTE only. It does not submit an order, charge a card,
or modify any cart. Pagliacci's existing PAGCART is not touched.

Usage (PowerShell)::

    $env:PAGLIACCI_LIVE     = "1"
    $env:PAGLIACCI_EMAIL    = "you@example.com"
    $env:PAGLIACCI_PASSWORD = "..."
    python scripts\\smoke_live.py
"""

from __future__ import annotations

import logging
import os
import sys

from pagliacci.client import Client
from pagliacci.menu import get_menu
from pagliacci.models import OrderLine, Side
from pagliacci.pricing import price_order


def main() -> int:
    if os.environ.get("PAGLIACCI_LIVE") != "1":
        print(
            "PAGLIACCI_LIVE is not set to 1. Refusing to hit the live API.",
            file=sys.stderr,
        )
        return 2

    email = os.environ.get("PAGLIACCI_EMAIL")
    password = os.environ.get("PAGLIACCI_PASSWORD")
    if not email or not password:
        print("set PAGLIACCI_EMAIL and PAGLIACCI_PASSWORD", file=sys.stderr)
        return 2

    store_id = int(os.environ.get("PAGLIACCI_STORE_ID", "381"))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    print(f"=> logging in as {email} (store {store_id})")
    with Client.login(email, password, store_id=store_id) as client:
        print(f"   ok, customer_id={client.customer_id}")

        print("=> GET /api/MenuCache")
        menu = get_menu(client)
        print(f"   {len(menu.Categories)} categories")
        for cat in menu.Categories[:5]:
            print(f"     - {cat.ID:>3} {cat.Name} ({len(cat.Items)} items)")

        # Pick the first priceable item in the first WithToppings category.
        target_cat = next(
            (c for c in menu.Categories if c.WithToppings and c.Items and c.Sizes),
            None,
        )
        if target_cat is None:
            print("ERROR: no priceable category found", file=sys.stderr)
            return 1
        target_item = target_cat.Items[0]
        target_size = target_cat.Sizes[0]

        print(
            f"=> POST /api/OrderPrice for cat={target_cat.ID} ({target_cat.Name}) "
            f"item={target_item.ID} ({target_item.Name}) size={target_size.ID}"
        )
        line = OrderLine(
            Pos=0,
            Qty=1,
            Cat=target_cat.ID,
            Size=target_size.ID,
            Side1=Side(MenuItem=target_item.ID, Toppings=[]),
        )
        result = price_order(client, [line])
        print(f"   total={result.Total}  subtotal={result.SubTotal}  tax={result.Tax}")

    print("smoke test ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
