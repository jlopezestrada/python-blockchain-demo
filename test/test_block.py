import dataclasses
import hashlib
import json
from dataclasses import replace

import pytest

from blockchain_demo.block import Block, BlockHeader, transactions_root
from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.errors import InvalidBlockError, SerializationError
from blockchain_demo.merkle import merkle_root
from blockchain_demo.transaction import Transaction
from blockchain_demo.utils import MAX_INT, ZERO_HASH
from blockchain_demo.wallet import Wallet

MINER = Wallet.from_demo_name("charlie").address

HEADER = BlockHeader(
    height=3,
    previous_hash="a" * 64,
    timestamp=1_735_689_601_000,
    merkle_root="b" * 64,
    state_root="c" * 64,
    difficulty=65_536,
    proposer=MINER,
    message="héllo",
    nonce=258,
    public_key="02" * 33,
    signature="0f" * 64,
)
CHANGES = {
    "height": 4,
    "previous_hash": "a" * 63 + "b",
    "timestamp": 1_735_689_601_001,
    "merkle_root": "b" * 63 + "c",
    "state_root": "c" * 63 + "d",
    "difficulty": 65_537,
    "proposer": Wallet.from_demo_name("alice").address,
    "message": "hello",
    "nonce": 259,
    "public_key": "03" * 33,
    "signature": "0e" + "0f" * 63,
}
FIELDS = [field.name for field in dataclasses.fields(BlockHeader)]


def coinbase(amount=50):
    return Transaction.coinbase(
        chain_id="test", recipient=MINER, amount=amount, height=3, timestamp=0
    )


# --- The hash -------------------------------------------------------------------------


def test_the_hash_is_made_of_the_seal_hash_the_nonce_and_the_signature():
    text = (
        '{"difficulty":65536,"height":3,"merkle_root":"' + "b" * 64 + '","message":"h\\u00e9llo",'
        '"previous_hash":"' + "a" * 64 + '","proposer":"' + MINER + '","public_key":"' + "02" * 33
        + '","state_root":"' + "c" * 64 + '","timestamp":1735689601000}'
    )  # fmt: skip
    seal_hash = hashlib.sha256(text.encode()).digest()
    assert HEADER.seal_hash == seal_hash
    nonce = b"\x00\x00\x00\x00\x00\x00\x01\x02"
    assert HEADER.hash == hashlib.sha256(seal_hash + nonce + b"0f" * 64).hexdigest()


@pytest.mark.parametrize("field", FIELDS)
def test_changing_any_field_changes_the_hash(field):
    changed = replace(HEADER, **{field: CHANGES[field]})
    assert changed.hash != HEADER.hash
    # The miner tries nonces and the validator signs, so neither can be under the seal.
    assert (changed.seal_hash == HEADER.seal_hash) is (field in {"nonce", "signature"})


def test_the_next_block_notices_any_change():
    following = replace(HEADER, height=4, previous_hash=HEADER.hash)
    changed = replace(HEADER, message="héllo!")
    assert following.previous_hash != changed.hash
    assert replace(following, previous_hash=changed.hash).hash != following.hash


@pytest.mark.parametrize("nonce", [0, 1, 255, 256, MAX_INT])
def test_every_nonce_gives_another_hash(nonce):
    expected = hashlib.sha256(HEADER.seal_hash + nonce.to_bytes(8, "big") + b"0f" * 64)
    assert replace(HEADER, nonce=nonce).hash == expected.hexdigest()


# --- A chain refuses altered blocks ---------------------------------------------------


@pytest.fixture(scope="module")
def mined(alice, bob):
    """Return the rules and the first block of a chain whose blocks take 4,096 hashes.

    That is quick enough for a test, and it makes sure that the altered header does
    not happen to have a valid proof of work by chance.
    """
    config = ChainConfig(leading_zeros=3, allocations={alice.address: 1_000})
    now = config.genesis_timestamp + 1_000
    chain = Blockchain(config, clock=lambda: now)
    chain.add_transaction(alice.transfer(chain, bob.address, 50, fee=1, timestamp=now))
    return config, now, chain.mine_block(MINER)


def rejection(config, now, block):
    chain = Blockchain(config, clock=lambda: now)
    with pytest.raises(InvalidBlockError) as caught:
        chain.add_block(block)
    assert chain.height == 0
    return caught.value.code


def test_the_mined_block_is_fine(mined):
    config, now, block = mined
    assert Blockchain(config, clock=lambda: now).add_block(block) is AddBlockResult.EXTENDED


@pytest.mark.parametrize("field", FIELDS)
def test_an_altered_header_is_refused_with_proof_of_work(field, mined):
    config, now, block = mined
    value = CHANGES[field]
    if field == "difficulty":
        value = 1  # so that any hash would be good enough
    elif field == "nonce":
        value = block.nonce + 1
    code = rejection(config, now, replace(block, header=replace(block.header, **{field: value})))
    expected = {
        "height": "bad_height",
        "previous_hash": "unknown_parent",
        "difficulty": "bad_difficulty",
        "public_key": "bad_seal",
        "signature": "bad_seal",
    }
    assert code == expected.get(field, "bad_proof")


@pytest.mark.parametrize("field", FIELDS)
def test_an_altered_header_is_refused_with_proof_of_stake(field, pos_config, alice, bob, charlie):
    now = pos_config.genesis_timestamp + pos_config.target_block_time
    chain = Blockchain(pos_config, clock=lambda: now)
    block = chain.forge_block([alice, bob, charlie])
    assert Blockchain(pos_config, clock=lambda: now).add_block(block) is AddBlockResult.EXTENDED
    value = CHANGES[field]
    if field == "timestamp":
        value = block.timestamp + 1  # still the same slot, so the same proposer
    elif field == "proposer":
        value = next(w.address for w in (alice, bob) if w.address != block.proposer)
    code = rejection(
        pos_config, now, replace(block, header=replace(block.header, **{field: value}))
    )
    expected = {
        "height": "bad_height",
        "previous_hash": "unknown_parent",
        "difficulty": "bad_difficulty",
        "proposer": "bad_proposer",
    }
    assert code == expected.get(field, "bad_seal")


def test_altered_transactions_are_refused(mined):
    config, now, block = mined
    reward, payment = block.transactions
    for transactions in (
        (reward, replace(payment, amount=5)),
        (reward, replace(payment, signature="0" * 128)),
        (replace(reward, amount=1_000), payment),
        (payment, reward),
        (reward, payment, payment),
        (reward,),
        (),
    ):
        altered = replace(block, transactions=transactions)
        assert altered.hash == block.hash  # the header still commits to the original list
        assert altered.compute_merkle_root() != block.header.merkle_root
        assert rejection(config, now, altered) == "bad_merkle_root"


# --- Blocks ---------------------------------------------------------------------------


def test_shortcuts_to_the_header():
    block = Block(HEADER, ())
    assert (block.height, block.previous_hash, block.timestamp) == (3, "a" * 64, 1_735_689_601_000)
    assert (block.difficulty, block.nonce, block.proposer) == (65_536, 258, MINER)
    assert block.hash == HEADER.hash


def test_the_size_and_the_merkle_root_come_from_the_transactions():
    first, second = coinbase(50), coinbase(49)
    block = Block(HEADER, (first, second))
    assert block.size == first.size + second.size > 0
    assert block.compute_merkle_root() == merkle_root([first.hash, second.hash])
    assert transactions_root([second, first]) != transactions_root([first, second])
    empty = Block(HEADER, ())
    assert (empty.size, empty.compute_merkle_root()) == (0, merkle_root([]))


def test_sealing_returns_a_new_block():
    block = Block(HEADER, (coinbase(),))
    mined = block.with_seal(nonce=5)
    assert mined.header == replace(HEADER, nonce=5, signature="")
    signed = block.with_seal(signature="ab" * 64)
    assert signed.header == replace(HEADER, nonce=0, signature="ab" * 64)
    assert mined.transactions == signed.transactions == block.transactions
    assert block.header is HEADER
    assert len({block.hash, mined.hash, signed.hash}) == 3


def test_blocks_are_frozen():
    block = Block(HEADER, (coinbase(),))
    with pytest.raises(dataclasses.FrozenInstanceError):
        block.transactions = ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        block.header.nonce = 5


# --- JSON -----------------------------------------------------------------------------


def test_header_defaults():
    header = BlockHeader(
        height=0,
        previous_hash=ZERO_HASH,
        timestamp=0,
        merkle_root=ZERO_HASH,
        state_root=ZERO_HASH,
        difficulty=1,
        proposer="",
    )
    raw = header.to_dict()
    assert (raw["message"], raw["nonce"], raw["public_key"], raw["signature"]) == ("", 0, "", "")
    assert BlockHeader.from_dict(raw) == header


def test_json_round_trip(mined, config):
    for block in (mined[2], Blockchain(config).genesis, Block(HEADER, ())):
        copy = Block.from_dict(json.loads(json.dumps(block.to_dict())))
        assert copy == block
        assert copy.hash == block.hash
        assert [item.hash for item in copy.transactions] == [
            item.hash for item in block.transactions
        ]


def test_the_json_form_does_not_contain_the_hash(mined):
    # It would invite people to believe it instead of computing it.
    raw = mined[2].to_dict()
    assert raw.keys() == {"header", "transactions"}
    assert raw["header"].keys() == set(FIELDS)
    with pytest.raises(SerializationError, match=r"^block has unexpected hash$"):
        Block.from_dict({**raw, "hash": mined[2].hash})


@pytest.mark.parametrize("field", ["header", "transactions"])
def test_both_parts_of_a_block_are_required(field):
    raw = Block(HEADER, ()).to_dict()
    del raw[field]
    with pytest.raises(SerializationError, match=f"^block is missing {field}$"):
        Block.from_dict(raw)


@pytest.mark.parametrize("field", FIELDS)
def test_every_header_field_is_required(field):
    raw = HEADER.to_dict()
    del raw[field]
    with pytest.raises(SerializationError, match=f"^block header is missing {field}$"):
        BlockHeader.from_dict(raw)


def test_other_header_fields_are_refused():
    with pytest.raises(SerializationError, match=r"^block header has unexpected version$"):
        BlockHeader.from_dict({**HEADER.to_dict(), "version": 1})


@pytest.mark.parametrize("value", [None, {}, "[]", 5, "x"])
def test_transactions_must_be_a_list(value):
    with pytest.raises(SerializationError, match=r"^transactions must be a list$"):
        Block.from_dict({"header": HEADER.to_dict(), "transactions": value})


@pytest.mark.parametrize("item", [None, [], {}, 5])
def test_every_transaction_must_be_one(item):
    good = coinbase().to_dict()
    with pytest.raises(SerializationError, match=r"^transaction "):
        Block.from_dict({"header": HEADER.to_dict(), "transactions": [good, item]})


@pytest.mark.parametrize("value", [None, [], "x", 5])
def test_blocks_and_headers_must_be_objects(value):
    with pytest.raises(SerializationError, match=r"^block must be an object"):
        Block.from_dict(value)
    with pytest.raises(SerializationError, match=r"^block header must be an object"):
        Block.from_dict({"header": value, "transactions": []})


NUMBERS = {"height": 0, "timestamp": 0, "difficulty": 1, "nonce": 0}


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize(
    "value",
    [None, True, 7, 7.0, 10**400, -1, "\ud800", "x" * 1_000, [], {}],
    ids=[
        "null",
        "bool",
        "seven",
        "float",
        "huge",
        "negative",
        "surrogate",
        "long",
        "list",
        "object",
    ],
)
def test_mistyped_header_fields_are_refused(field, value):
    raw = {**HEADER.to_dict(), field: value}
    if type(value) is int and value == 7 and field in NUMBERS:
        assert BlockHeader.from_dict(raw).to_dict() == raw
        return
    with pytest.raises(SerializationError, match=f"^{field} "):
        BlockHeader.from_dict(raw)


@pytest.mark.parametrize(("field", "lowest"), NUMBERS.items())
def test_header_numbers_have_limits(field, lowest):
    for value in (lowest, MAX_INT):
        header = BlockHeader.from_dict({**HEADER.to_dict(), field: value})
        assert getattr(header, field) == value
        assert len(header.hash) == 64
    for value in (lowest - 1, MAX_INT + 1):
        with pytest.raises(SerializationError) as caught:
            BlockHeader.from_dict({**HEADER.to_dict(), field: value})
        assert str(caught.value) == f"{field} must be between {lowest} and {MAX_INT}, got {value}"


@pytest.mark.parametrize("field", ["previous_hash", "merkle_root", "state_root"])
@pytest.mark.parametrize("value", ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64, b"a" * 64])
def test_hashes_have_one_form(field, value):
    with pytest.raises(SerializationError) as caught:
        BlockHeader.from_dict({**HEADER.to_dict(), field: value})
    assert str(caught.value) == f"{field} must be 64 lowercase hex characters"


@pytest.mark.parametrize(("field", "length"), [("public_key", 66), ("signature", 128)])
def test_the_seal_fields_are_hex_or_empty(field, length):
    for value in ("", "0" * length):
        assert getattr(BlockHeader.from_dict({**HEADER.to_dict(), field: value}), field) == value
    for value in ("0" * (length - 1), "0" * (length + 1), "A" * length, "0", 0, False, None):
        with pytest.raises(SerializationError) as caught:
            BlockHeader.from_dict({**HEADER.to_dict(), field: value})
        assert str(caught.value) == f"{field} must be {length} lowercase hex characters or empty"


@pytest.mark.parametrize(("field", "limit"), [("message", 100), ("proposer", 64)])
def test_texts_have_a_limit(field, limit):
    assert BlockHeader.from_dict({**HEADER.to_dict(), field: "é" * limit})
    with pytest.raises(SerializationError) as caught:
        BlockHeader.from_dict({**HEADER.to_dict(), field: "é" * (limit + 1)})
    assert str(caught.value) == f"{field} must have at most {limit} characters"
