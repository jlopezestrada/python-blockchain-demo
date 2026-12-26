import hashlib
import random
from itertools import islice

import pytest

from blockchain_demo import crypto
from blockchain_demo.errors import SerializationError
from blockchain_demo.utils import MAX_INT, canonical_json

P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141

KEY = bytes.fromhex("e91671c46231f833a6406ccbea0e3e392c76c167bac1cb013f6f1013980455c2")
PUBLIC_KEY = crypto.public_key_from_private(KEY)
MESSAGE = b"pay 5 coins to Bob"
SIGNATURE = crypto.sign(KEY, MESSAGE)


def key_bytes(number):
    return number.to_bytes(32, "big")


def digest_number(message):
    return int.from_bytes(hashlib.sha256(message).digest(), "big") % N


def random_key(rng):
    return key_bytes(rng.randrange(1, N))


def encode_point(point):
    x, y = crypto._to_affine(point)
    return bytes([2 + y % 2]) + key_bytes(x)


def negate(point):
    x, y, z = point
    return x, P - y, z


def same_point(left, right):
    if left[2] == 0 or right[2] == 0:
        return left[2] == right[2]
    return crypto._to_affine(left) == crypto._to_affine(right)


# --- Keys ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (1, "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"),
        (2, "02c6047f9441ed7d6d3045406e95c07cd85c778e4b8cef3ca7abac09b95c709ee5"),
        (3, "02f9308a019258c31049344f85f89d5229b531c845836f99b08601f113bce036f9"),
        (20, "024ce119c96e2fa357200b559b2f7dd5a5f02d5290aff74b03f3e471b273211c97"),
        (
            112233445566778899,
            "02a90cc3d3f3e146daadfc74ca1372207cb4b725ae708cef713a98edd73d99ef29",
        ),
        (
            0xAA5E28D6A97A2479A65527F7290311A3624D4CC0FA1578598EE3C2613BF99522,
            "0234f9460f0e4f08393d192b3c5133a6ba099aa0ad9fd54ebccfacdfa239ff49c6",
        ),
        (N - 1, "0379be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"),
    ],
)
def test_known_multiples_of_the_generator(number, expected):
    assert crypto.public_key_from_private(key_bytes(number)).hex() == expected


def test_generated_keys_are_valid_and_differ():
    keys = {crypto.generate_private_key() for _ in range(50)}
    assert len(keys) == 50
    assert all(crypto.is_valid_private_key(key) for key in keys)


@pytest.mark.parametrize(("drawn", "expected"), [(0, 1), (N - 2, N - 1)])
def test_generated_keys_cover_the_whole_range(monkeypatch, drawn, expected):
    def randbelow(bound):
        assert bound == N - 1
        return drawn

    monkeypatch.setattr("blockchain_demo.crypto.secrets.randbelow", randbelow)
    assert crypto.generate_private_key() == key_bytes(expected)


@pytest.mark.parametrize("number", [1, 2, N - 1])
def test_private_keys_in_range_are_valid(number):
    assert crypto.is_valid_private_key(key_bytes(number))


INVALID_PRIVATE_KEYS = [
    b"",
    key_bytes(0),
    key_bytes(N),
    key_bytes(N + 1),
    b"\xff" * 32,
    b"\x01" * 31,
    b"\x01" * 33,
    "01" * 16,
    bytearray(key_bytes(1)),
    None,
    1,
]


@pytest.mark.parametrize("key", INVALID_PRIVATE_KEYS)
def test_invalid_private_keys_are_refused(key):
    assert not crypto.is_valid_private_key(key)
    with pytest.raises(ValueError, match="private key must be"):
        crypto.public_key_from_private(key)
    with pytest.raises(ValueError, match="private key must be"):
        crypto.sign(key, MESSAGE)


def test_error_message_does_not_leak_the_key():
    almost_a_key = b"\x5a" * 31
    with pytest.raises(ValueError, match="private key") as caught:
        crypto.sign(almost_a_key, MESSAGE)
    assert "5a5a" not in str(caught.value)
    assert "ZZ" not in str(caught.value)


# --- Point arithmetic -----------------------------------------------------------


def test_group_laws():
    rng = random.Random(1)
    g = crypto._G
    a, b, c = (crypto._multiply(rng.randrange(1, N), g) for _ in range(3))
    assert same_point(crypto._add(a, b), crypto._add(b, a))
    assert same_point(crypto._add(crypto._add(a, b), c), crypto._add(a, crypto._add(b, c)))
    assert same_point(crypto._add(a, a), crypto._double(a))
    # The same point with another denominator must be recognised as the same.
    rescaled = (a[0] * 4 % P, a[1] * 8 % P, a[2] * 2 % P)
    assert same_point(crypto._add(a, rescaled), crypto._double(a))


def test_infinity_is_the_neutral_element():
    g, infinity = crypto._G, crypto._INFINITY
    assert crypto._add(g, infinity) == g
    assert crypto._add(infinity, g) == g
    assert crypto._add(infinity, infinity)[2] == 0
    assert crypto._double(infinity)[2] == 0
    assert crypto._add(g, negate(g))[2] == 0


def test_multiplication_is_repeated_addition():
    total = crypto._INFINITY
    for scalar in range(40):
        assert same_point(crypto._multiply(scalar, crypto._G), total) or scalar == 0
        total = crypto._add(total, crypto._G)
    for scalar in (0, N, 2 * N):
        assert crypto._multiply(scalar, crypto._G)[2] == 0
    assert same_point(crypto._multiply(N + 5, crypto._G), crypto._multiply(5, crypto._G))


# --- Signing --------------------------------------------------------------------

# RFC 6979 prints no secp256k1 vectors. These have been in circulation since 2013
# and are in the test suites of most Bitcoin libraries.
SECP256K1_VECTORS = [
    (
        1,
        "Satoshi Nakamoto",
        0x8F8A276C19F4149656B280621E358CCE24F5F52542772691EE69063B74F15D15,
        "934b1ea10a4b3c1757e2b0c017d0b6143ce3c9a7e6a4a49860d7a6ab210ee3d8"
        "2442ce9d2b916064108014783e923ec36b49743e2ffa1c4496f01a512aafd9e5",
    ),
    (
        1,
        "All those moments will be lost in time, like tears in rain. Time to die...",
        0x38AA22D72376B4DBC472E06C3BA403EE0A394DA63FC58D88686C611ABA98D6B3,
        "8600dbd41e348fe5c9465ab92d23e3db8b98b873beecd930736488696438cb6b"
        "547fe64427496db33bf66019dacbf0039c04199abb0122918601db38a72cfc21",
    ),
    (
        N - 1,
        "Satoshi Nakamoto",
        0x33A19B60E25FB6F4435AF53A3D42D493644827367E6453928554F43E49AA6F90,
        "fd567d121db66e382991534ada77a6bd3106f0a1098c231e47993447cd6af2d0"
        "6b39cd0eb1bc8603e159ef5c20a5c8ad685a45b06ce9bebed3f153d10d93bed5",
    ),
    (
        0xF8B8AF8CE3C7CCA5E300D33939540C10D45CE001B8F252BFBC57BA0342904181,
        "Alan Turing",
        0x525A82B70E67874398067543FD84C83D30C175FDC45FDEEE082FE13B1D7CFDF1,
        "7063ae83e7f62bbb171798131b4a0564b956930092b33b07b395615d9ec7e15c"
        "58dfcc1e00a35e1572f366ffe34ba0fc47db1e7189759b9fb233c5b05ab388ea",
    ),
    (
        0xE91671C46231F833A6406CCBEA0E3E392C76C167BAC1CB013F6F1013980455C2,
        "There is a computer disease that anybody who works with computers knows about. "
        "It's a very serious disease and it interferes completely with the work. "
        "The trouble with computers is that you 'play' with them!",
        0x1F4B84C23A86A221D233F2521BE018D9318639D5B8BBD6374A8A59232D16AD3D,
        "b552edd27580141f3b2a5463048cb7cd3e047b97c9f98076c32dbdf85a68718b"
        "279fa72dd19bfae05577e06c7c0c1900c371fcd5893f7e1d56a37d30174671f6",
    ),
]


@pytest.mark.parametrize(("number", "text", "nonce", "signature"), SECP256K1_VECTORS)
def test_published_deterministic_signatures(number, text, nonce, signature):
    key, message = key_bytes(number), text.encode()
    digest = hashlib.sha256(message).digest()
    assert next(crypto._deterministic_nonces(key, digest)) == nonce
    assert crypto.sign(key, message).hex() == signature
    assert crypto.verify(crypto.public_key_from_private(key), message, bytes.fromhex(signature))


@pytest.mark.parametrize(
    ("message", "nonce"),
    [
        (b"sample", 0xA6E3C57DD01ABE90086538398355DD4C3B17AA873382B0F24D6129493D8AAD60),
        (b"test", 0xD16B6AE827F17175E040871A1C7EC3500192C4C92677336EC2537ACAEE0008E0),
    ],
)
def test_nonces_printed_in_rfc_6979(message, nonce):
    # Appendix A.2.5, curve P-256 with SHA-256.
    order = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    key = bytes.fromhex("C9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721")
    digest = hashlib.sha256(message).digest()
    assert next(crypto._deterministic_nonces(key, digest, order)) == nonce


def test_nonce_candidates_out_of_range_are_skipped():
    # With secp256k1 a rejection has odds of 1 in 2**128. An order just above 2**255
    # rejects every second candidate; the digest is below it and thus not reduced.
    order = 2**255 + 95
    digest = b"\x01" * 32
    everything = list(islice(crypto._deterministic_nonces(KEY, digest, 2**256), 40))
    in_range = [nonce for nonce in everything if nonce < order]
    assert 0 < len(in_range) < 40
    nonces = crypto._deterministic_nonces(KEY, digest, order)
    assert list(islice(nonces, len(in_range))) == in_range


def test_nonces_reduce_the_digest_modulo_the_order():
    # A digest above n is too rare to meet through SHA-256.
    large, small = b"\xff" * 32, key_bytes(2**256 - 1 - N)
    nonces = [next(crypto._deterministic_nonces(KEY, digest)) for digest in (large, small)]
    assert nonces[0] == nonces[1]


def test_sign_retries_when_s_would_be_zero(monkeypatch):
    bad_nonce, good_nonce = 12345, 67890
    # s = (digest + r * key) / nonce is zero for exactly one key.
    r = crypto._to_affine(crypto._multiply(bad_nonce, crypto._G))[0] % N
    key = key_bytes(-digest_number(MESSAGE) * pow(r, -1, N) % N)
    monkeypatch.setattr(
        crypto, "_deterministic_nonces", lambda *_: iter([bad_nonce, good_nonce, 1])
    )
    signature = crypto.sign(key, MESSAGE)
    good_r = crypto._to_affine(crypto._multiply(good_nonce, crypto._G))[0] % N
    assert signature[:32] == key_bytes(good_r)
    assert crypto.verify(crypto.public_key_from_private(key), MESSAGE, signature)


def test_signatures_are_deterministic_and_low_s():
    rng = random.Random(3)
    for length in range(0, 200, 5):
        key, message = random_key(rng), rng.randbytes(length)
        signature = crypto.sign(key, message)
        assert len(signature) == 64
        assert signature == crypto.sign(key, message)
        assert 1 <= int.from_bytes(signature[32:], "big") <= N // 2
        assert crypto.verify(crypto.public_key_from_private(key), message, signature)


@pytest.mark.parametrize("message", ["text", None, 5, bytearray(MESSAGE), memoryview(MESSAGE)])
def test_sign_refuses_what_verify_refuses(message):
    # Otherwise a correct signature of a bytearray would look invalid.
    assert not crypto.verify(PUBLIC_KEY, message, SIGNATURE)
    with pytest.raises(TypeError, match="message must be bytes, not"):
        crypto.sign(KEY, message)


# --- Verifying --------------------------------------------------------------------


def test_verify_rejects_another_message_key_or_signature():
    other_key = crypto.public_key_from_private(key_bytes(7))
    assert crypto.verify(PUBLIC_KEY, MESSAGE, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, MESSAGE + b"0", SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, b"", SIGNATURE)
    assert not crypto.verify(other_key, MESSAGE, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, crypto.sign(KEY, b"something else"))


def test_verify_rejects_every_flipped_bit():
    for position in range(64):
        tampered = bytearray(SIGNATURE)
        tampered[position] ^= 1 << (position % 8)
        assert not crypto.verify(PUBLIC_KEY, MESSAGE, bytes(tampered))
    for position in range(33):
        tampered = bytearray(PUBLIC_KEY)
        tampered[position] ^= 1 << (position % 8)
        assert not crypto.verify(bytes(tampered), MESSAGE, SIGNATURE)


def test_verify_rejects_high_s():
    # (r, n - s) satisfies the mathematics too. Accepting it would let anybody
    # change the hash of somebody else's transaction.
    r, s = SIGNATURE[:32], int.from_bytes(SIGNATURE[32:], "big")
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, r + key_bytes(N - s))


@pytest.mark.parametrize("bad", [0, N, N + 1, 2**256 - 1])
def test_verify_rejects_r_and_s_out_of_range(bad):
    r, s = SIGNATURE[:32], SIGNATURE[32:]
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, key_bytes(bad) + s)
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, r + key_bytes(bad))
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, key_bytes(bad) * 2)


def test_verify_accepts_s_up_to_exactly_half_the_order():
    # Choose r and s first and recover the public key that makes them valid:
    # key = (s * R - digest * G) / r.
    nonce_point = crypto._multiply(987654321, crypto._G)
    r = crypto._to_affine(nonce_point)[0] % N
    for s, accepted in [(N // 2, True), (N // 2 + 1, False)]:
        difference = crypto._add(
            crypto._multiply(s, nonce_point),
            negate(crypto._multiply(digest_number(MESSAGE), crypto._G)),
        )
        public_key = encode_point(crypto._multiply(pow(r, -1, N), difference))
        assert crypto.verify(public_key, MESSAGE, key_bytes(r) + key_bytes(s)) is accepted


def test_verify_reduces_the_x_coordinate_modulo_the_order():
    # A few x coordinates lie between n and p. Then r is x - n and not x.
    x = next(x for x in range(N + 1, P) if crypto._decode_public_key(b"\x02" + key_bytes(x)))
    nonce_point = crypto._decode_public_key(b"\x02" + key_bytes(x))
    r, s = x - N, 1234567
    difference = crypto._add(
        crypto._multiply(s, nonce_point),
        negate(crypto._multiply(digest_number(MESSAGE), crypto._G)),
    )
    public_key = encode_point(crypto._multiply(pow(r, -1, N), difference))
    assert crypto.verify(public_key, MESSAGE, key_bytes(r) + key_bytes(s))


def test_verify_survives_a_signature_that_leads_to_infinity():
    # digest * G + r * key = 0 for this r, whatever s is.
    r = -digest_number(MESSAGE) * pow(int.from_bytes(KEY, "big"), -1, N) % N
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, key_bytes(r) + key_bytes(5))


def test_verify_survives_adding_a_point_to_itself():
    # digest * G == r * key for this r, so the last addition is a doubling.
    r = digest_number(MESSAGE) * pow(int.from_bytes(KEY, "big"), -1, N) % N
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, key_bytes(r) + key_bytes(5))


def test_public_keys_that_are_not_points_are_rejected():
    x = PUBLIC_KEY[1:]
    assert crypto._decode_public_key(PUBLIC_KEY) is not None
    # Without this check x = p + 1 would be a second name for the key with x = 1.
    assert crypto._decode_public_key(b"\x02" + key_bytes(1)) is not None
    not_points = [
        b"\x02" + key_bytes(P + 1),
        b"\x02" + key_bytes(P),
        b"\x02" + b"\xff" * 32,
        b"\x02" + key_bytes(5),  # 5**3 + 7 has no square root
        b"\x02" + key_bytes(0),
        *(bytes([prefix]) + x for prefix in (0, 1, 4, 5, 6, 7, 255)),
        b"\x00" * 33,
    ]
    for public_key in not_points:
        assert crypto._decode_public_key(public_key) is None
        assert not crypto.verify(public_key, MESSAGE, SIGNATURE)
    assert crypto._decode_public_key(b"") is None
    assert crypto._decode_public_key(PUBLIC_KEY + b"\x00") is None


@pytest.mark.parametrize("junk", [b"", b"\x00", SIGNATURE[:63], SIGNATURE + b"\x00", bytes(10_000)])
def test_verify_never_raises_on_wrong_lengths(junk):
    assert not crypto.verify(junk, MESSAGE, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, junk)
    assert not crypto.verify(PUBLIC_KEY, junk, SIGNATURE)
    assert not crypto.verify(junk, junk, junk)


def test_verify_accepts_no_padded_or_trimmed_numbers():
    # The numbers are the same, but the bytes, and so a transaction's hash, are not.
    message = next(m for m in (b"%d" % i for i in range(5000)) if crypto.sign(KEY, m)[32] == 0)
    signature = crypto.sign(KEY, message)
    r, s = signature[:32], signature[32:]
    assert crypto.verify(PUBLIC_KEY, message, r + s)
    assert not crypto.verify(PUBLIC_KEY, message, r + b"\x00" + s)
    assert not crypto.verify(PUBLIC_KEY, message, b"\x00" + r + s)
    assert not crypto.verify(PUBLIC_KEY, message, r + s[1:])


@pytest.mark.parametrize("junk", [None, 0, 1.5, "ab", [], {}, [1, 2], bytearray(64), object()])
def test_verify_never_raises_on_wrong_types(junk):
    assert not crypto.verify(junk, MESSAGE, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, junk, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, junk)


def test_verify_never_raises_on_a_subclass_of_bytes():
    class Unhashable(bytes):
        __hash__ = None

    assert not crypto.verify(Unhashable(PUBLIC_KEY), MESSAGE, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, Unhashable(MESSAGE), SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, MESSAGE, Unhashable(SIGNATURE))


def test_verify_never_raises_on_random_bytes():
    rng = random.Random(4)
    for _ in range(100):
        public_key = bytes([rng.choice((2, 3))]) + rng.randbytes(32)
        signature = rng.randbytes(32) + b"\x00" + rng.randbytes(31)
        assert crypto.verify(public_key, rng.randbytes(20), signature) is False


def test_verify_remembers_results():
    crypto._verify_digest.cache_clear()
    assert crypto.verify(PUBLIC_KEY, MESSAGE, SIGNATURE)
    assert crypto.verify(PUBLIC_KEY, MESSAGE, SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, b"other", SIGNATURE)
    assert not crypto.verify(PUBLIC_KEY, b"other", SIGNATURE)
    info = crypto._verify_digest.cache_info()
    assert (info.hits, info.misses) == (2, 2)
    assert info.maxsize is not None


# --- Cross-check with a professional library ----------------------------------------


@pytest.fixture
def library():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    class Library:
        algorithm = ec.ECDSA(hashes.SHA256())

        def private_key(self, key):
            return ec.derive_private_key(int.from_bytes(key, "big"), ec.SECP256K1())

        def public_key(self, key):
            return (
                self.private_key(key)
                .public_key()
                .public_bytes(
                    serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint
                )
            )

        def sign(self, key, message, algorithm=None):
            """Return (r, s) as the library made them, so s may be high."""
            signature = self.private_key(key).sign(message, algorithm or self.algorithm)
            return utils.decode_dss_signature(signature)

        def verify(self, public_key, message, signature):
            """Raise InvalidSignature unless the signature is right."""
            r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
            point = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), public_key)
            point.verify(utils.encode_dss_signature(r, s), message, self.algorithm)

        def deterministic_algorithm(self):
            from cryptography.exceptions import UnsupportedAlgorithm

            try:
                algorithm = ec.ECDSA(hashes.SHA256(), deterministic_signing=True)
                self.sign(KEY, b"", algorithm)
            except (TypeError, UnsupportedAlgorithm):
                pytest.skip("this version of cryptography or OpenSSL has no RFC 6979")
            return algorithm

    return Library()


def test_library_accepts_our_keys_and_signatures(library):
    rng = random.Random(5)
    keys = [key_bytes(1), key_bytes(N - 1), *(random_key(rng) for _ in range(40))]
    for key in keys:
        message = rng.randbytes(rng.randrange(100))
        public_key = crypto.public_key_from_private(key)
        assert public_key == library.public_key(key)
        library.verify(public_key, message, crypto.sign(key, message))


def test_library_rejects_what_we_reject(library):
    from cryptography.exceptions import InvalidSignature

    assert not crypto.verify(PUBLIC_KEY, MESSAGE + b"!", SIGNATURE)
    with pytest.raises(InvalidSignature):
        library.verify(PUBLIC_KEY, MESSAGE + b"!", SIGNATURE)


def test_we_accept_the_signatures_of_the_library(library):
    rng = random.Random(6)
    high_s_seen = 0
    for _ in range(40):
        key, message = random_key(rng), rng.randbytes(rng.randrange(100))
        public_key = library.public_key(key)
        r, s = library.sign(key, message)
        low, high = min(s, N - s), max(s, N - s)
        high_s_seen += s == high
        assert crypto.verify(public_key, message, key_bytes(r) + key_bytes(low))
        assert not crypto.verify(public_key, message, key_bytes(r) + key_bytes(high))
        assert not crypto.verify(public_key, message + b"!", key_bytes(r) + key_bytes(low))
    # The library picks random nonces, so all 40 being low has odds of 1 in 2**40.
    assert high_s_seen > 0


def test_library_derives_the_same_signature_bytes(library):
    algorithm = library.deterministic_algorithm()
    rng = random.Random(7)
    for _ in range(40):
        key, message = random_key(rng), rng.randbytes(rng.randrange(100))
        r, s = library.sign(key, message, algorithm)
        assert crypto.sign(key, message) == key_bytes(r) + key_bytes(min(s, N - s))


# --- Base58Check ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "payload", "text"),
    [
        # The address of the first Bitcoin block.
        (0, "62e907b15cbf27d5425399ebf6f0fb50ebb88f18", "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"),
        (0, "00" * 20, "1111111111111111111114oLvT2"),
        # The private key 1 in the wallet import format, uncompressed and compressed.
        (0x80, "00" * 31 + "01", "5HpHagT65TZzG1PH3CSu63k8DbpvD8s5ip4nEB3kEsreAnchuDf"),
        (0x80, "00" * 31 + "0101", "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn"),
    ],
)
def test_base58check_known_values(version, payload, text):
    assert crypto.base58check_encode(version, bytes.fromhex(payload)) == text
    assert crypto.base58check_decode(text) == (version, bytes.fromhex(payload))


def test_base58check_round_trip():
    rng = random.Random(8)
    for version in (0, 1, 0x19, 0x1C, 255):
        for length in range(40):
            for payload in (bytes(length), b"\xff" * length, rng.randbytes(length)):
                text = crypto.base58check_encode(version, payload)
                assert crypto.base58check_decode(text) == (version, payload)


@pytest.mark.parametrize("version", [-1, 256])
def test_base58check_version_must_be_one_byte(version):
    with pytest.raises(ValueError, match="between 0 and 255"):
        crypto.base58check_encode(version, b"")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "too short"),
        ("1111", "too short"),
        ("z", "too short"),
        ("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNb", "checksum"),
        ("11A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "checksum"),
        (" 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "not a Base58 character"),
        ("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa\n", "not a Base58 character"),
        ("1A1zP1eP5QGefi2DMPTfTL5SLmv7Divf0a", "'0' is not a Base58 character"),
        ("O", "not a Base58 character"),
        ("I", "not a Base58 character"),
        ("l", "not a Base58 character"),
        ("é", "not a Base58 character"),
        ("१", "not a Base58 character"),
    ],
)
def test_base58check_rejects_bad_text(text, reason):
    with pytest.raises(ValueError, match=reason):
        crypto.base58check_decode(text)


# --- Addresses --------------------------------------------------------------------------


def test_address_follows_the_specification():
    digest = hashlib.sha256(hashlib.sha256(PUBLIC_KEY).digest()).digest()
    address = crypto.address_from_public_key(PUBLIC_KEY)
    assert crypto.base58check_decode(address) == (0x19, digest[:20])
    assert crypto.is_valid_address(address)
    assert not crypto.is_contract_address(address)


def test_contract_address_follows_the_specification():
    creator = crypto.address_from_public_key(PUBLIC_KEY)
    encoded = canonical_json([creator, 3])
    assert encoded == f'["{creator}",3]'.encode()
    digest = hashlib.sha256(hashlib.sha256(encoded).digest()).digest()
    address = crypto.contract_address(creator, 3)
    assert crypto.base58check_decode(address) == (0x1C, digest[:20])
    assert crypto.is_valid_address(address)
    assert crypto.is_contract_address(address)


def test_addresses_are_stable():
    # Changing how addresses are made would orphan the coins of every existing chain.
    creator = crypto.address_from_public_key(crypto.public_key_from_private(key_bytes(1)))
    assert creator == "BLfCr7j2QuJSiofzR3QmCXQA2qFetEK1ir"
    assert crypto.contract_address(creator, 0) == "Cf1ueRbUSHKZuceVcPM4wz7avNrzwn37A6"


def test_contract_addresses_differ_by_creator_and_nonce():
    creators = [crypto.address_from_public_key(bytes([2]) + key_bytes(x)) for x in range(5)]
    addresses = {crypto.contract_address(creator, n) for creator in creators for n in range(20)}
    assert len(addresses) == 100


@pytest.mark.parametrize("nonce", [-1, MAX_INT + 1, True, 1.0, "1", None])
def test_contract_address_checks_the_sequence_number(nonce):
    with pytest.raises(SerializationError, match="sequence"):
        crypto.contract_address("anybody", nonce)


@pytest.mark.parametrize("length", [0, 32, 34, 65])
def test_address_needs_a_key_of_the_right_length(length):
    with pytest.raises(ValueError, match="public key must be 33 bytes"):
        crypto.address_from_public_key(bytes(length))


@pytest.mark.parametrize(("version", "letter"), [(0x19, "B"), (0x1C, "C")])
def test_first_letter_shows_the_kind_of_address(version, letter):
    rng = random.Random(9)
    extremes = [bytes(20), b"\xff" * 20, bytes(19) + b"\x01", b"\x80" + bytes(19)]
    for payload in [*extremes, *(rng.randbytes(20) for _ in range(5000))]:
        address = crypto.base58check_encode(version, payload)
        assert address[0] == letter
        assert len(address) == 34
    # The payload is followed by four checksum bytes. The letter holds for all of them.
    lowest, highest = version << 192, (version + 1 << 192) - 1
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    for number in (lowest, highest):
        assert alphabet[number // 58**33] == letter


def test_version_alone_does_not_decide_the_first_letter():
    # Whoever picks another version or length must look at the letters again.
    assert crypto.base58check_encode(0x19, bytes(19))[0] == "3"
    assert crypto.base58check_encode(0x1D, bytes(20))[0] == "C"
    assert crypto.base58check_encode(0x1D, b"\xff" * 20)[0] == "D"


def test_generated_addresses_are_valid():
    for number in range(1, 30):
        public_key = crypto.public_key_from_private(key_bytes(number))
        address = crypto.address_from_public_key(public_key)
        assert address.startswith("B")
        assert crypto.is_valid_address(address)
        contract = crypto.contract_address(address, number)
        assert contract.startswith("C")
        assert crypto.is_contract_address(contract)


def test_typing_errors_are_detected():
    address = crypto.address_from_public_key(PUBLIC_KEY)
    for position, original in enumerate(address):
        replacement = "x" if original != "x" else "y"
        typo = address[:position] + replacement + address[position + 1 :]
        assert not crypto.is_valid_address(typo)
    swapped = address[:10] + address[11] + address[10] + address[12:]
    assert swapped != address
    assert not crypto.is_valid_address(swapped)


ADDRESS = crypto.address_from_public_key(PUBLIC_KEY)


@pytest.mark.parametrize(
    "junk",
    [
        "",
        "B",
        ADDRESS[:-1],
        ADDRESS + "1",
        "1" + ADDRESS,
        " " + ADDRESS[1:],
        ADDRESS + "\n",
        ADDRESS.lower(),
        "1" * 34,
        "B" * 1_000_000,
        crypto.base58check_encode(0x00, bytes(20)),  # a Bitcoin address
        crypto.base58check_encode(0x1A, bytes(20)),  # another version, starts with B as well
        crypto.base58check_encode(0x19, bytes(19)),
        crypto.base58check_encode(0x19, bytes(21)),
        crypto.base58check_encode(0x1C, bytes(19)),
        ADDRESS.encode(),
        None,
        0,
        True,
        [ADDRESS],
        {"address": ADDRESS},
    ],
)
def test_malformed_addresses_are_invalid(junk):
    assert not crypto.is_valid_address(junk)
    assert not crypto.is_contract_address(junk)
