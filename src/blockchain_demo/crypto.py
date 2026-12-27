"""Digital signatures and addresses: who may spend what.

A blockchain has no accounts department that checks passports. Ownership *is*
the knowledge of a private key: the ledger says "these coins belong to the
address ``B...``", and only somebody who can produce a signature that matches
that address may move them. This module contains the two pieces needed for that:

* **ECDSA signatures** over the curve secp256k1, the scheme of Bitcoin and
  Ethereum.
* **Addresses**, short hashes of a public key with a built-in checksum.

How the signatures work, in one paragraph. The points of the curve
``y^2 = x^3 + 7`` (with coordinates that are integers modulo a prime) can be
added to each other, and adding a fixed point ``G`` to itself ``d`` times is
quick even when ``d`` has 78 decimal digits. The way back, finding ``d`` from
``d * G``, would take longer than the age of the universe. So ``d`` is the
private key and the point ``d * G`` is the public key.

Warning:
    This is teaching code. The arithmetic is correct and is tested against
    published vectors and a professional library, but it is **not constant
    time**: how long a signature takes depends on the secret key, and an
    attacker who can measure that may recover the key. Never use it to protect
    real money; use a vetted library such as libsecp256k1.
"""

import hmac
import secrets
from collections.abc import Iterator
from functools import lru_cache

from blockchain_demo.utils import is_hex, sha256

# --- The curve ---------------------------------------------------------------
# The parameters of secp256k1 are public constants (SEC 2, section 2.4.1).

_P = 2**256 - 2**32 - 977
"""The prime of the field: coordinates are integers modulo ``_P``."""

_N = 0xFFFFFFFF_FFFFFFFF_FFFFFFFF_FFFFFFFE_BAAEDCE6_AF48A03B_BFD25E8C_D0364141
"""The order of the group: ``_N * G`` is the point at infinity, so keys are modulo ``_N``."""

_B = 7
"""The constant term of the curve equation ``y^2 = x^3 + 7``."""

_Point = tuple[int, int, int]
"""A curve point in Jacobian coordinates.

``(X, Y, Z)`` stands for the ordinary point ``(X / Z^2, Y / Z^3)``. Adding points
in the ordinary form needs a modular division every time, which costs as much as
dozens of multiplications. Carrying the denominator along in ``Z`` postpones all
those divisions to a single one at the very end.
"""

_INFINITY: _Point = (1, 1, 0)
"""The neutral element, the "zero" of point addition. Any point with ``Z = 0`` is it."""

_G: _Point = (
    0x79BE667E_F9DCBBAC_55A06295_CE870B07_029BFCDB_2DCE28D9_59F2815B_16F81798,
    0x483ADA77_26A3C465_5DA4FBFC_0E1108A8_FD17B448_A6855419_9C47D08F_FB10D4B8,
    1,
)
"""The generator, the agreed starting point of every public key."""

# --- Sizes and encodings -----------------------------------------------------

_KEY_SIZE = 32
_PUBLIC_KEY_SIZE = 33
_SIGNATURE_SIZE = 64

_VERIFY_CACHE_SIZE = 10_000

_ACCOUNT_VERSION = 0x19
_CONTRACT_VERSION = 0x1C
_ADDRESS_VERSIONS = (_ACCOUNT_VERSION, _CONTRACT_VERSION)
_ADDRESS_PAYLOAD_SIZE = 20
_MAX_ADDRESS_LENGTH = 34

_CHECKSUM_SIZE = 4
_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BASE58_DIGITS = {character: digit for digit, character in enumerate(_BASE58_ALPHABET)}


# --- Keys --------------------------------------------------------------------


def generate_private_key() -> bytes:
    """Return a new random private key.

    The randomness comes from the operating system through :mod:`secrets`. The
    ordinary :mod:`random` module is predictable, and a predictable key is a
    stolen key.

    Nobody checks whether the key is already taken: there are about ``2**256``
    of them, so a collision will not happen in practice.
    """
    return (secrets.randbelow(_N - 1) + 1).to_bytes(_KEY_SIZE, "big")


def is_valid_private_key(key: bytes) -> bool:
    """Tell whether ``key`` is 32 bytes that encode a number from 1 to ``n - 1``."""
    return isinstance(key, bytes) and len(key) == _KEY_SIZE and 1 <= int.from_bytes(key, "big") < _N


def public_key_from_private(private_key: bytes) -> bytes:
    """Return the public key that belongs to a private key.

    The result is the *compressed* SEC 1 encoding. For every ``x`` on the curve
    there are only two possible ``y``, one even and one odd, so ``x`` and one
    prefix byte (``02`` even, ``03`` odd) are enough: 33 bytes instead of 65.

    Raises:
        ValueError: If the private key is not valid.
    """
    x, y = _to_affine(_multiply(_secret_number(private_key), _G))
    prefix = b"\x03" if y % 2 else b"\x02"
    return prefix + x.to_bytes(_KEY_SIZE, "big")


def _secret_number(private_key: bytes) -> int:
    # The message must not contain the key: errors end up in log files.
    if not is_valid_private_key(private_key):
        raise ValueError("a private key must be 32 bytes that encode a number from 1 to n - 1")
    return int.from_bytes(private_key, "big")


def _decode_public_key(public_key: bytes) -> _Point | None:
    """Return the point of a compressed public key, or ``None`` when there is none.

    Checking that the point is on the curve is not a formality. The addition
    formulas never use the constant 7, so they would happily calculate on a
    *different*, weaker curve that an attacker picked.
    """
    if len(public_key) != _PUBLIC_KEY_SIZE or public_key[0] not in (2, 3):
        return None
    x = int.from_bytes(public_key[1:], "big")
    if x >= _P:
        return None  # x - _P would be a second encoding of the same key
    y_squared = (x * x * x + _B) % _P
    # This power is the square root, because _P leaves remainder 3 when divided
    # by 4. When y_squared has no square root the result is meaningless, so check.
    y = pow(y_squared, (_P + 1) // 4, _P)
    if y * y % _P != y_squared:
        return None
    if y % 2 != public_key[0] % 2:
        y = _P - y
    return x, y, 1


# --- Signatures --------------------------------------------------------------


def sign(private_key: bytes, message: bytes) -> bytes:
    """Sign a message.

    Every signature needs a fresh secret number, the nonce ``k``. It is the
    dangerous part of ECDSA: two signatures with the same ``k`` reveal the
    private key with school algebra, which is how the PlayStation 3 was broken.
    So ``k`` is not random here, but derived from the key and the message as
    RFC 6979 prescribes. Signing the same message twice gives the same bytes.

    If ``(r, s)`` is a valid signature, so is ``(r, n - s)``. Anybody could thus
    change a transaction's bytes, and its hash, without knowing the key. The
    protocol therefore accepts only the smaller of the two ("low S").

    Args:
        private_key: The 32-byte private key.
        message: The bytes to sign, of any length. Their SHA-256 is what is signed.

    Returns:
        64 bytes: ``r`` followed by ``s``, both big-endian.

    Raises:
        ValueError: If the private key is not valid.
        TypeError: If the message is not ``bytes``. :func:`verify` would refuse it.
    """
    secret = _secret_number(private_key)
    if type(message) is not bytes:
        raise TypeError(f"the message must be bytes, not {type(message).__name__}")
    digest = sha256(message)
    nonces = _deterministic_nonces(private_key, digest)
    while True:
        nonce = next(nonces)
        x, _ = _to_affine(_multiply(nonce, _G))
        r = x % _N
        s = pow(nonce, -1, _N) * (int.from_bytes(digest, "big") + r * secret) % _N
        if r != 0 and s != 0:  # demanded by the standard, never seen in practice
            low_s = min(s, _N - s)
            return r.to_bytes(_KEY_SIZE, "big") + low_s.to_bytes(_KEY_SIZE, "big")


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Tell whether ``signature`` was made for ``message`` with the matching private key.

    The arguments usually come from strangers on the network, so nothing about
    them is assumed: whatever is wrong with them, the answer is ``False`` and
    never an exception. That includes the types: only ``bytes`` will do, and a
    ``bytearray`` with the right content gives ``False`` too.

    Args:
        public_key: The compressed public key, 33 bytes.
        message: The bytes that were signed.
        signature: 64 bytes, ``r`` followed by a low ``s``.
    """
    if not all(type(value) is bytes for value in (public_key, message, signature)):
        return False
    if len(public_key) != _PUBLIC_KEY_SIZE or len(signature) != _SIGNATURE_SIZE:
        return False
    return _verify_digest(public_key, sha256(message), signature)


@lru_cache(maxsize=_VERIFY_CACHE_SIZE)
def _verify_digest(public_key: bytes, digest: bytes, signature: bytes) -> bool:
    """Do the work of :func:`verify` for a message that is already hashed.

    A node checks each transaction twice, when it enters the mempool and again
    inside a block. The answer can never change, so it is remembered. Keeping
    digests instead of messages bounds the memory that the cache can use.
    """
    r = int.from_bytes(signature[:_KEY_SIZE], "big")
    s = int.from_bytes(signature[_KEY_SIZE:], "big")
    if not (1 <= r < _N and 1 <= s <= _N // 2):
        return False
    key_point = _decode_public_key(public_key)
    if key_point is None:
        return False
    # The signer computed s = (digest + r * d) / k. Solve for k and multiply by G:
    # k * G = (digest / s) * G + (r / s) * (d * G), and d * G is the public key.
    # If the signer replaced s by n - s, this gives the mirror image of k * G,
    # which has the same x.
    s_inverse = pow(s, -1, _N)
    nonce_point = _add(
        _multiply(int.from_bytes(digest, "big") * s_inverse % _N, _G),
        _multiply(r * s_inverse % _N, key_point),
    )
    if nonce_point[2] == 0:
        return False
    x, _ = _to_affine(nonce_point)
    return x % _N == r


def _deterministic_nonces(private_key: bytes, digest: bytes, order: int = _N) -> Iterator[int]:
    """Yield the nonce candidates of RFC 6979, section 3.2, for HMAC-SHA-256.

    HMAC is used as a random number generator whose seed is the private key and
    the message digest: unpredictable without the key, yet always the same.

    Args:
        private_key: The private key, 32 bytes.
        digest: The SHA-256 digest of the message.
        order: The order of the group, a 256-bit number. It is a parameter only
            because the vectors printed in the RFC itself are for another curve.
    """
    reduced_digest = (int.from_bytes(digest, "big") % order).to_bytes(_KEY_SIZE, "big")
    seed = private_key + reduced_digest
    key = b"\x00" * 32
    value = b"\x01" * 32
    for separator in (b"\x00", b"\x01"):
        key = hmac.digest(key, value + separator + seed, "sha256")
        value = hmac.digest(key, value, "sha256")
    while True:
        value = hmac.digest(key, value, "sha256")
        candidate = int.from_bytes(value, "big")
        if 1 <= candidate < order:
            yield candidate
        key = hmac.digest(key, value + b"\x00", "sha256")
        value = hmac.digest(key, value, "sha256")


# --- Point arithmetic --------------------------------------------------------


def _double(point: _Point) -> _Point:
    """Return ``point + point``, the tangent rule. Infinity stays infinity (``Z = 0``)."""
    x, y, z = point
    y_squared = y * y % _P
    s = 4 * x * y_squared % _P
    m = 3 * x * x % _P
    x3 = (m * m - 2 * s) % _P
    y3 = (m * (s - x3) - 8 * y_squared * y_squared) % _P
    return x3, y3, 2 * y * z % _P


def _add(left: _Point, right: _Point) -> _Point:
    """Return ``left + right``, the chord rule, for any two points of the curve."""
    x1, y1, z1 = left
    x2, y2, z2 = right
    if z1 == 0:
        return right
    if z2 == 0:
        return left
    # Bring both points to a common denominator before comparing them.
    z1_squared = z1 * z1 % _P
    z2_squared = z2 * z2 % _P
    u1 = x1 * z2_squared % _P
    u2 = x2 * z1_squared % _P
    s1 = y1 * z2 * z2_squared % _P
    s2 = y2 * z1 * z1_squared % _P
    if u1 == u2:
        # Same x: either the same point, or two mirror images that cancel out.
        return _double(left) if s1 == s2 else _INFINITY
    h = u2 - u1
    r = s2 - s1
    h_squared = h * h % _P
    h_cubed = h * h_squared % _P
    v = u1 * h_squared % _P
    x3 = (r * r - h_cubed - 2 * v) % _P
    y3 = (r * (v - x3) - s1 * h_cubed) % _P
    return x3, y3, h * z1 * z2 % _P


def _to_affine(point: _Point) -> tuple[int, int]:
    """Return the ordinary ``(x, y)`` of a point other than infinity."""
    x, y, z = point
    z_inverse = pow(z, -1, _P)
    z_inverse_squared = z_inverse * z_inverse % _P
    return x * z_inverse_squared % _P, y * z_inverse_squared * z_inverse % _P


def _multiply(scalar: int, point: _Point) -> _Point:
    """Return ``scalar * point``, that is, ``point`` added to itself ``scalar`` times.

    Doing it literally would never end. *Double-and-add* reads the scalar in
    binary instead: 13 is 8 + 4 + 1, so ``13 * P = 8P + 4P + P``, and each of
    those multiples is the double of the previous one. A key of 256 bits takes 256
    doublings and about 128 additions.
    """
    result = _INFINITY
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _double(point)
        scalar >>= 1
    return result


# --- Addresses ---------------------------------------------------------------


def address_from_public_key(public_key: bytes) -> str:
    """Return the address of an account, which always starts with ``B``.

    An address is a hash and not the public key itself because it is shorter,
    and because the public key then stays unknown until its owner first spends:
    one more obstacle should the curve ever be broken. (Bitcoin applies RIPEMD-160
    after SHA-256. Python does not guarantee RIPEMD-160, so this project takes the
    first 20 bytes of a double SHA-256.)

    Only the length is checked here. Whether the bytes are a point of the curve
    is for :func:`verify` to say, and no signature verifies when they are not.

    Raises:
        ValueError: If the public key is not 33 bytes long.
    """
    if len(public_key) != _PUBLIC_KEY_SIZE:
        raise ValueError(f"a public key must be {_PUBLIC_KEY_SIZE} bytes, not {len(public_key)}")
    return _hash_to_address(_ACCOUNT_VERSION, public_key)


def contract_address(deployment: str) -> str:
    """Return the address of a contract, which always starts with ``C``.

    A contract has no private key. Its address follows from the hash of the
    transaction that deploys it, and therefore also from its code. If the chain is
    reorganised and another program is deployed instead, that one gets another
    address, so nobody can end up paying the wrong contract.

    Args:
        deployment: Hash of the deploying transaction, in hex.

    Raises:
        ValueError: If it is not a hash.
    """
    if not is_hex(deployment, 64):
        raise ValueError("a contract address needs the hash of the deploying transaction")
    return _hash_to_address(_CONTRACT_VERSION, bytes.fromhex(deployment))


def is_account_address(address: object) -> bool:
    """Tell whether ``address`` is well formed and belongs to a key, not to a contract."""
    return is_valid_address(address) and not is_contract_address(address)


def is_valid_address(address: object) -> bool:
    """Tell whether ``address`` is a well-formed account or contract address.

    Well-formed is all that can be known: whether anybody holds the matching key
    is invisible. The checksum exists because a transfer cannot be undone, and
    coins sent to a mistyped address would be lost for ever.
    """
    return _address_version(address) is not None


def is_contract_address(address: object) -> bool:
    """Tell whether ``address`` is a well-formed contract address."""
    return _address_version(address) == _CONTRACT_VERSION


def _hash_to_address(version: int, data: bytes) -> str:
    return base58check_encode(version, sha256(sha256(data))[:_ADDRESS_PAYLOAD_SIZE])


def _address_version(address: object) -> int | None:
    # The length comes first so that a huge string costs nothing to refuse.
    if not isinstance(address, str) or len(address) > _MAX_ADDRESS_LENGTH:
        return None
    try:
        version, payload = base58check_decode(address)
    except ValueError:
        return None
    if version not in _ADDRESS_VERSIONS or len(payload) != _ADDRESS_PAYLOAD_SIZE:
        return None
    return version


# --- Base58Check -------------------------------------------------------------


def base58check_encode(version: int, payload: bytes) -> str:
    """Encode bytes as text that people can copy safely.

    Base58 uses the digits and letters without ``0``, ``O``, ``I`` and ``l``,
    which look alike. The "check" is a checksum of 4 bytes, so a typing error
    goes unnoticed only once in about four billion times.

    Args:
        version: One byte that says what the payload is. With a payload of 20
            bytes, ``0x19`` always gives a text that starts with ``B`` and ``0x1c``
            one that starts with ``C``, which is why addresses use these two.
            With another version or length the first character may vary.
        payload: The bytes to encode.

    Raises:
        ValueError: If the version does not fit in one byte.
    """
    if not 0 <= version <= 0xFF:
        raise ValueError(f"the version must be between 0 and 255, not {version}")
    body = bytes([version]) + payload
    data = body + _checksum(body)
    number = int.from_bytes(data, "big")
    digits = []
    while number > 0:
        number, digit = divmod(number, 58)
        digits.append(_BASE58_ALPHABET[digit])
    # Zeros in front do not change a number, so they are written separately, one "1" each.
    leading_zeros = len(data) - len(data.lstrip(b"\x00"))
    return "1" * leading_zeros + "".join(reversed(digits))


def base58check_decode(text: str) -> tuple[int, bytes]:
    """Decode Base58Check text and verify its checksum.

    Exactly one text stands for given bytes: spaces, for example, are an error
    and are not skipped. Two spellings of one address would be two different keys
    of the ledger. The effort grows with the square of the length, so limit the
    length of text from strangers first.

    Returns:
        The version and the payload.

    Raises:
        ValueError: If a character is not Base58, the text is too short, or the
            checksum does not match.
    """
    number = 0
    for character in text:
        if character not in _BASE58_DIGITS:
            raise ValueError(f"{character!r} is not a Base58 character")
        number = number * 58 + _BASE58_DIGITS[character]
    leading_zeros = len(text) - len(text.lstrip(_BASE58_ALPHABET[0]))
    data = bytes(leading_zeros) + number.to_bytes((number.bit_length() + 7) // 8, "big")
    if len(data) < 1 + _CHECKSUM_SIZE:
        raise ValueError("the text is too short to hold a version and a checksum")
    body, checksum = data[:-_CHECKSUM_SIZE], data[-_CHECKSUM_SIZE:]
    if _checksum(body) != checksum:
        raise ValueError("the checksum does not match")
    return body[0], body[1:]


def _checksum(body: bytes) -> bytes:
    return sha256(sha256(body))[:_CHECKSUM_SIZE]
