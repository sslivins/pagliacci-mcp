from __future__ import annotations

import pytest

from pagliacci.exceptions import AuthError, PagliacciError


def test_auth_error_is_pagliacci_error() -> None:
    assert issubclass(AuthError, PagliacciError)


def test_pagliacci_error_is_exception() -> None:
    assert issubclass(PagliacciError, Exception)


def test_auth_error_can_be_raised_and_caught_as_base() -> None:
    with pytest.raises(PagliacciError):
        raise AuthError("bad creds")
