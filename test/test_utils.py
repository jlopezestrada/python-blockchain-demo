import hashlib
import inspect
import json
from collections import OrderedDict

import pytest

from blockchain_demo import errors, utils
from blockchain_demo.errors import SerializationError
from blockchain_demo.utils import (
    MAX_INT,
    canonical_json,
    hash_object,
    is_hex,
    now_ms,
    parse_json,
    require_int,
    require_keys,
    require_str,
)

HIGH_SURROGATE, LOW_SURROGATE = "\ud83d", "\ude00"

# --- Canonical JSON -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, b"null"),
        (True, b"true"),
        (False, b"false"),
        (0, b"0"),
        (-7, b"-7"),
        (MAX_INT, b"9007199254740991"),
        ("", b'""'),
        ('say "hi"\n', b'"say \\"hi\\"\\n"'),
        ("José", b'"Jos\\u00e9"'),
        ("😀", b'"\\ud83d\\ude00"'),
        ([], b"[]"),
        ([1, "a", [None]], b'[1,"a",[null]]'),
        ((1, (2,)), b"[1,[2]]"),
        ({}, b"{}"),
        ({"b": 1, "a": {"d": [], "c": 2}}, b'{"a":{"c":2,"d":[]},"b":1}'),
    ],
)
def test_canonical_json_is_one_exact_byte_string(value, expected):
    assert canonical_json(value) == expected


def test_canonical_json_does_not_depend_on_the_order_of_insertion():
    pairs = [("z", 1), ("a", 2), ("M", 3), ("é", 4)]
    assert canonical_json(dict(pairs)) == canonical_json(OrderedDict(reversed(pairs)))
    assert canonical_json(dict(pairs)) == b'{"M":3,"a":2,"z":1,"\\u00e9":4}'


@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        (1.0, "float"),
        (float("nan"), "float"),
        (b"bytes", "bytes"),
        ({1, 2}, "set"),
        (object(), "object"),
    ],
)
@pytest.mark.parametrize(
    "wrap",
    [
        lambda value: value,
        lambda value: [value],
        lambda value: (1, value),
        lambda value: {"a": {"b": [value]}},
    ],
    ids=["bare", "list", "tuple", "nested"],
)
def test_canonical_json_refuses_ambiguous_values_at_any_depth(value, type_name, wrap):
    with pytest.raises(SerializationError) as caught:
        canonical_json(wrap(value))
    assert str(caught.value) == f"{type_name} values cannot be hashed or stored"


@pytest.mark.parametrize(("key", "type_name"), [(1, "int"), (None, "NoneType"), (True, "bool")])
def test_canonical_json_refuses_keys_that_json_would_convert(key, type_name):
    # json.dumps() turns the key 1 into "1", so two different dicts would look the same.
    with pytest.raises(SerializationError, match=f"^object keys must be strings, not {type_name}$"):
        canonical_json([{key: "value"}])


def test_canonical_json_refuses_integers_that_python_cannot_write():
    with pytest.raises(SerializationError, match=r"^an integer is too large"):
        canonical_json({"amount": 10**5_000})


# --- Parsing --------------------------------------------------------------------------


@pytest.mark.parametrize("text", ['{"a": [1, "é"]}', '{"a": [1, "é"]}'.encode()])
def test_parse_json_reads_text_and_bytes(text):
    assert parse_json(text) == {"a": [1, "é"]}


@pytest.mark.parametrize(
    "text",
    [
        "",
        b"",
        "{",
        "{'a': 1}",
        '{"a": 1} trailing',
        b'"\xff"',
        "[" * 200_000,
        '{"a":' * 200_000,
        "9" * 5_000,
        '{"a": NaN}',
        "-Infinity",
        '{"amount": 1, "amount": 1000}',
        '[{"a": {"b": 1, "b": 1}}]',
    ],
    ids=[
        *("empty", "no-bytes", "open", "quotes", "rest", "not-utf8", "lists", "objects", "digits"),
        *("nan", "infinity", "twice", "twice-inside"),
    ],
)
def test_parse_json_has_a_single_kind_of_error(text):
    with pytest.raises(SerializationError, match=r"^not valid JSON: "):
        parse_json(text)


# --- Hashes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "digest"),
    [
        (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
        (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    ],
)
def test_sha256_published_vectors(data, digest):
    assert utils.sha256(data) == bytes.fromhex(digest)
    assert utils.sha256_hex(data) == digest


def test_hash_object_is_the_hash_of_the_canonical_json():
    assert hash_object({"b": 1, "a": "é"}) == hashlib.sha256(b'{"a":"\\u00e9","b":1}').hexdigest()


def test_values_that_python_calls_equal_have_different_hashes():
    assert 1 == True
    assert len({hash_object(value) for value in ([1], [True], ["1"], [None], [])}) == 5


@pytest.mark.parametrize(
    ("value", "length", "expected"),
    [
        ("00ff", 4, True),
        ("0123456789abcdef", 16, True),
        ("", 0, True),
        ("00f", 4, False),
        ("00fff", 4, False),
        ("00FF", 4, False),
        ("00fg", 4, False),
        ("0x0f", 4, False),
        (" 0f ", 4, False),
        ("00f\n", 4, False),
        ("\u0660" * 4, 4, False),  # digits, but not ours
        (b"00ff", 4, False),
        (["0", "0", "f", "f"], 4, False),
        (None, 4, False),
        (1234, 4, False),
    ],
)
def test_is_hex(value, length, expected):
    assert is_hex(value, length) is expected


def test_now_ms_rounds_down_to_integer_milliseconds(monkeypatch):
    monkeypatch.setattr("time.time_ns", lambda: 1_735_689_600_123_999_999)
    assert now_ms() == 1_735_689_600_123
    assert type(now_ms()) is int


# --- Checks of values from outside ----------------------------------------------------


@pytest.mark.parametrize("value", [0, 1, MAX_INT])
def test_require_int_returns_what_is_in_range(value):
    assert require_int(value, "amount") == value


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (-1, "-1"),
        (MAX_INT + 1, "9007199254740992"),
        (10**20 - 1, "99999999999999999999"),
        (10**20, "a number of more than 20 digits"),
        (-(10**20), "a number of more than 20 digits"),
    ],
)
def test_require_int_refuses_what_is_out_of_range(value, shown):
    with pytest.raises(SerializationError) as caught:
        require_int(value, "amount")
    assert str(caught.value) == f"amount must be between 0 and {MAX_INT}, got {shown}"


def test_require_int_can_report_numbers_that_python_cannot_write():
    with pytest.raises(SerializationError, match=r"got a number of more than 20 digits$"):
        require_int(10**5_000, "amount")


@pytest.mark.parametrize(("value", "accepted"), [(2, False), (3, True), (5, True), (6, False)])
def test_require_int_bounds_are_inclusive(value, accepted):
    if accepted:
        assert require_int(value, "size", 3, 5) == value
    else:
        with pytest.raises(SerializationError, match=f"^size must be between 3 and 5, got {value}"):
            require_int(value, "size", 3, 5)


@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        (True, "bool"),
        (False, "bool"),
        (1.0, "float"),
        ("1", "str"),
        (None, "NoneType"),
        ([1], "list"),
    ],
)
def test_require_int_refuses_other_types(value, type_name):
    with pytest.raises(SerializationError, match=f"^fee must be an integer, not {type_name}$"):
        require_int(value, "fee")


@pytest.mark.parametrize("value", ["", "abc", "José 😀", "\ud7ff\ue000"])
def test_require_str_returns_what_is_fine(value):
    assert require_str(value, "memo", 6) == value


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (b"abc", "memo must be a string, not bytes"),
        (5, "memo must be a string, not int"),
        (None, "memo must be a string, not NoneType"),
        ("abcdefg", "memo must have at most 6 characters"),
        ("a" + HIGH_SURROGATE, "memo is not valid text"),
        ("\ud800", "memo is not valid text"),
        ("\udfff!", "memo is not valid text"),
        # Python keeps the two halves apart, but they have the JSON form of one emoji.
        (HIGH_SURROGATE + LOW_SURROGATE, "memo is not valid text"),
    ],
)
def test_require_str_refuses_the_rest(value, message):
    with pytest.raises(SerializationError) as caught:
        require_str(value, "memo", 6)
    assert str(caught.value) == message


def test_two_halves_of_an_emoji_would_collide_with_the_emoji():
    # The reason for refusing surrogates: different strings, one hash.
    assert HIGH_SURROGATE + LOW_SURROGATE != "😀"
    assert hash_object(HIGH_SURROGATE + LOW_SURROGATE) == hash_object("😀")


def test_require_keys_returns_the_same_object():
    value = {"a": 1, "b": 2}
    assert require_keys(value, "thing", {"a", "b"}) is value
    assert require_keys({}, "thing", frozenset()) == {}


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ([], "thing must be an object, not list"),
        (None, "thing must be an object, not NoneType"),
        ("ab", "thing must be an object, not str"),
        ({}, "thing is missing a, b"),
        ({"b": 1, "c": 1}, "thing is missing a"),
        ({"a": 1, "b": 1, "d": 1, "c": 1}, "thing has unexpected c, d"),
        ({"a": 1, "b": 1, 5: 1, "4": 1}, "thing has unexpected 4, 5"),
    ],
)
def test_require_keys_wants_exactly_those_keys(value, message):
    with pytest.raises(SerializationError) as caught:
        require_keys(value, "thing", {"a", "b"})
    assert str(caught.value) == message


# --- Errors ---------------------------------------------------------------------------


def test_one_type_catches_every_error_of_the_package():
    classes = [
        item
        for _, item in inspect.getmembers(errors, inspect.isclass)
        if item.__module__ == errors.__name__
    ]
    assert {errors.StorageError, errors.InvalidTransactionError, errors.NetworkError} <= {*classes}
    assert all(issubclass(item, errors.BlockchainError) for item in classes)
    assert not issubclass(errors.BlockchainError, ValueError | OSError)


def test_block_errors_carry_a_code():
    error = errors.InvalidBlockError("bad_proof", "too few zeros")
    assert (error.code, str(error)) == ("bad_proof", "too few zeros")
    orphan = errors.UnknownParentError("who is that?")
    assert (orphan.code, str(orphan)) == ("unknown_parent", "who is that?")
    assert isinstance(orphan, errors.InvalidBlockError)


def test_assembler_errors_name_the_line_if_there_is_one():
    with_line = errors.AssemblerError("unknown instruction", 3)
    assert (with_line.line, str(with_line)) == (3, "line 3: unknown instruction")
    without = errors.AssemblerError("no code")
    assert (without.line, str(without)) == (0, "no code")


def test_max_int_is_exact_in_javascript():
    # 2**53 is where a double, the only number of JavaScript, starts to skip integers.
    assert float(MAX_INT) != float(MAX_INT + 1)
    assert float(MAX_INT + 1) == float(MAX_INT + 2)
    assert json.loads(json.dumps(MAX_INT)) == MAX_INT
