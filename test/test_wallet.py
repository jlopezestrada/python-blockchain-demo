import json
import os
import stat
import sys

import pytest

from blockchain_demo import crypto
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.contracts.library import EXAMPLES
from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import InvalidTransactionError, WalletError
from blockchain_demo.transaction import Transaction, TransactionType
from blockchain_demo.utils import sha256
from blockchain_demo.wallet import Keystore, StoredWallet, Wallet

CURVE_ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
CONTRACT = contract_address("a" * 64)


class FakeLedger:
    """The little that a wallet asks a node."""

    chain_id = "ledger-1"

    def __init__(self):
        self.asked = []

    def next_sequence(self, address):
        self.asked.append(address)
        return 7


@pytest.fixture
def ledger():
    return FakeLedger()


# --- Keys -----------------------------------------------------------------------------


def test_key_public_key_and_address_belong_together():
    # The private key 1 has the generator of the curve as its public key.
    wallet = Wallet((1).to_bytes(32, "big"))
    assert wallet.public_key == "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
    assert wallet.address == crypto.address_from_public_key(bytes.fromhex(wallet.public_key))
    assert crypto.is_valid_address(wallet.address)


def test_new_wallets_are_all_different():
    wallets = [Wallet.create() for _ in range(5)]
    assert len({wallet.address for wallet in wallets}) == 5
    assert len({wallet.private_key for wallet in wallets}) == 5


@pytest.mark.parametrize(
    "key",
    [
        b"",
        bytes(32),
        b"\x01" * 31,
        b"\x01" * 33,
        CURVE_ORDER.to_bytes(32, "big"),
        b"\xff" * 32,
        bytearray(b"\x01" * 32),
        "01" * 32,
        None,
    ],
    ids=["empty", "zero", "short", "long", "order", "max", "bytearray", "text", "none"],
)
def test_invalid_keys_are_refused(key):
    with pytest.raises(WalletError, match=r"^that is not a valid private key$"):
        Wallet(key)


def test_from_hex_forgives_case_and_spaces(alice):
    text = alice.private_key.hex()
    assert Wallet.from_hex(text) == Wallet.from_hex(f"  {text.upper()}\n") == alice


@pytest.mark.parametrize("text", ["", "ab" * 31, "ab" * 33, "zz" * 32, "0x" + "ab" * 32])
def test_from_hex_refuses_the_rest(text):
    with pytest.raises(WalletError, match=r"^a private key has 64 hex characters$"):
        Wallet.from_hex(text)


def test_from_hex_checks_the_number():
    with pytest.raises(WalletError, match=r"^that is not a valid private key$"):
        Wallet.from_hex("00" * 32)


def test_demo_wallets_are_always_the_same(alice, bob, charlie):
    assert alice.address == "BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD"
    assert alice.private_key == sha256(b"blockchain-demo/wallet/alice")
    assert Wallet.from_demo_name("ALICE") == alice
    assert len({alice.address, bob.address, charlie.address}) == 3


def test_the_private_key_is_not_shown_by_accident(alice):
    for text in (repr(alice), str(alice), f"{[alice]}"):
        assert alice.private_key.hex() not in text
        assert repr(alice.private_key) not in text
    bad_key = "f" * 64
    with pytest.raises(WalletError) as caught:
        Wallet.from_hex(bad_key)
    assert bad_key not in str(caught.value)


# --- Signing --------------------------------------------------------------------------


def test_sign_replaces_any_earlier_signature(alice, bob, ledger):
    good = alice.transfer(ledger, bob.address, 5, timestamp=0)
    spoiled = Transaction.from_dict(
        {**good.to_dict(), "public_key": bob.public_key, "signature": "00" * 64}
    )
    assert alice.sign(spoiled) == good
    assert good.public_key == alice.public_key
    good.check()


def test_a_wallet_only_signs_for_itself(alice, bob, ledger):
    payment = alice.transfer(ledger, bob.address, 5)
    with pytest.raises(WalletError, match=r"^a wallet can only sign for its own address$"):
        bob.sign(payment)
    reward = Transaction.coinbase(
        chain_id="x", recipient=alice.address, amount=50, height=1, timestamp=0
    )
    with pytest.raises(WalletError, match=r"^a wallet can only sign for its own address$"):
        alice.sign(reward)


# --- Building transactions ------------------------------------------------------------


def content(transaction):
    raw = transaction.to_dict()
    del raw["public_key"], raw["signature"]
    return raw


def test_transfer(alice, bob, ledger):
    payment = alice.transfer(ledger, bob.address, 50, fee=2, memo="lunch", sequence=4, timestamp=99)
    payment.check()
    assert content(payment) == {
        "type": "transfer",
        "chain_id": "ledger-1",
        "sender": alice.address,
        "recipient": bob.address,
        "amount": 50,
        "fee": 2,
        "sequence": 4,
        "timestamp": 99,
        "data": {"memo": "lunch"},
    }
    assert ledger.asked == []


def test_the_ledger_and_the_clock_fill_the_gaps(alice, bob, ledger, monkeypatch):
    monkeypatch.setattr("blockchain_demo.wallet.now_ms", lambda: 123_456)
    payment = alice.transfer(ledger, bob.address, 50)
    payment.check()
    assert (payment.sequence, payment.timestamp, payment.fee) == (7, 123_456, 0)
    assert dict(payment.data) == {}
    assert ledger.asked == [alice.address]


def test_zero_is_a_sequence_and_a_time_like_any_other(alice, bob, ledger):
    payment = alice.transfer(ledger, bob.address, 50, sequence=0, timestamp=0)
    assert (payment.sequence, payment.timestamp) == (0, 0)
    assert ledger.asked == []


def test_call(alice, ledger):
    call = alice.call(ledger, CONTRACT, "add", 5, amount=3, sequence=1, timestamp=99)
    call.check()
    assert content(call) == {
        "type": "call",
        "chain_id": "ledger-1",
        "sender": alice.address,
        "recipient": CONTRACT,
        "amount": 3,
        "fee": 10,
        "sequence": 1,
        "timestamp": 99,
        "data": {"args": ["add", 5]},
    }
    assert alice.call(ledger, CONTRACT, fee=4).fee == 4


@pytest.mark.parametrize("kind", ["stake", "unstake"])
def test_stake_and_unstake(kind, alice, ledger):
    transaction = getattr(alice, kind)(ledger, 30, fee=1, sequence=2, timestamp=99)
    transaction.check()
    assert content(transaction) == {
        "type": kind,
        "chain_id": "ledger-1",
        "sender": alice.address,
        "recipient": None,
        "amount": 30,
        "fee": 1,
        "sequence": 2,
        "timestamp": 99,
        "data": {},
    }


def test_deploy(alice, ledger):
    code = (("PUSH", 1), ("RETURN",))
    deployment = alice.deploy(ledger, "one", code, fee=20, amount=5, sequence=0, timestamp=99)
    deployment.check()
    assert content(deployment) == {
        "type": "deploy",
        "chain_id": "ledger-1",
        "sender": alice.address,
        "recipient": None,
        "amount": 5,
        "fee": 20,
        "sequence": 0,
        "timestamp": 99,
        "data": {"name": "one", "code": [["PUSH", 1], ["RETURN"]]},
    }
    assert deployment.code == code


def test_a_deployment_pays_exactly_the_minimum_by_default(alice, ledger):
    # Around 1,000 bytes the fee itself, "0", "10" or "11", decides what the fee must be.
    fees = {}
    for length in range(1, 41):
        code = (("PUSH", "x" * 256), ("PUSH", "x" * 256), ("PUSH", "x" * 30))
        deployment = alice.deploy(ledger, "n" * length, code, timestamp=0)
        assert deployment.fee == deployment.minimum_fee
        fees[deployment.size] = deployment.fee
        if length in (1, 40):
            deployment.check()
    assert (fees[1_000], fees[1_001], fees[1_002]) == (10, 11, 11)


def test_an_explicit_fee_is_kept_even_if_it_is_too_low(alice, ledger):
    for fee in (0, 1):
        assert alice.deploy(ledger, "x", (("STOP",),), fee=fee).fee == fee


def test_a_real_chain_is_a_ledger(alice, bob, chain):
    assert chain.add_transaction(alice.transfer(chain, bob.address, 5))
    second = alice.transfer(chain, bob.address, 5)
    assert second.sequence == 1
    assert chain.add_transaction(second)
    assert chain.add_transaction(alice.deploy(chain, "counter", EXAMPLES["counter"].code))
    chain.mine_block(bob.address)
    assert [item.type for item in chain.tip.transactions[1:]] == [
        TransactionType.TRANSFER,
        TransactionType.TRANSFER,
        TransactionType.DEPLOY,
    ]


def test_a_payment_for_another_network_is_refused(alice, bob, chain, pos_config):
    payment = alice.transfer(Blockchain(pos_config), bob.address, 5)
    payment.check()
    with pytest.raises(InvalidTransactionError, match=r"^the transaction is for chain 'test-pos-"):
        chain.add_transaction(payment)


# --- Keystore -------------------------------------------------------------------------

SECRET = "correct horse ✓"
NAME_RULE = "a wallet name has up to 32 lowercase letters, digits, hyphens or underscores"


@pytest.fixture(scope="module")
def saved_text(alice, tmp_path_factory):
    """Return the file of Alice's wallet, made once because scrypt is slow on purpose."""
    directory = tmp_path_factory.mktemp("keys")
    Keystore(directory).save("alice", alice, SECRET)
    return (directory / "alice.json").read_text("ascii")


@pytest.fixture
def keystore(tmp_path, saved_text):
    (tmp_path / "alice.json").write_text(saved_text, "ascii")
    return Keystore(tmp_path)


def test_save_and_load(tmp_path, alice, bob):
    keystore = Keystore(tmp_path / "not" / "yet")
    assert keystore.list() == []
    assert keystore.save("bob", bob, SECRET) == StoredWallet("bob", bob.address)
    keystore.save("alice-2_x", alice, "")
    assert keystore.list() == [
        StoredWallet("alice-2_x", alice.address),
        StoredWallet("bob", bob.address),
    ]
    assert keystore.address_of("bob") == bob.address
    assert keystore.load("bob", SECRET) == bob
    assert keystore.load("alice-2_x", "") == alice


def test_the_file_does_not_contain_the_key(saved_text, alice):
    raw = json.loads(saved_text)
    assert raw.keys() == {"format", "name", "address", "salt", "ciphertext", "mac"}
    assert (raw["format"], raw["name"], raw["address"]) == (1, "alice", alice.address)
    assert alice.private_key.hex() not in saved_text


def test_the_same_wallet_never_gives_the_same_file(tmp_path, saved_text, alice):
    # Equal salts would give equal pads, and XOR of two files would then reveal both keys.
    Keystore(tmp_path).save("alice", alice, SECRET)
    one, two = json.loads(saved_text), json.loads((tmp_path / "alice.json").read_text())
    for field in ("salt", "ciphertext", "mac"):
        assert one[field] != two[field]


@pytest.mark.parametrize("passphrase", ["", "correct horse", SECRET.upper(), SECRET + " "])
def test_a_wrong_passphrase(keystore, passphrase):
    with pytest.raises(WalletError) as caught:
        keystore.load("alice", passphrase)
    assert str(caught.value) == "wrong passphrase, or the wallet file was altered"


def test_a_passphrase_from_a_strange_terminal(tmp_path, alice):
    # Python hands over undecodable bytes of the environment as surrogates.
    passphrase = b"caf\xe9".decode("utf-8", "surrogateescape")
    Keystore(tmp_path).save("alice", alice, passphrase)
    assert Keystore(tmp_path).load("alice", passphrase) == alice
    with pytest.raises(WalletError, match=r"^wrong passphrase"):
        Keystore(tmp_path).load("alice", "café")


def flip(text):
    return ("1" if text[0] != "1" else "2") + text[1:]


@pytest.mark.parametrize("field", ["name", "address", "salt", "ciphertext", "mac"])
def test_every_field_of_the_file_is_protected(field, keystore, saved_text):
    raw = json.loads(saved_text)
    raw[field] = flip(raw[field])
    (keystore.directory / "alice.json").write_text(json.dumps(raw))
    with pytest.raises(WalletError, match=r"^wrong passphrase, or the wallet file was altered$"):
        keystore.load("alice", SECRET)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"format": 2}, "is not a wallet of this version"),
        ({"format": 1.0}, "is not a wallet of this version"),
        ({"format": True}, "is not a wallet of this version"),
        ({"name": None}, "is not a wallet of this version"),
        ({"address": 5}, "is not a wallet of this version"),
        ({"salt": "0" * 31}, "is not a wallet of this version"),
        ({"salt": 5}, "is not a wallet of this version"),
        ({"ciphertext": "0" * 66}, "is not a wallet of this version"),
        ({"ciphertext": "G" * 64}, "is not a wallet of this version"),
        ({"mac": ""}, "is not a wallet of this version"),
        ({"mac": "é" * 64}, "is not a wallet of this version"),
        ({"note": "x"}, "cannot be read: wallet has unexpected note"),
    ],
)
def test_malformed_fields(changes, message, keystore, saved_text):
    path = keystore.directory / "alice.json"
    path.write_text(json.dumps({**json.loads(saved_text), **changes}))
    for read in (lambda: keystore.load("alice", SECRET), lambda: keystore.address_of("alice")):
        with pytest.raises(WalletError) as caught:
            read()
        assert str(caught.value) == f"{path} {message}"


def test_the_list_skips_what_is_not_a_wallet(keystore, alice, caplog):
    (keystore.directory / "alice2.json").write_text("{}")
    (keystore.directory / "My notes.json").write_text("{}")
    assert keystore.list() == [StoredWallet("alice", alice.address)]
    assert [record.levelname for record in caplog.records] == ["WARNING"] * 2
    assert "My notes.json: a wallet name has up to 32" in caplog.text
    assert "alice2.json cannot be read" in caplog.text


def test_a_full_disk_leaves_nothing_behind(keystore, bob, monkeypatch):
    def fail(descriptor):
        raise OSError("No space left on device")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="No space left"):
        keystore.save("bob", bob, SECRET)
    monkeypatch.undo()
    assert [path.name for path in keystore.directory.iterdir()] == ["alice.json"]
    keystore.save("bob", bob, SECRET)
    assert keystore.load("bob", SECRET) == bob


@pytest.mark.parametrize(
    "damage",
    [
        lambda text: "",
        lambda text: text[: len(text) // 2],
        lambda text: text.replace('"mac"', '"mic"'),
        lambda text: text.replace("{", "é", 1),
        lambda text: "[]",
        lambda text: "[" * 200_000,
    ],
    ids=["empty", "half", "renamed-field", "not-ascii", "list", "deep"],
)
def test_damaged_files(damage, keystore, saved_text):
    path = keystore.directory / "alice.json"
    path.write_text(damage(saved_text), "utf-8")
    with pytest.raises(WalletError) as caught:
        keystore.load("alice", SECRET)
    assert str(caught.value).startswith(f"{path} cannot be read: ")


def test_a_directory_in_the_place_of_the_file(tmp_path):
    (tmp_path / "alice.json").mkdir()
    with pytest.raises(WalletError, match=r"alice\.json cannot be read: "):
        Keystore(tmp_path).load("alice", SECRET)


def test_a_key_is_never_overwritten(keystore, saved_text, bob):
    with pytest.raises(WalletError, match=r"^there is already a wallet called 'alice'$"):
        keystore.save("alice", bob, "other")
    assert (keystore.directory / "alice.json").read_text() == saved_text


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no permission bits")
def test_only_the_owner_can_read_the_files(tmp_path, alice):
    previous = os.umask(0)  # the most careless environment
    try:
        Keystore(tmp_path / "keys").save("alice", alice, SECRET)
    finally:
        os.umask(previous)
    assert stat.S_IMODE((tmp_path / "keys").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "keys" / "alice.json").stat().st_mode) == 0o600


def test_unknown_wallets(keystore):
    for read in (lambda: keystore.load("bob", SECRET), lambda: keystore.address_of("bob")):
        with pytest.raises(WalletError, match=r"^there is no wallet called 'bob'$"):
            read()


@pytest.mark.parametrize(
    "name",
    ["", "Alice", "../alice", "a/b", "a.b", ".hidden", "-x", "_x", "a b", "a\n", "é", "a" * 33],
)
def test_names_cannot_leave_the_directory(name, keystore, alice):
    for use in (
        lambda: keystore.save(name, alice, SECRET),
        lambda: keystore.load(name, SECRET),
        lambda: keystore.address_of(name),
    ):
        with pytest.raises(WalletError) as caught:
            use()
        assert str(caught.value) == NAME_RULE
    assert [path.name for path in keystore.directory.iterdir()] == ["alice.json"]


def test_the_longest_name(tmp_path, alice):
    Keystore(tmp_path).save("0" * 32, alice, SECRET)
    assert Keystore(tmp_path).list() == [StoredWallet("0" * 32, alice.address)]


def test_a_renamed_file_is_listed_with_the_name_that_opens_it(keystore, alice):
    (keystore.directory / "alice.json").rename(keystore.directory / "old-alice.json")
    assert keystore.list() == [StoredWallet("old-alice", alice.address)]
    assert keystore.load("old-alice", SECRET) == alice
