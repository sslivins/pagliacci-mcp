"""pagliacci — Python client for the Pagliacci Pizza ordering API.

Browse the menu, build and price orders (including half-and-half pizzas),
look up saved addresses, cards and delivery time windows, and verify +
submit orders (see :mod:`pagliacci.submit`).
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _version

from pagliacci.exceptions import AuthError, PagliacciError

__all__ = ["AuthError", "PagliacciError", "__version__"]
try:
    __version__ = _version("pagliacci")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"
