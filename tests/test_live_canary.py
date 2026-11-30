"""Live canary test — hits the real Pagliacci API.

Skipped unless `PAGLIACCI_LIVE=1`. Read-only, anonymous: GETs /api/Store and
validates the first store parses through the Store model. Catches schema drift
without needing credentials.
"""

from __future__ import annotations

import os

import pytest

from pagliacci import stores as stores_mod
from pagliacci.models import Store

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("PAGLIACCI_LIVE") != "1",
        reason="live tests gated behind PAGLIACCI_LIVE=1",
    ),
]


def test_list_stores_live_schema_still_matches() -> None:
    result = stores_mod.list_stores()
    assert isinstance(result, list) and result, "expected non-empty store list"
    first = result[0]
    assert isinstance(first, Store)
    assert first.ID
    assert first.Name
    assert first.City
