"""Wallets: the keys that control accounts.

A wallet does not contain coins. The coins are entries in the ledger; the wallet
holds the private key that can sign for them. Whoever has the key has the coins,
and if the key is lost nobody can recover them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol

from blockchain_demo.contracts.vm import Code, Value, code_to_json
from blockchain_demo.crypto import (
    address_from_public_key,
    generate_private_key,
    is_valid_private_key,
    public_key_from_private,
    sign,
)
from blockchain_demo.errors import SerializationError, WalletError
from blockchain_demo.transaction import Transaction, TransactionType
from blockchain_demo.utils import (
    canonical_json,
    is_hex,
    now_ms,
    parse_json,
    require_keys,
    sha256,
)

logger = logging.getLogger(__name__)

DEFAULT_CALL_FEE = 10
"""Pays for 1,000 gas, enough for one call of any of the example contracts."""


class Ledger(Protocol):
    """What a wallet needs to know to prepare a transaction.

    Both a local :class:`~blockchain_demo.blockchain.Blockchain` and a client of a
    remote node offer it. Neither ever sees the private key.
    """

    @property
    def chain_id(self) -> str:
        """Identifier of the network."""

    def next_sequence(self, address: str) -> int:
        """Return the next free sequence number of an account."""


@dataclass(frozen=True)
class Wallet:
    """A private key and what derives from it.

    The derivation only goes one way: private key, public key, address. That is
    why an address can be published.
    """

    private_key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if not is_valid_private_key(self.private_key):
            raise WalletError("that is not a valid private key")

    @classmethod
    def create(cls) -> Wallet:
        """Create a wallet with a new random key."""
        return cls(generate_private_key())

    @classmethod
    def from_hex(cls, private_key: str) -> Wallet:
        """Open a wallet from its private key written as 64 hex characters."""
        text = private_key.strip().lower()
        if not is_hex(text, 64):
            raise WalletError("a private key has 64 hex characters")
        return cls(bytes.fromhex(text))

    @classmethod
    def from_demo_name(cls, name: str) -> Wallet:
        """Create the same wallet every time from a name such as ``"alice"``.

        Only for demonstrations and tests: anybody can guess the key.
        """
        return cls(sha256(b"blockchain-demo/wallet/" + name.lower().encode()))

    @cached_property
    def public_key(self) -> str:
        """Compressed public key, in hex. Others use it to check signatures."""
        return public_key_from_private(self.private_key).hex()

    @cached_property
    def address(self) -> str:
        """Address of the account that this wallet controls."""
        return address_from_public_key(bytes.fromhex(self.public_key))

    def sign(self, transaction: Transaction) -> Transaction:
        """Return the transaction with the sender's public key and signature."""
        if transaction.sender != self.address:
            raise WalletError("a wallet can only sign for its own address")
        unsigned = replace(transaction, public_key=self.public_key, signature="")
        signature = sign(self.private_key, unsigned.signing_bytes())
        return replace(unsigned, signature=signature.hex())

    def transfer(
        self,
        ledger: Ledger,
        recipient: str,
        amount: int,
        *,
        fee: int = 0,
        memo: str = "",
        sequence: int | None = None,
        timestamp: int | None = None,
    ) -> Transaction:
        """Build and sign a payment.

        Like the other methods, it only returns the transaction. Nothing happens
        until it is sent to a node, for instance with ``chain.add_transaction``.

        Args:
            ledger: The chain, or a client of a remote node.
            recipient: Address that receives the coins.
            amount: Coins to send.
            fee: Coins for whoever puts the payment in a block.
            memo: Short public note.
            sequence: Position among the transactions of this wallet. By default,
                the next free one according to the ledger.
            timestamp: Creation time in milliseconds. By default, now.
        """
        data = {"memo": memo} if memo else {}
        return self._build(
            TransactionType.TRANSFER, ledger, sequence, fee, timestamp, amount, recipient, data
        )

    def deploy(
        self,
        ledger: Ledger,
        name: str,
        code: Code,
        *,
        fee: int | None = None,
        amount: int = 0,
        sequence: int | None = None,
        timestamp: int | None = None,
    ) -> Transaction:
        """Build and sign the deployment of a contract, with some coins if wanted.

        Without an explicit ``fee`` it pays the minimum, which depends on the size.
        """
        data = {"name": name, "code": code_to_json(code)}
        transaction = self._build(
            TransactionType.DEPLOY, ledger, sequence, fee or 0, timestamp, amount, None, data
        )
        while fee is None and transaction.fee < transaction.minimum_fee:
            # Writing the fee makes the transaction slightly longer, hence the loop.
            transaction = self.sign(replace(transaction, fee=transaction.minimum_fee))
        return transaction

    def call(
        self,
        ledger: Ledger,
        contract: str,
        *args: Value,
        fee: int = DEFAULT_CALL_FEE,
        amount: int = 0,
        sequence: int | None = None,
        timestamp: int | None = None,
    ) -> Transaction:
        """Build and sign a contract call. The fee limits the work that it may do."""
        data = {"args": list(args)}
        return self._build(
            TransactionType.CALL, ledger, sequence, fee, timestamp, amount, contract, data
        )

    def stake(
        self,
        ledger: Ledger,
        amount: int,
        *,
        fee: int = 0,
        sequence: int | None = None,
        timestamp: int | None = None,
    ) -> Transaction:
        """Build and sign the lock of some coins, to become a validator."""
        return self._build(TransactionType.STAKE, ledger, sequence, fee, timestamp, amount)

    def unstake(
        self,
        ledger: Ledger,
        amount: int,
        *,
        fee: int = 0,
        sequence: int | None = None,
        timestamp: int | None = None,
    ) -> Transaction:
        """Build and sign the release of staked coins."""
        return self._build(TransactionType.UNSTAKE, ledger, sequence, fee, timestamp, amount)

    def _build(
        self,
        kind: TransactionType,
        ledger: Ledger,
        sequence: int | None,
        fee: int,
        timestamp: int | None,
        amount: int,
        recipient: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> Transaction:
        return self.sign(
            Transaction(
                type=kind,
                chain_id=ledger.chain_id,
                sender=self.address,
                recipient=recipient,
                amount=amount,
                fee=fee,
                sequence=ledger.next_sequence(self.address) if sequence is None else sequence,
                timestamp=now_ms() if timestamp is None else timestamp,
                data=data or {},
            )
        )


@dataclass(frozen=True, slots=True)
class StoredWallet:
    """What can be known about a stored wallet without its passphrase."""

    name: str
    address: str


_KEYSTORE_FORMAT = 1
_KEYSTORE_FIELDS = frozenset({"format", "name", "address", "salt", "ciphertext", "mac"})
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class Keystore:
    """A directory with one encrypted file per wallet.

    The passphrase is stretched with scrypt, which is slow and needs memory on
    purpose, so that guessing passphrases is expensive. Each file has its own
    random salt, hence its own key, so that key can simply be XORed with the
    32-byte secret. A MAC detects wrong passphrases and altered files.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def list(self) -> list[StoredWallet]:
        """Return the stored wallets, by name.

        Files that are not wallets are skipped with a warning. An address is shown as
        the file has it: only :meth:`load`, which knows the passphrase, can detect
        that somebody has altered it.
        """
        found = []
        for path in sorted(self.directory.glob("*.json")):
            # The name of the file counts, as in load(). It may have been renamed.
            try:
                found.append(StoredWallet(path.stem, self.address_of(path.stem)))
            except WalletError as error:
                logger.warning("Skipping %s: %s", path, error)
        return found

    def save(self, name: str, wallet: Wallet, passphrase: str) -> StoredWallet:
        """Encrypt a wallet and store it under a new name.

        Raises:
            WalletError: If the name is not acceptable or already taken.
            OSError: If the file cannot be written. Nothing is left behind then.
        """
        path = self._path(name)
        salt = secrets.token_bytes(16)
        pad, mac_key = _derive_keys(passphrase, salt)
        content = {
            "format": _KEYSTORE_FORMAT,
            "name": name,
            "address": wallet.address,
            "salt": salt.hex(),
            "ciphertext": _xor(wallet.private_key, pad).hex(),
        }
        content["mac"] = _mac(mac_key, content)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            # "x" semantics: never overwrite a key, it could be the only copy.
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise WalletError(f"there is already a wallet called {name!r}") from None
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as file:
                json.dump(content, file, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
        except BaseException:
            path.unlink(missing_ok=True)  # half a wallet would only block its name
            raise
        return StoredWallet(name, wallet.address)

    def load(self, name: str, passphrase: str) -> Wallet:
        """Decrypt a stored wallet.

        Raises:
            WalletError: If it does not exist, is damaged, or the passphrase is wrong.
        """
        raw = self._read(name)
        pad, mac_key = _derive_keys(passphrase, bytes.fromhex(raw["salt"]))
        expected = _mac(mac_key, {key: raw[key] for key in raw if key != "mac"})
        if not hmac.compare_digest(expected, raw["mac"]):
            raise WalletError("wrong passphrase, or the wallet file was altered")
        return Wallet(_xor(bytes.fromhex(raw["ciphertext"]), pad))

    def address_of(self, name: str) -> str:
        """Return the address of a stored wallet. It needs no passphrase."""
        address: str = self._read(name)["address"]
        return address

    def _path(self, name: str) -> Path:
        if not _NAME.fullmatch(name):
            raise WalletError(
                "a wallet name has up to 32 lowercase letters, digits, hyphens or underscores"
            )
        return self.directory / f"{name}.json"

    def _read(self, name: str) -> dict[str, Any]:
        path = self._path(name)
        try:
            raw = require_keys(parse_json(path.read_text("ascii")), "wallet", _KEYSTORE_FIELDS)
        except FileNotFoundError:
            raise WalletError(f"there is no wallet called {name!r}") from None
        except (OSError, ValueError, SerializationError) as error:
            raise WalletError(f"{path} cannot be read: {error}") from error
        fine = (
            type(raw["format"]) is int  # 1.0 == 1, but a float cannot be hashed
            and raw["format"] == _KEYSTORE_FORMAT
            and isinstance(raw["name"], str)
            and isinstance(raw["address"], str)
            and is_hex(raw["salt"], 32)
            and is_hex(raw["ciphertext"], 64)
            and is_hex(raw["mac"], 64)
        )
        if not fine:
            raise WalletError(f"{path} is not a wallet of this version")
        return raw


def _derive_keys(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    # A passphrase from the environment may contain bytes that are not text, which
    # Python represents by surrogates.
    secret = passphrase.encode("utf-8", "surrogatepass")
    derived = hashlib.scrypt(secret, salt=salt, n=2**14, r=8, p=1, dklen=64)
    return derived[:32], derived[32:]


def _xor(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right, strict=True))


def _mac(key: bytes, content: dict[str, Any]) -> str:
    return hmac.new(key, canonical_json(content), hashlib.sha256).hexdigest()
