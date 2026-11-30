"""HTTP client for the Pagliacci Pizza ordering API.

Sync httpx. This module only handles auth, retries and transport; order
submission lives in :mod:`pagliacci.submit`.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import httpx

from pagliacci.exceptions import AuthError, PagliacciError

log = logging.getLogger("pagliacci.client")

DEFAULT_BASE_URL = "https://pag-api.azurewebsites.net"
DEFAULT_VERSION_NUM = "1.3"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36 Edg/147.0.0.0"
)
DEFAULT_STORE_ID = 381
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class Client:
    """Authenticated client for the Pagliacci API.

    Construct directly when you already have credentials::

        Client(customer_id=1234567, auth_token="BEA4...", store_id=381)

    Or log in fresh::

        Client.login(email, password, store_id=381)

    The client is a context manager — prefer ``with Client.login(...) as c:``.
    """

    def __init__(
        self,
        customer_id: int | str,
        auth_token: str,
        *,
        store_id: int = DEFAULT_STORE_ID,
        base_url: str = DEFAULT_BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
        version_num: str = DEFAULT_VERSION_NUM,
        timeout: float = 30.0,
        max_retries: int = 3,
        backoff_base: float = 0.5,
        http: httpx.Client | None = None,
    ) -> None:
        self.customer_id = str(customer_id)
        self.auth_token = auth_token
        self.store_id = store_id
        self.base_url = base_url.rstrip("/")
        self.user_agent = user_agent
        self.version_num = version_num
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._http = http or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            headers={"user-agent": user_agent},
        )

    # --- lifecycle --------------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- auth -------------------------------------------------------------

    @property
    def auth_header(self) -> str:
        return f"PagliacciAuth {self.customer_id}|{self.auth_token}"

    def _default_headers(self) -> dict[str, str]:
        return {
            "authorization": self.auth_header,
            "version-num": self.version_num,
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
        }

    @classmethod
    def login(
        cls,
        email: str,
        password: str,
        *,
        store_id: int = DEFAULT_STORE_ID,
        base_url: str = DEFAULT_BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
        version_num: str = DEFAULT_VERSION_NUM,
        timeout: float = 30.0,
    ) -> Client:
        """POST /api/Login and return an authenticated Client."""
        device_id = f"py-pag-{uuid.uuid4().hex[:12]}"
        body = {
            "Email": email,
            "Password": password,
            "Device": {
                "ID": device_id,
                "Name": "py-pagliacci",
                "Platform": "python",
            },
        }
        log.debug("POST /api/Login email=%s device=%s", email, device_id)
        with httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers={"user-agent": user_agent, "version-num": version_num},
        ) as http:
            try:
                resp = http.post("/api/Login", json=body)
            except httpx.HTTPError as e:
                raise PagliacciError(f"login network error: {e}") from e

        if resp.status_code in (401, 403):
            raise AuthError(f"login rejected ({resp.status_code})")
        if resp.status_code >= 400:
            raise PagliacciError(
                f"login failed: HTTP {resp.status_code} {resp.text[:200]}"
            )

        cid, token = _extract_credentials(resp)
        if cid is None or token is None:
            raise AuthError(
                "login succeeded but no credentials in body or cookies"
            )
        return cls(
            customer_id=cid,
            auth_token=token,
            store_id=store_id,
            base_url=base_url,
            user_agent=user_agent,
            version_num=version_num,
            timeout=timeout,
        )

    # --- request plumbing -------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Send an authenticated request with retry/backoff.

        Raises ``AuthError`` on 401/403, ``PagliacciError`` on other 4xx/5xx
        after retries are exhausted.
        """
        merged_headers = self._default_headers()
        if headers:
            merged_headers.update(headers)

        log.debug(
            "%s %s (auth=PagliacciAuth %s|***)", method, path, self.customer_id
        )

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._http.request(
                    method, path, json=json, params=params, headers=merged_headers
                )
            except httpx.HTTPError as e:
                last_exc = e
                if attempt >= self.max_retries:
                    raise PagliacciError(
                        f"network error after {attempt + 1} attempts: {e}"
                    ) from e
                self._sleep(attempt)
                continue

            if resp.status_code in (401, 403):
                raise AuthError(
                    f"server rejected auth ({resp.status_code}) on {method} {path}"
                )
            if resp.status_code in RETRY_STATUSES and attempt < self.max_retries:
                self._sleep(attempt, retry_after=resp.headers.get("retry-after"))
                continue
            if resp.status_code >= 400:
                raise PagliacciError(
                    f"{method} {path} -> HTTP {resp.status_code}: {resp.text[:200]}"
                )
            return resp

        # unreachable; loop always returns or raises
        raise PagliacciError(
            f"request loop exited unexpectedly: {last_exc!r}"
        )

    def _sleep(self, attempt: int, *, retry_after: str | None = None) -> None:
        if retry_after is not None:
            try:
                delay = float(retry_after)
            except ValueError:
                delay = self.backoff_base * (2**attempt)
        else:
            delay = self.backoff_base * (2**attempt)
        log.debug("backoff sleeping %.2fs (attempt=%d)", delay, attempt)
        time.sleep(delay)


def _extract_credentials(
    resp: httpx.Response,
) -> tuple[str | None, str | None]:
    """Pull ``customerId`` + ``authToken`` from the login response.

    Tries the JSON body first (multiple casings), then falls back to cookies
    set by the response. Returns ``(customer_id, auth_token)`` — either may
    be ``None`` if not found.
    """
    cid: str | None = None
    token: str | None = None

    try:
        body = resp.json()
    except ValueError:
        body = None

    if isinstance(body, dict):
        for key in ("customerId", "CustomerID", "CustomerId", "customerID"):
            if key in body and body[key] is not None:
                cid = str(body[key])
                break
        if cid is None:
            customer = body.get("Customer") or body.get("customer")
            if isinstance(customer, dict):
                for key in ("ID", "Id", "id", "CustomerID", "CustomerId", "customerId"):
                    if key in customer and customer[key] is not None:
                        cid = str(customer[key])
                        break
        for key in ("authToken", "AuthToken", "Token", "token"):
            if key in body and body[key] is not None:
                token = str(body[key])
                break

    if cid is None:
        cid = resp.cookies.get("customerId") or resp.cookies.get("CustomerID")
    if token is None:
        token = resp.cookies.get("authToken") or resp.cookies.get("AuthToken")

    return cid, token
