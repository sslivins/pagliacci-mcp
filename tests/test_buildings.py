"""Tests for pagliacci.buildings + the list_my_buildings MCP tool."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from pagliacci.buildings import list_buildings, primary_building
from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.exceptions import PagliacciError
from pagliacci.mcp import server
from pagliacci.models import Building


# --- Building model ----------------------------------------------------


def test_building_model_parses_canonical_record(
    buildings_raw: list[dict[str, Any]],
) -> None:
    b = Building.model_validate(buildings_raw[0])
    assert b.Building == 100001
    assert b.Name == "Most Recent"
    assert b.Primary is True
    assert b.Store == 381
    assert b.Address == "123 Example St"
    assert b.City == "Mercer Island"
    assert b.State == "WA"
    assert b.Zip == "98040"
    assert b.Allow is True


def test_building_model_tolerates_minimal_record() -> None:
    minimal = {"Building": 1, "Name": "x", "Primary": False}
    b = Building.model_validate(minimal)
    assert b.Building == 1
    assert b.Address == ""
    assert b.Allow is True


# --- primary_building helper -------------------------------------------


def test_primary_building_returns_flagged_entry(
    buildings_raw: list[dict[str, Any]],
) -> None:
    bs = [Building.model_validate(b) for b in buildings_raw]
    p = primary_building(bs)
    assert p is not None
    assert p.Building == 100001


def test_primary_building_returns_none_when_no_primary() -> None:
    bs = [Building.model_validate({"Building": 1, "Name": "x", "Primary": False})]
    assert primary_building(bs) is None


# --- list_buildings (library) ------------------------------------------


def _client_returning(
    payload: Any, *, capture: dict[str, Any] | None = None
) -> Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture["method"] = request.method
            capture["path"] = request.url.path
            capture["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=payload)

    http = httpx.Client(
        base_url=DEFAULT_BASE_URL,
        transport=httpx.MockTransport(handler),
    )
    return Client(customer_id="1234567", auth_token="TEST-TOKEN", http=http)


def test_list_buildings_hits_address_name_with_auth(
    buildings_raw: list[dict[str, Any]],
) -> None:
    captured: dict[str, Any] = {}
    client = _client_returning(buildings_raw, capture=captured)

    result = list_buildings(client)

    assert len(result) == 2
    assert all(isinstance(b, Building) for b in result)
    assert captured["method"] == "GET"
    assert captured["path"] == "/api/AddressName"
    assert captured["auth"] is not None
    assert captured["auth"].startswith("PagliacciAuth ")


def test_list_buildings_rejects_non_array_response() -> None:
    client = _client_returning({"oops": "envelope"})
    with pytest.raises(PagliacciError, match="expected list"):
        list_buildings(client)


# --- list_my_buildings (MCP tool) --------------------------------------


def test_list_my_buildings_returns_sanitized_dicts(
    installed_client: Client,
    buildings_raw: list[dict[str, Any]],
    httpx_mock: Any,
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=buildings_raw,
    )

    result = server.list_my_buildings()

    assert isinstance(result, list)
    assert len(result) == 2
    primary = result[0]
    assert primary == {
        "building_id": 100001,
        "name": "Most Recent",
        "primary": True,
        "store_id": 381,
        "address": "123 Example St",
        "unit": "",
        "city": "Mercer Island",
        "state": "WA",
        "zip_code": "98040",
        "delivery_allowed": True,
        "instructions": "Leave at door.",
    }
    # Drone fields and Extra must NOT leak to LLM consumers.
    for entry in result:
        for noisy in ("DroneStore", "DroneLikely", "DroneInstructions", "Extra"):
            assert noisy not in entry


def test_list_my_buildings_uses_module_cache(
    installed_client: Client,
    buildings_raw: list[dict[str, Any]],
    httpx_mock: Any,
) -> None:
    """Second call must not re-hit /api/AddressName."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=buildings_raw,
    )

    first = server.list_my_buildings()
    second = server.list_my_buildings()
    assert first == second
    # If the cache failed, httpx_mock would error on no second response queued.


def test_list_my_buildings_registered_on_mcp() -> None:
    import asyncio

    tool = asyncio.run(server.mcp.get_tool("list_my_buildings"))
    assert tool is not None


# --- lookup_address (library) ------------------------------------------


def _client_capturing(
    handler_factory: Any,
) -> tuple[Client, list[dict[str, Any]]]:
    """Build a Client that records (method, path, body) for every call."""
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body: Any = None
        if request.content:
            import json as _json

            try:
                body = _json.loads(request.content)
            except ValueError:
                body = request.content.decode("utf-8", errors="replace")
        captured.append(
            {"method": request.method, "path": request.url.path, "body": body}
        )
        return handler_factory(request)

    http = httpx.Client(
        base_url=DEFAULT_BASE_URL,
        transport=httpx.MockTransport(handler),
    )
    return Client(customer_id="1234567", auth_token="TEST-TOKEN", http=http), captured


def test_lookup_address_returns_building_list() -> None:
    from pagliacci.buildings import lookup_address

    payload = [
        {
            "Building": 100003,
            "Store": 381,
            "DroneStore": -1,
            "DroneLikely": False,
            "Address": "1234 Fake St",
            "Unit": "",
            "City": "Seattle",
            "State": "WA",
            "Zip": "98101",
            "Allow": True,
            "Extra": 0,
        }
    ]
    client, captured = _client_capturing(
        lambda req: httpx.Response(200, json=payload)
    )

    result = lookup_address(client, "1234 Fake St", "98101")

    assert len(result) == 1
    assert result[0].Building == 100003
    assert captured[0]["method"] == "POST"
    assert captured[0]["path"] == "/api/AddressInfo"
    assert captured[0]["body"] == {
        "Address": "1234 Fake St",
        "Unit": "",
        "Zip": "98101",
    }


def test_lookup_address_passes_unit() -> None:
    from pagliacci.buildings import lookup_address

    client, captured = _client_capturing(
        lambda req: httpx.Response(200, json=[{"Building": 1, "Address": "x"}])
    )

    lookup_address(client, "100 Main", "98101", unit="3B")
    assert captured[0]["body"]["Unit"] == "3B"


def test_lookup_address_404_raises_out_of_zone() -> None:
    from pagliacci.buildings import lookup_address
    from pagliacci.exceptions import OutOfDeliveryAreaError

    client, _ = _client_capturing(
        lambda req: httpx.Response(404, text="not found")
    )

    with pytest.raises(OutOfDeliveryAreaError, match="not in any delivery zone"):
        lookup_address(client, "Nowhere", "00000")


# --- add/update/delete (library) ---------------------------------------


def test_add_building_posts_full_body() -> None:
    from pagliacci.buildings import add_building

    client, captured = _client_capturing(
        lambda req: httpx.Response(200, json={})
    )

    add_building(
        client,
        100003,
        "Home",
        instructions="Leave at door",
        primary=True,
    )

    assert captured[0]["method"] == "POST"
    assert captured[0]["path"] == "/api/AddressName"
    assert captured[0]["body"] == {
        "Building": 100003,
        "Name": "Home",
        "Instructions": "Leave at door",
        "DroneInstructions": "",
        "Primary": True,
    }


def test_update_building_uses_put() -> None:
    from pagliacci.buildings import update_building

    client, captured = _client_capturing(
        lambda req: httpx.Response(200, json={})
    )

    update_building(
        client,
        100002,
        "work",
        instructions="please text 206-555-5555",
        primary=False,
    )

    assert captured[0]["method"] == "PUT"
    assert captured[0]["path"] == "/api/AddressName"
    assert captured[0]["body"]["Instructions"] == "please text 206-555-5555"
    assert captured[0]["body"]["Building"] == 100002


def test_delete_building_targets_id_path() -> None:
    from pagliacci.buildings import delete_building

    client, captured = _client_capturing(
        lambda req: httpx.Response(200, text="")
    )

    delete_building(client, 100002)

    assert captured[0]["method"] == "DELETE"
    assert captured[0]["path"] == "/api/AddressName/100002"
    assert captured[0]["body"] is None


# --- MCP tools (write side) --------------------------------------------


def test_check_delivery_address_returns_summary(
    installed_client: Client,
    httpx_mock: Any,
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressInfo",
        method="POST",
        json=[
            {
                "Building": 100003,
                "Store": 381,
                "Address": "100 Main St",
                "City": "Seattle",
                "State": "WA",
                "Zip": "98101",
                "Allow": True,
            }
        ],
    )

    result = server.check_delivery_address("100 Main St", "98101")

    assert result == [
        {
            "building_id": 100003,
            "name": "",
            "primary": False,
            "store_id": 381,
            "address": "100 Main St",
            "unit": "",
            "city": "Seattle",
            "state": "WA",
            "zip_code": "98101",
            "delivery_allowed": True,
            "instructions": "",
        }
    ]


def test_add_building_chains_geocode_and_name(
    installed_client: Client,
    buildings_raw: list[dict[str, Any]],
    httpx_mock: Any,
) -> None:
    geocoded = {
        "Building": 100003,
        "Store": 381,
        "Address": "100 Main St",
        "City": "Seattle",
        "State": "WA",
        "Zip": "98101",
        "Allow": True,
    }
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressInfo",
        method="POST",
        json=[geocoded],
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="POST",
        json={},
    )
    # After the mutation we refresh the cache.
    saved_after = list(buildings_raw) + [
        {
            **geocoded,
            "Name": "Office",
            "Primary": False,
            "Instructions": "Reception desk",
        }
    ]
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=saved_after,
    )

    result = server.add_building(
        address="100 Main St",
        zip_code="98101",
        name="Office",
        instructions="Reception desk",
    )

    assert result["building_id"] == 100003
    assert result["name"] == "Office"
    assert result["instructions"] == "Reception desk"


def test_update_building_merges_partial_with_cache(
    installed_client: Client,
    buildings_raw: list[dict[str, Any]],
    httpx_mock: Any,
) -> None:
    # Initial GET to populate the cache.
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=buildings_raw,
    )
    # The PUT.
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="PUT",
        json={},
    )
    # The post-mutation refresh.
    updated_raw = [dict(b) for b in buildings_raw]
    updated_raw[1]["Instructions"] = "please text 206-555-5555"
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=updated_raw,
    )

    # Prime the cache.
    server.list_my_buildings()

    result = server.update_building(
        building_id=100002,
        instructions="please text 206-555-5555",
    )

    assert result["building_id"] == 100002
    assert result["name"] == "work"  # unchanged
    assert result["instructions"] == "please text 206-555-5555"

    put_requests = [r for r in httpx_mock.get_requests() if r.method == "PUT"]
    assert len(put_requests) == 1
    import json as _json

    body = _json.loads(put_requests[0].content)
    # All fields present even though only instructions changed.
    assert body["Building"] == 100002
    assert body["Name"] == "work"
    assert body["Instructions"] == "please text 206-555-5555"
    assert body["Primary"] is False
    assert body["DroneInstructions"] == ""


def test_update_building_rejects_unknown_id(
    installed_client: Client,
    buildings_raw: list[dict[str, Any]],
    httpx_mock: Any,
) -> None:
    # Two GETs because the tool refreshes once on cache miss.
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=buildings_raw,
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=buildings_raw,
    )

    with pytest.raises(PagliacciError, match="unknown building_id 999"):
        server.update_building(building_id=999, name="bogus")


def test_delete_building_invalidates_cache(
    installed_client: Client,
    buildings_raw: list[dict[str, Any]],
    httpx_mock: Any,
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName",
        method="GET",
        json=buildings_raw,
    )
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/AddressName/100002",
        method="DELETE",
        text="",
    )

    server.list_my_buildings()  # prime cache
    result = server.delete_building(building_id=100002)

    assert result == {"deleted": 100002}
    assert server._buildings_cache is None


def test_address_book_tools_registered_on_mcp() -> None:
    import asyncio

    for name in ("check_delivery_address", "add_building", "update_building", "delete_building"):
        tool = asyncio.run(server.mcp.get_tool(name))
        assert tool is not None, f"{name} not registered on MCP"
