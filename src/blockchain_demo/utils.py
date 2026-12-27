"""Hashing and serialisation primitives.

A blockchain only works when every participant hashes *exactly* the same bytes
for the same data. This module defines those bytes in one place: every hash in
the project is SHA-256 over either raw bytes or the output of
:func:`canonical_json`.
"""

import hashlib
import json
import time
from typing import Any

from blockchain_demo.errors import SerializationError

MAX_INT = 2**53 - 1
"""Largest integer the protocol accepts.

JSON numbers are exact up to this value in every language, JavaScript included,
so a balance can never be rounded on its way to the web interface.
"""

ZERO_HASH = "0" * 64
"""Placeholder used where a block has no parent."""

_HEX_DIGITS = frozenset("0123456789abcdef")


def canonical_json(value: Any) -> bytes:
    """Serialise a value to the one byte string that represents it.

    Keys are sorted, whitespace is dropped and non-ASCII characters are escaped,
    so two equal values always produce equal bytes. Floats are refused because
    their textual form is a classic source of hash mismatches.

    Args:
        value: Any combination of dicts with string keys, lists, tuples,
            strings, integers, booleans and ``None``.

    Raises:
        SerializationError: If the value contains anything else.
    """
    _reject_ambiguous(value)
    try:
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        )
    except ValueError:  # Python refuses to write integers of thousands of digits
        raise SerializationError("an integer is too large to be hashed or stored") from None
    return text.encode("ascii")


def parse_json(text: bytes | str) -> Any:
    """Parse JSON that comes from outside.

    Raises:
        SerializationError: If it is not valid JSON, whatever the reason. The
            standard library reports nesting and size problems differently, and
            accepts names that appear twice as well as ``NaN``. Programs do not agree
            on what those mean, and here everybody has to agree.
    """
    try:
        return json.loads(text, object_pairs_hook=_unique_names, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as error:
        raise SerializationError(f"not valid JSON: {error}") from error


def _unique_names(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a name appears twice in the same object")
    return result


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not a number")


def _reject_ambiguous(value: Any) -> None:
    if value is None or isinstance(value, str | int):
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise SerializationError(f"object keys must be strings, not {type(key).__name__}")
            _reject_ambiguous(item)
        return
    if isinstance(value, list | tuple):
        for item in value:
            _reject_ambiguous(item)
        return
    raise SerializationError(f"{type(value).__name__} values cannot be hashed or stored")


def sha256(data: bytes) -> bytes:
    """Return the SHA-256 digest of ``data``."""
    return hashlib.sha256(data).digest()


def sha256_hex(data: bytes) -> str:
    """Return the SHA-256 digest of ``data`` as 64 lowercase hex characters."""
    return hashlib.sha256(data).hexdigest()


def hash_object(value: Any) -> str:
    """Return the hex SHA-256 of a value's canonical JSON."""
    return sha256_hex(canonical_json(value))


def is_hex(value: object, length: int) -> bool:
    """Tell whether ``value`` is a lowercase hex string of exactly ``length`` characters."""
    return isinstance(value, str) and len(value) == length and _HEX_DIGITS.issuperset(value)


def now_ms() -> int:
    """Return the current time as integer milliseconds since the Unix epoch."""
    return time.time_ns() // 1_000_000


def require_int(value: object, name: str, minimum: int = 0, maximum: int = MAX_INT) -> int:
    """Check that a value read from outside is an integer within bounds.

    ``bool`` is rejected even though Python considers it an ``int``: ``true`` and
    ``1`` have different canonical JSON, hence different hashes.

    Raises:
        SerializationError: If the value is not such an integer.
    """
    if type(value) is not int:
        raise SerializationError(f"{name} must be an integer, not {type(value).__name__}")
    if not minimum <= value <= maximum:
        got = str(value) if abs(value) < 10**20 else "a number of more than 20 digits"
        raise SerializationError(f"{name} must be between {minimum} and {maximum}, got {got}")
    return value


def require_str(value: object, name: str, max_length: int) -> str:
    """Check that a value read from outside is a string of a bounded length.

    Raises:
        SerializationError: If the value is not such a string.
    """
    if type(value) is not str:
        raise SerializationError(f"{name} must be a string, not {type(value).__name__}")
    if len(value) > max_length:
        raise SerializationError(f"{name} must have at most {max_length} characters")
    if any("\ud800" <= character <= "\udfff" for character in value):
        # JSON can smuggle in half a character, which cannot be printed or saved.
        raise SerializationError(f"{name} is not valid text")
    return value


def require_keys(value: object, name: str, keys: frozenset[str] | set[str]) -> dict[str, Any]:
    """Check that a value read from outside is an object with exactly these keys.

    Being strict matters: an ignored extra key would let two different documents
    describe the same block, and a hash is only useful if that is impossible.

    Raises:
        SerializationError: If keys are missing or unexpected.
    """
    if not isinstance(value, dict):
        raise SerializationError(f"{name} must be an object, not {type(value).__name__}")
    missing = sorted(keys - value.keys())
    if missing:
        raise SerializationError(f"{name} is missing {', '.join(missing)}")
    unexpected = sorted(str(key) for key in value.keys() - keys)
    if unexpected:
        raise SerializationError(f"{name} has unexpected {', '.join(unexpected)}")
    return value
