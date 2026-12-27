import dataclasses
import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace

import pytest

from blockchain_demo.contracts.vm import MAX_GAS
from blockchain_demo.crypto import contract_address, sign, verify
from blockchain_demo.errors import ContractError, InvalidTransactionError, SerializationError
from blockchain_demo.transaction import Transaction, TransactionType, check_call_args
from blockchain_demo.utils import MAX_INT, canonical_json
from blockchain_demo.wallet import Wallet

ALICE = Wallet.from_demo_name("alice")
BOB = Wallet.from_demo_name("bob")
CONTRACT = contract_address(ALICE.address, 0)
CURVE_ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141

FIELDS = [field.name for field in dataclasses.fields(Transaction)]
SIGNED_TYPES = ["transfer", "deploy", "call", "stake", "unstake"]


def draft(kind="transfer", **changes):
    """Build an acceptable transaction of a type, without a signature."""
    special = {
        "coinbase": {"sender": None, "fee": 0},
        "transfer": {},
        "deploy": {"recipient": None, "data": {"name": "stop", "code": [["STOP"]]}},
        "call": {"recipient": CONTRACT, "data": {"args": ["add", 5]}},
        "stake": {"recipient": None},
        "unstake": {"recipient": None},
    }[kind]
    fields = {
        "type": TransactionType(kind),
        "chain_id": "test-0123456789abcdef",
        "sender": ALICE.address,
        "recipient": BOB.address,
        "amount": 50,
        "fee": 10,
        "sequence": 3,
        "timestamp": 1_735_689_601_000,
        **special,
        **changes,
    }
    return Transaction(**fields)


def seal(transaction, wallet=ALICE):
    """Sign whatever it is. ``Wallet.sign`` would refuse the sender of somebody else."""
    unsigned = replace(transaction, public_key=wallet.public_key, signature="")
    return replace(unsigned, signature=sign(wallet.private_key, unsigned.signing_bytes()).hex())


def signature_is_good(transaction):
    return verify(
        bytes.fromhex(transaction.public_key),
        transaction.signing_bytes(),
        bytes.fromhex(transaction.signature),
    )


PAYMENT = seal(draft(data={"memo": "lunch"}))

# --- What is hashed and signed --------------------------------------------------------

PAYMENT_JSON = (
    '{"amount":50,"chain_id":"test-0123456789abcdef","data":{"memo":"lunch"},"fee":10,'
    f'"public_key":"{ALICE.public_key}","recipient":"{BOB.address}","sender":"{ALICE.address}",'
    '"sequence":3,%s"timestamp":1735689601000,"type":"transfer"}'
)


def test_the_hash_covers_every_field_and_the_signature():
    text = PAYMENT_JSON % f'"signature":"{PAYMENT.signature}",'
    assert PAYMENT.hash == hashlib.sha256(text.encode()).hexdigest()
    assert PAYMENT.size == len(text)


def test_the_signature_covers_everything_else_after_a_prefix():
    message = b"blockchain-demo/transaction\n" + (PAYMENT_JSON % "").encode()
    assert PAYMENT.signing_bytes() == message
    assert PAYMENT.signature == sign(ALICE.private_key, message).hex()
    PAYMENT.check()


def test_signatures_made_for_something_else_are_not_valid():
    # Without the prefix, a signature for a file with this content would be a payment.
    message = (PAYMENT_JSON % "").encode()
    stolen = replace(PAYMENT, signature=sign(ALICE.private_key, message).hex())
    with pytest.raises(InvalidTransactionError, match=r"^the signature does not match"):
        stolen.check()


CHANGES = {
    "type": TransactionType.STAKE,
    "chain_id": "other-0123456789abcde",
    "sender": BOB.address,
    "recipient": ALICE.address,
    "amount": 51,
    "fee": 9,
    "sequence": 4,
    "timestamp": 1_735_689_601_001,
    "data": {"memo": "Lunch"},
    "public_key": BOB.public_key,
    "signature": ("0" if PAYMENT.signature[0] != "0" else "1") + PAYMENT.signature[1:],
}


@pytest.mark.parametrize("field", FIELDS)
def test_changing_any_field_changes_the_hash_and_is_noticed(field):
    altered = replace(PAYMENT, **{field: CHANGES[field]})
    assert altered != PAYMENT
    assert altered.hash != PAYMENT.hash
    with pytest.raises(InvalidTransactionError):
        altered.check()


@pytest.mark.parametrize(
    "field", ["chain_id", "recipient", "amount", "fee", "sequence", "timestamp", "data"]
)
def test_only_the_signature_reveals_a_plausible_change(field):
    altered = replace(PAYMENT, **{field: CHANGES[field]})
    with pytest.raises(InvalidTransactionError) as caught:
        altered.check()
    assert str(caught.value) == "the signature does not match the transaction"
    # Signed again by its owner, the same content is fine.
    seal(altered).check()


@pytest.mark.parametrize("position", range(0, 128, 9))
def test_every_part_of_the_signature_counts(position):
    digit = "1" if PAYMENT.signature[position] != "1" else "2"
    signature = PAYMENT.signature[:position] + digit + PAYMENT.signature[position + 1 :]
    with pytest.raises(InvalidTransactionError, match=r"^the signature does not match"):
        replace(PAYMENT, signature=signature).check()


def test_the_mirrored_signature_is_refused():
    # (r, n - s) is as good as (r, s) for ECDSA. If it was accepted, anyone could give a
    # payment another hash while it travels, and its sender would not find it any more.
    r, s = PAYMENT.signature[:64], int(PAYMENT.signature[64:], 16)
    twin = replace(PAYMENT, signature=r + f"{CURVE_ORDER - s:064x}")
    assert twin.hash != PAYMENT.hash
    with pytest.raises(InvalidTransactionError, match=r"^the signature does not match"):
        twin.check()


# --- Rules, one by one ----------------------------------------------------------------


@pytest.mark.parametrize("kind", SIGNED_TYPES)
def test_a_good_transaction_passes(kind):
    seal(draft(kind)).check()


@pytest.mark.parametrize(
    ("kind", "changes"),
    [
        ("transfer", {"amount": 1, "fee": 0, "sequence": 0, "timestamp": 0}),
        ("transfer", {"amount": MAX_INT, "fee": MAX_INT, "sequence": MAX_INT}),
        ("transfer", {"recipient": ALICE.address}),
        ("transfer", {"data": {"memo": ""}}),
        ("transfer", {"data": {"memo": "é" * 140}}),
        ("transfer", {"chain_id": "c" * 41}),
        ("deploy", {"amount": 0, "data": {"name": "n" * 40, "code": [["PUSH", "x" * 256]]}}),
        ("deploy", {"data": {"name": "n", "code": [["STOP"]] * 1_024}}),
        ("call", {"amount": 0, "fee": 0, "data": {"args": []}}),
        ("call", {"data": {"args": [0, MAX_INT, "", "x" * 256] * 4}}),
        ("stake", {"amount": 1}),
        ("unstake", {"amount": 1, "fee": 0}),
    ],
)
def test_the_limits_themselves_are_allowed(kind, changes):
    seal(draft(kind, **changes)).check()


BAD_FIELDS = [
    # Every type
    ("transfer", {"chain_id": ""}, "chain_id is empty"),
    ("transfer", {"chain_id": "c" * 42}, "chain_id must have at most 41 characters"),
    ("transfer", {"chain_id": 5}, "chain_id must be a string, not int"),
    ("transfer", {"amount": -1}, f"amount must be between 0 and {MAX_INT}, got -1"),
    ("transfer", {"amount": MAX_INT + 1}, f"amount must be between 0 and {MAX_INT}, got"),
    ("transfer", {"amount": True}, "amount must be an integer, not bool"),
    ("transfer", {"amount": "50"}, "amount must be an integer, not str"),
    ("transfer", {"fee": -1}, f"fee must be between 0 and {MAX_INT}, got -1"),
    ("transfer", {"fee": False}, "fee must be an integer, not bool"),
    ("transfer", {"sequence": -1}, f"sequence must be between 0 and {MAX_INT}, got -1"),
    ("transfer", {"sequence": None}, "sequence must be an integer, not NoneType"),
    ("transfer", {"timestamp": -1}, f"timestamp must be between 0 and {MAX_INT}, got -1"),
    ("transfer", {"type": "transfer"}, "type must be a TransactionType"),
    ("call", {"type": "call", "fee": 0}, "type must be a TransactionType"),
    ("transfer", {"data": []}, "data must be an object"),
    ("transfer", {"data": None}, "data must be an object"),
    # Transfer
    ("transfer", {"recipient": None}, "a transfer needs a valid recipient address"),
    ("transfer", {"recipient": "bob"}, "a transfer needs a valid recipient address"),
    ("transfer", {"recipient": ""}, "a transfer needs a valid recipient address"),
    ("transfer", {"recipient": CONTRACT}, "a transfer needs a valid recipient address"),
    ("transfer", {"recipient": 5}, "recipient must be a string, not int"),
    ("transfer", {"recipient": "B" * 65}, "recipient must have at most 64 characters"),
    ("transfer", {"amount": 0}, "a transfer must move at least 1 coin"),
    ("transfer", {"data": {"memo": "m" * 141}}, "memo must have at most 140 characters"),
    ("transfer", {"data": {"memo": 5}}, "memo must be a string, not int"),
    ("transfer", {"data": {"memo": None}}, "memo must be a string, not NoneType"),
    ("transfer", {"data": {"memo": "\ud83d\ude00"}}, "memo is not valid text"),
    ("transfer", {"data": {"note": "x"}}, "data is missing memo"),
    ("transfer", {"data": {"memo": "x", "tip": 1}}, "data has unexpected tip"),
    # Deploy
    ("deploy", {"recipient": BOB.address}, "a deployment has no recipient"),
    ("deploy", {"recipient": CONTRACT}, "a deployment has no recipient"),
    ("deploy", {"data": {}}, "data is missing code, name"),
    ("deploy", {"data": {"name": "x"}}, "data is missing code"),
    ("deploy", {"data": {"code": [["STOP"]]}}, "data is missing name"),
    ("deploy", {"data": {"name": "x", "code": [["STOP"]], "z": 1}}, "data has unexpected z"),
    ("deploy", {"data": {"name": "", "code": [["STOP"]]}}, "a contract needs a name"),
    ("deploy", {"data": {"name": " \n", "code": [["STOP"]]}}, "a contract needs a name"),
    ("deploy", {"data": {"name": 5, "code": [["STOP"]]}}, "name must be a string, not int"),
    (
        "deploy",
        {"data": {"name": "n" * 41, "code": [["STOP"]]}},
        "name must have at most 40 characters",
    ),
    ("deploy", {"data": {"name": "x", "code": []}}, "contract code is empty"),
    ("deploy", {"data": {"name": "x", "code": None}}, "contract code must be a list"),
    ("deploy", {"data": {"name": "x", "code": [["HACK"]]}}, "unknown instruction 'HACK'"),
    ("deploy", {"data": {"name": "x", "code": [["JUMP", 1]]}}, "instruction 0: the target of JUMP"),
    ("deploy", {"data": {"name": "x", "code": [["STOP"]] * 1_025}}, "more than 1024 instructions"),
    # Call
    ("call", {"recipient": None}, "a call needs the address of a contract"),
    ("call", {"recipient": BOB.address}, "a call needs the address of a contract"),
    ("call", {"recipient": "counter"}, "a call needs the address of a contract"),
    ("call", {"data": {}}, "data is missing args"),
    ("call", {"data": {"args": [], "gas": 5}}, "data has unexpected gas"),
    ("call", {"data": {"args": "add"}}, "args must be a list"),
    ("call", {"data": {"args": {"a": 1}}}, "args must be a list"),
    ("call", {"data": {"args": [1] * 17}}, "a call takes at most 16 arguments"),
    ("call", {"data": {"args": [-1]}}, "argument must be between 0 and"),
    ("call", {"data": {"args": [True]}}, "argument must be an integer, not bool"),
    ("call", {"data": {"args": [None]}}, "argument must be an integer, not NoneType"),
    ("call", {"data": {"args": [["add"]]}}, "argument must be an integer, not list"),
    ("call", {"data": {"args": ["x" * 257]}}, "argument must have at most 256 characters"),
    ("call", {"data": {"args": ["\udead"]}}, "argument is not valid text"),
    # Stake and unstake
    ("stake", {"recipient": BOB.address}, "stake has no recipient"),
    ("stake", {"amount": 0}, "stake needs an amount"),
    ("stake", {"data": {"memo": "x"}}, "data has unexpected memo"),
    ("unstake", {"recipient": BOB.address}, "unstake has no recipient"),
    ("unstake", {"amount": 0}, "unstake needs an amount"),
    ("unstake", {"data": {"memo": "x"}}, "data has unexpected memo"),
]


@pytest.mark.parametrize(("kind", "changes", "message"), BAD_FIELDS)
def test_each_rule_is_checked_even_with_a_good_signature(kind, changes, message):
    bad = seal(draft(kind, **changes))
    assert signature_is_good(bad)
    with pytest.raises(InvalidTransactionError) as caught:
        bad.check()
    assert message in str(caught.value)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"amount": 1.5}, "amount must be an integer, not float"),
        ({"amount": 10**5_000}, "got a number of more than 20 digits"),
        ({"data": {"memo": 1.5}}, "float values cannot be hashed or stored"),
        ({"data": {5: "x"}}, "object keys must be strings, not int"),
        ({"data": {"memo": b"x"}}, "bytes values cannot be hashed or stored"),
    ],
    ids=["float", "huge", "float-memo", "integer-key", "bytes"],
)
def test_what_cannot_even_be_signed_is_refused_too(changes, message):
    with pytest.raises(InvalidTransactionError) as caught:
        draft(**changes).check()
    assert message in str(caught.value)


@pytest.mark.parametrize(
    ("sender", "signer", "message"),
    [
        (None, ALICE, "sender is not a valid address"),
        ("alice", ALICE, "sender is not a valid address"),
        (CONTRACT, ALICE, "sender is not a valid address"),
        (BOB.address, ALICE, "the public key does not belong to the sender"),
        (ALICE.address, BOB, "the public key does not belong to the sender"),
    ],
)
def test_only_the_owner_of_an_account_can_sign_for_it(sender, signer, message):
    stolen = seal(draft(sender=sender), signer)
    assert signature_is_good(stolen)
    with pytest.raises(InvalidTransactionError) as caught:
        stolen.check()
    assert str(caught.value) == message


@pytest.mark.parametrize(
    "changes",
    [
        {"signature": ""},
        {"public_key": ""},
        {"public_key": "", "signature": ""},
        {"signature": PAYMENT.signature[:-2]},
        {"public_key": PAYMENT.public_key[:-2]},
        {"signature": PAYMENT.signature.upper()},
        {"public_key": PAYMENT.public_key.upper()},
        {"signature": "x" * 128},
        {"public_key": "x" * 66},
    ],
)
def test_the_signature_must_be_there_in_its_only_accepted_form(changes):
    with pytest.raises(InvalidTransactionError, match=r"^the transaction is not signed$"):
        replace(PAYMENT, **changes).check()


# --- The block reward -----------------------------------------------------------------


def test_coinbase():
    coinbase = Transaction.coinbase(
        chain_id="test", recipient=ALICE.address, amount=53, height=7, timestamp=99
    )
    assert coinbase.to_dict() == {
        "type": "coinbase",
        "chain_id": "test",
        "sender": None,
        "recipient": ALICE.address,
        "amount": 53,
        "fee": 0,
        "sequence": 7,
        "timestamp": 99,
        "data": {},
        "public_key": "",
        "signature": "",
    }
    assert coinbase.is_coinbase
    coinbase.check()
    draft("coinbase", amount=0).check()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"sender": ALICE.address}, "a coinbase has no sender, fee or signature"),
        ({"fee": 1}, "a coinbase has no sender, fee or signature"),
        ({"public_key": ALICE.public_key}, "a coinbase has no sender, fee or signature"),
        ({"signature": "00"}, "a coinbase has no sender, fee or signature"),
        ({"recipient": None}, "a coinbase needs a valid recipient address"),
        ({"recipient": "alice"}, "a coinbase needs a valid recipient address"),
        ({"recipient": CONTRACT}, "a coinbase needs a valid recipient address"),
        ({"data": {"memo": "x"}}, "data has unexpected memo"),
        ({"amount": -1}, f"amount must be between 0 and {MAX_INT}, got -1"),
        ({"chain_id": ""}, "chain_id is empty"),
    ],
)
def test_coinbase_rules(changes, message):
    with pytest.raises(InvalidTransactionError) as caught:
        draft("coinbase", **changes).check()
    assert str(caught.value) == message


@pytest.mark.parametrize("kind", SIGNED_TYPES)
def test_nothing_else_is_a_coinbase(kind):
    assert not draft(kind).is_coinbase


# --- Costs ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "cost"), [("transfer", 60), ("deploy", 60), ("call", 60), ("stake", 60)]
)
def test_the_cost_is_amount_plus_fee(kind, cost):
    assert draft(kind).cost == cost


def test_unstaking_only_costs_the_fee():
    assert draft("unstake").cost == 10


@pytest.mark.parametrize(
    ("fee", "gas"), [(0, 0), (1, 100), (999, 99_900), (1_000, MAX_GAS), (1_001, MAX_GAS)]
)
def test_the_fee_of_a_call_buys_gas(fee, gas):
    assert draft("call", fee=fee).gas_limit == gas


@pytest.mark.parametrize("kind", ["transfer", "deploy", "stake", "unstake"])
def test_the_other_types_need_no_gas(kind):
    assert draft(kind, fee=500).gas_limit == 0


@pytest.mark.parametrize(
    ("kind", "fee"), [("transfer", 0), ("call", 1), ("stake", 0), ("unstake", 0)]
)
def test_minimum_fee(kind, fee):
    assert draft(kind).minimum_fee == fee


@pytest.mark.parametrize(("size", "fee"), [(400, 4), (401, 5), (499, 5), (500, 5), (501, 6)])
def test_the_minimum_fee_of_a_deployment_is_its_size_in_hundreds_rounded_up(size, fee):
    padding = size - draft("deploy", data={"name": "", "code": []}).size
    transaction = draft("deploy", data={"name": "n" * padding, "code": []})
    assert (transaction.size, transaction.minimum_fee) == (size, fee)


# --- Frozen content -------------------------------------------------------------------


def test_the_fields_cannot_be_assigned():
    with pytest.raises(dataclasses.FrozenInstanceError):
        PAYMENT.amount = 5_000


def test_the_payload_cannot_be_changed():
    transaction = seal(draft("deploy"))
    with pytest.raises(TypeError):
        transaction.data["name"] = "other"
    with pytest.raises(TypeError):
        del transaction.data["name"]
    with pytest.raises(TypeError):
        transaction.data["code"][0] = ("REVERT", "ha")
    with pytest.raises(TypeError):
        transaction.data["code"][0][0] = "REVERT"
    assert not isinstance(transaction.data, dict)


def test_the_payload_is_a_copy_at_every_level():
    code = [["PUSH", 1], ["RETURN"]]
    data = {"name": "one", "code": code, "extra": {"deep": ["x"]}}
    transaction = draft("deploy", data=data)
    before = transaction.to_dict()
    code[0][1] = 2
    code.append(["STOP"])
    data["name"] = "two"
    data["extra"]["deep"].append("y")
    assert transaction.to_dict() == before
    assert transaction.data["code"] == (("PUSH", 1), ("RETURN",))


def test_the_dict_form_is_a_copy_too():
    transaction = draft("deploy")
    first = transaction.to_dict()
    first["data"]["code"].append(["REVERT", "ha"])
    first["amount"] = 0
    assert transaction.to_dict()["data"] == {"name": "stop", "code": [["STOP"]]}
    assert transaction.to_dict()["amount"] == 50


def test_a_changed_copy_does_not_keep_the_old_hash():
    assert PAYMENT.hash == PAYMENT.hash
    assert PAYMENT.size > 0
    copy = replace(PAYMENT, amount=5_000)
    assert copy.hash == Transaction.from_dict(copy.to_dict()).hash != PAYMENT.hash
    assert copy.size == PAYMENT.size + 2


def nested(levels):
    value = "x"
    for _ in range(levels):
        value = [value]
    return value


def test_the_payload_may_not_be_nested_deeply():
    assert draft(data={"memo": nested(3)}).data["memo"] == ((("x",),),)
    with pytest.raises(SerializationError, match=r"^data is nested too deeply$"):
        draft(data={"memo": nested(4)})
    with pytest.raises(SerializationError, match=r"^data is nested too deeply$"):
        draft(data={"a": {"b": {"c": {"d": {"e": 1}}}}})


# --- JSON -----------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["coinbase", *SIGNED_TYPES])
def test_json_round_trip(kind):
    transaction = draft(kind) if kind == "coinbase" else seal(draft(kind))
    copy = Transaction.from_dict(json.loads(json.dumps(transaction.to_dict())))
    assert copy == transaction
    assert copy.hash == transaction.hash
    assert copy.type is transaction.type
    copy.check()


@pytest.mark.parametrize("field", FIELDS)
def test_every_field_is_required(field):
    raw = PAYMENT.to_dict()
    del raw[field]
    with pytest.raises(SerializationError, match=f"^transaction is missing {field}$"):
        Transaction.from_dict(raw)


def test_other_fields_are_refused():
    # Otherwise the hash would not cover them, and nobody would notice a change.
    with pytest.raises(SerializationError, match=r"^transaction has unexpected hash$"):
        Transaction.from_dict({**PAYMENT.to_dict(), "hash": PAYMENT.hash})


@pytest.mark.parametrize("value", [None, [], "{}", 5, [PAYMENT.to_dict()]])
def test_a_transaction_must_be_an_object(value):
    with pytest.raises(SerializationError, match=r"^transaction must be an object"):
        Transaction.from_dict(value)


OPTIONAL = {"sender", "recipient"}
TEXTS = {"type", "chain_id", "sender", "recipient", "public_key", "signature"}


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize(
    "value",
    [None, True, 1, 1.0, 10**400, -1, "\ud800", "x" * 1_000, [], [[]], {"a": 1}],
    ids=[
        "null",
        "bool",
        "one",
        "float",
        "huge",
        "negative",
        "surrogate",
        "long",
        "list",
        "lists",
        "object",
    ],
)
def test_mistyped_fields_are_refused(field, value):
    raw = {**PAYMENT.to_dict(), field: value}
    acceptable = (
        (value is None and field in OPTIONAL)
        or (type(value) is int and value == 1 and field not in TEXTS | {"data"})
        or (value == {"a": 1} and field == "data")  # check() refuses this one
    )
    if acceptable:
        assert Transaction.from_dict(raw).to_dict() == raw
    else:
        with pytest.raises(SerializationError, match=f"^(unknown transaction )?{field} "):
            Transaction.from_dict(raw)


@pytest.mark.parametrize("kind", ["Transfer", "TRANSFER", "mint", "", "transfer "])
def test_unknown_types(kind):
    with pytest.raises(SerializationError) as caught:
        Transaction.from_dict({**PAYMENT.to_dict(), "type": kind})
    assert str(caught.value) == f"unknown transaction type {kind!r}"


@pytest.mark.parametrize("value", [1.5, [0.1], {"x": [1.0]}])
def test_floats_are_refused_inside_the_payload(value):
    with pytest.raises(SerializationError, match=r"^float values cannot be hashed or stored$"):
        Transaction.from_dict({**PAYMENT.to_dict(), "data": {"memo": value}})


def test_deep_nesting_is_refused_before_it_can_hurt():
    value = []
    for _ in range(100_000):
        value = [value]
    with pytest.raises(SerializationError, match=r"^data is nested too deeply$"):
        Transaction.from_dict({**PAYMENT.to_dict(), "data": {"memo": value}})


def test_the_size_limit_is_exact():
    raw = PAYMENT.to_dict()
    raw["data"] = {"memo": ""}
    room = 16_384 - len(canonical_json(raw))
    raw["data"] = {"memo": "x" * room}
    assert Transaction.from_dict(raw).size == 16_384
    raw["data"] = {"memo": "x" * (room + 1)}
    with pytest.raises(SerializationError) as caught:
        Transaction.from_dict(raw)
    assert str(caught.value) == "transaction takes 16385 bytes, the limit is 16384"


def test_a_transaction_that_is_too_large_is_refused_however_it_was_built():
    big = seal(draft("deploy", data={"name": "x", "code": [["PUSH", "x" * 256]] * 64}))
    assert signature_is_good(big)
    with pytest.raises(InvalidTransactionError, match=r"bytes, the limit is 16384$"):
        big.check()


# --- Payload helpers ------------------------------------------------------------------


def test_code_is_available_in_the_form_of_the_machine():
    transaction = Transaction.from_dict(
        draft("deploy", data={"name": "x", "code": [["PUSH", 1], ["RETURN"]]}).to_dict()
    )
    assert transaction.code == (("PUSH", 1), ("RETURN",))


def test_there_is_no_code_in_a_payment():
    with pytest.raises(ContractError):
        _ = PAYMENT.code


def test_args_are_those_of_a_call():
    assert draft("call").args == ("add", 5)
    assert PAYMENT.args == ()


def test_check_call_args_returns_a_tuple():
    assert check_call_args(["a", 1]) == ("a", 1)
    assert check_call_args(()) == ()
    for value in (None, "ab", 5, {"a": 1}):
        with pytest.raises(SerializationError, match=r"^args must be a list$"):
            check_call_args(value)


def test_payloads_that_pretend_to_be_mappings_are_copied():
    class Shifty(Mapping):
        """Gives another answer each time it is asked."""

        def __init__(self):
            self.count = 0

        def __getitem__(self, key):
            self.count += 1
            return f"memo {self.count}"

        def __iter__(self):
            return iter(["memo"])

        def __len__(self):
            return 1

    transaction = seal(draft(data=Shifty()))
    transaction.check()
    assert transaction.data["memo"] == transaction.data["memo"]
