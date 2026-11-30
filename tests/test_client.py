"""Tests for pagliacci.client — uses pytest-httpx to mock the API."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from pagliacci.client import DEFAULT_BASE_URL, Client
from pagliacci.exceptions import AuthError, PagliacciError


def test_auth_header_format() -> None:
    c = Client(customer_id=1234567, auth_token="BEA4-TOKEN", store_id=381)
    assert c.auth_header == "PagliacciAuth 1234567|BEA4-TOKEN"
    c.close()


def test_request_injects_auth_and_version_headers(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/MenuCache/381",
        json=[],
    )
    with Client(customer_id=1, auth_token="T") as c:
        c.request("GET", "/api/MenuCache/381")

    req = httpx_mock.get_request()
    assert req is not None
    assert req.headers["authorization"] == "PagliacciAuth 1|T"
    assert req.headers["version-num"] == "1.3"
    assert "Mozilla" in req.headers["user-agent"]


def test_request_raises_auth_error_on_401(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Customer/1",
        status_code=401,
    )
    with Client(customer_id=1, auth_token="T") as c, pytest.raises(AuthError):
        c.request("GET", "/api/Customer/1")


def test_request_retries_on_503_then_succeeds(httpx_mock: HTTPXMock) -> None:
    url = f"{DEFAULT_BASE_URL}/api/MenuCache/381"
    httpx_mock.add_response(url=url, status_code=503)
    httpx_mock.add_response(url=url, json=[{"ok": 1}])

    with Client(customer_id=1, auth_token="T", backoff_base=0.0) as c:
        resp = c.request("GET", "/api/MenuCache/381")
    assert resp.json() == [{"ok": 1}]
    assert len(httpx_mock.get_requests()) == 2


def test_request_gives_up_after_retries(httpx_mock: HTTPXMock) -> None:
    url = f"{DEFAULT_BASE_URL}/api/MenuCache/381"
    for _ in range(3):
        httpx_mock.add_response(url=url, status_code=503)

    with (
        Client(customer_id=1, auth_token="T", backoff_base=0.0, max_retries=2) as c,
        pytest.raises(PagliacciError),
    ):
        c.request("GET", "/api/MenuCache/381")


def test_login_extracts_credentials_from_body(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1234567, "authToken": "BEA4-GUID"},
    )
    c = Client.login("u@example.com", "p")
    assert c.customer_id == "1234567"
    assert c.auth_token == "BEA4-GUID"
    c.close()


def test_login_extracts_nested_customer_id(httpx_mock: HTTPXMock) -> None:
    """Real /api/Login response shape: {Customer: {ID: ...}, AuthToken: ...}."""
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={
            "Customer": {"ID": 1234567, "Email": "u@example.com"},
            "AuthToken": "REAL-TOKEN",
        },
    )
    c = Client.login("u@example.com", "p")
    assert c.customer_id == "1234567"
    assert c.auth_token == "REAL-TOKEN"
    c.close()


def test_login_extracts_credentials_from_cookies(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={},
        headers=[
            ("set-cookie", "customerId=1234567; Path=/"),
            ("set-cookie", "authToken=BEA4-COOKIE; Path=/"),
        ],
    )
    c = Client.login("u@example.com", "p")
    assert c.customer_id == "1234567"
    assert c.auth_token == "BEA4-COOKIE"
    c.close()


def test_login_raises_auth_error_on_401(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        status_code=401,
    )
    with pytest.raises(AuthError):
        Client.login("u@example.com", "wrong")


def test_login_raises_auth_error_when_credentials_missing(
    httpx_mock: HTTPXMock,
) -> None:
    httpx_mock.add_response(url=f"{DEFAULT_BASE_URL}/api/Login", json={})
    with pytest.raises(AuthError):
        Client.login("u@example.com", "p")


def test_login_does_not_log_password(
    httpx_mock: HTTPXMock, caplog: pytest.LogCaptureFixture
) -> None:
    httpx_mock.add_response(
        url=f"{DEFAULT_BASE_URL}/api/Login",
        json={"customerId": 1, "authToken": "T"},
    )
    secret = "hunter2-do-not-leak"
    with caplog.at_level("DEBUG", logger="pagliacci.client"):
        Client.login("u@example.com", secret).close()
    for rec in caplog.records:
        assert secret not in rec.getMessage()
