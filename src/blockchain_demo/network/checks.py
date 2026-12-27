"""Checking requests, and the error for those that cannot be answered."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from blockchain_demo.crypto import is_valid_address
from blockchain_demo.errors import BlockchainError, SerializationError
from blockchain_demo.utils import require_keys


class RequestError(BlockchainError):
    """A request that cannot be answered.

    Attributes:
        status: HTTP status code that describes the problem.
        code: Short machine-readable reason.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def not_found(message: str) -> RequestError:
    """Return the error for something that does not exist."""
    return RequestError(404, "not_found", message)


def read_fields(
    body: object, required: Iterable[str], optional: Iterable[str] = ()
) -> dict[str, Any]:
    """Check which fields a request has. A field that is ``null`` counts as absent.

    Raises:
        SerializationError: If fields are missing, or have names that mean nothing here
            and are therefore probably misspelt.
    """
    if not isinstance(body, dict):
        raise SerializationError("the request must be a JSON object")
    given = {key: value for key, value in body.items() if value is not None}
    keys = set(required)
    return require_keys(given, "the request", keys | (set(optional) & given.keys()))


def require_bool(value: object, name: str) -> bool:
    """Check that a value read from outside is ``true`` or ``false``."""
    if not isinstance(value, bool):
        raise SerializationError(f"{name} must be true or false")
    return value


def require_address(value: object, name: str) -> str:
    """Check that a value read from outside is an address without typing mistakes."""
    if not is_valid_address(value):
        raise SerializationError(f"{name} is not a valid address")
    return str(value)
