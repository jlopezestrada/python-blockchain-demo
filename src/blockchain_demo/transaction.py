"""Transactions: signed instructions that change the ledger.

A transaction is only a message. What makes it trustworthy is the digital
signature: anyone can check that the owner of the sending address wrote exactly
these fields, and nobody else could have written them.

Transactions are immutable. To "change" one, build a new one, which then has a
different hash and needs a new signature.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property
from types import MappingProxyType
from typing import Any

from blockchain_demo.contracts.vm import (
    GAS_PER_FEE,
    MAX_ARGS,
    MAX_GAS,
    MAX_STRING,
    Code,
    Value,
    validate_code,
)
from blockchain_demo.crypto import (
    address_from_public_key,
    is_account_address,
    is_contract_address,
    verify,
)
from blockchain_demo.errors import (
    BlockchainError,
    InvalidTransactionError,
    SerializationError,
)
from blockchain_demo.utils import (
    canonical_json,
    hash_object,
    is_hex,
    require_int,
    require_keys,
    require_str,
)

MAX_CHAIN_ID = 41
MAX_MEMO = 140
MAX_CONTRACT_NAME = 40
MAX_TRANSACTION_SIZE = 16_384
"""Largest transaction, in bytes of canonical JSON."""
GAS_PER_BYTE = 1
"""Price of storing one byte of a contract deployment."""

_SIGNING_DOMAIN = b"blockchain-demo/transaction\n"


class TransactionType(StrEnum):
    """What a transaction does."""

    COINBASE = "coinbase"
    """Creates the block reward. Only the block producer adds it, once per block."""
    TRANSFER = "transfer"
    """Moves coins from one account to another."""
    DEPLOY = "deploy"
    """Stores a smart contract on the chain."""
    CALL = "call"
    """Runs a smart contract."""
    STAKE = "stake"
    """Locks coins to become a Proof of Stake validator."""
    UNSTAKE = "unstake"
    """Unlocks staked coins."""


@dataclass(frozen=True, kw_only=True)
class Transaction:
    """One entry of the ledger.

    Attributes:
        type: What the transaction does.
        chain_id: Identifier of the network it is meant for. It is signed, so a
            transaction from a test network cannot be replayed on another one.
        sender: Address that pays, or ``None`` for the block reward.
        recipient: Address that receives, or ``None`` when there is none.
        amount: Coins moved, as an integer. Money and floats do not mix.
        fee: Coins offered to whoever includes the transaction in a block.
        sequence: How many transactions the sender made before this one. It puts
            them in order and makes it impossible to execute one twice. Ethereum
            calls it "nonce", a word that here only means the miners' number.
        timestamp: Creation time in milliseconds. Informative only.
        data: Extra fields that depend on the type (memo, contract code, ...).
        public_key: Compressed public key of the sender, in hex.
        signature: Signature over every other field, in hex.
    """

    type: TransactionType
    chain_id: str
    sender: str | None
    recipient: str | None
    amount: int
    fee: int
    sequence: int
    timestamp: int
    data: Mapping[str, Any] = field(default_factory=dict)
    public_key: str = ""
    signature: str = ""

    def __post_init__(self) -> None:
        # A frozen dataclass can still hold a mutable dict. Freezing the payload
        # as well guarantees that the cached hash always matches the content.
        object.__setattr__(self, "data", _freeze(self.data))

    @classmethod
    def coinbase(
        cls, *, chain_id: str, recipient: str, amount: int, height: int, timestamp: int
    ) -> Transaction:
        """Build the transaction that pays the producer of a block."""
        return cls(
            type=TransactionType.COINBASE,
            chain_id=chain_id,
            sender=None,
            recipient=recipient,
            amount=amount,
            fee=0,
            sequence=height,
            timestamp=timestamp,
        )

    @property
    def is_coinbase(self) -> bool:
        """Whether this is a block reward."""
        return self.type is TransactionType.COINBASE

    @property
    def cost(self) -> int:
        """Coins that leave the sender's spendable balance if this is executed."""
        if self.type is TransactionType.UNSTAKE:
            return self.fee
        return self.amount + self.fee

    @property
    def gas_limit(self) -> int:
        """Most work that a ``CALL`` may do. The fee pays for it in advance."""
        if self.type is not TransactionType.CALL:
            return 0
        return min(self.fee * GAS_PER_FEE, MAX_GAS)

    @property
    def minimum_fee(self) -> int:
        """Smallest fee that lets the transaction into a block.

        A plain transfer may be free, although miners will prefer others. Running
        code costs gas, and storing it forever costs by the byte.
        """
        if self.type is TransactionType.DEPLOY:
            return -(-self.size * GAS_PER_BYTE // GAS_PER_FEE)
        return 1 if self.type is TransactionType.CALL else 0

    @cached_property
    def hash(self) -> str:
        """Identifier of the transaction: the hash of all its fields.

        The signature is covered too, so the Merkle root of a block commits to
        every byte that was needed to validate it.
        """
        return hash_object(self.to_dict())

    @cached_property
    def size(self) -> int:
        """Size in bytes of the canonical JSON form."""
        return len(canonical_json(self.to_dict()))

    @cached_property
    def code(self) -> Code:
        """Validated contract code of a ``DEPLOY`` transaction."""
        return validate_code(_thaw(self.data.get("code")))

    @property
    def args(self) -> tuple[Value, ...]:
        """Arguments of a ``CALL`` transaction."""
        args: tuple[Value, ...] = self.data.get("args", ())
        return args

    def signing_bytes(self) -> bytes:
        """Return the message that the sender signs: every field but the signature.

        The prefix keeps signatures made for transactions from being valid for
        anything else that the same key may sign, such as a block.
        """
        fields = self.to_dict()
        del fields["signature"]
        return _SIGNING_DOMAIN + canonical_json(fields)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the transaction."""
        return {
            "type": str(self.type),
            "chain_id": self.chain_id,
            "sender": self.sender,
            "recipient": self.recipient,
            "amount": self.amount,
            "fee": self.fee,
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "data": _thaw(self.data),
            "public_key": self.public_key,
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, value: object) -> Transaction:
        """Rebuild a transaction from its JSON form.

        This checks shapes and types. :meth:`check` checks the meaning.

        Raises:
            SerializationError: If a field is missing, unexpected or mistyped.
        """
        raw = require_keys(value, "transaction", _FIELDS)
        kind = require_str(raw["type"], "type", 16)
        try:
            transaction_type = TransactionType(kind)
        except ValueError:
            raise SerializationError(f"unknown transaction type {kind!r}") from None
        if not isinstance(raw["data"], dict):
            raise SerializationError("data must be an object")
        transaction = cls(
            type=transaction_type,
            chain_id=require_str(raw["chain_id"], "chain_id", MAX_CHAIN_ID),
            sender=_optional_address(raw["sender"], "sender"),
            recipient=_optional_address(raw["recipient"], "recipient"),
            amount=require_int(raw["amount"], "amount"),
            fee=require_int(raw["fee"], "fee"),
            sequence=require_int(raw["sequence"], "sequence"),
            timestamp=require_int(raw["timestamp"], "timestamp"),
            data=raw["data"],
            public_key=require_str(raw["public_key"], "public_key", 66),
            signature=require_str(raw["signature"], "signature", 128),
        )
        if transaction.size > MAX_TRANSACTION_SIZE:
            raise SerializationError(
                f"transaction takes {transaction.size} bytes, the limit is {MAX_TRANSACTION_SIZE}"
            )
        return transaction

    def check(self) -> None:
        """Check every rule that does not depend on the state of the ledger.

        Raises:
            InvalidTransactionError: If a rule is broken.
        """
        self.check_fields()
        if not self.is_coinbase:
            self._check_signature()

    def check_fields(self) -> None:
        """Do the cheap part of :meth:`check`, which is everything but the signature.

        Raises:
            InvalidTransactionError: If a rule is broken.
        """
        if type(self.type) is not TransactionType:
            # The text "call" equals TransactionType.CALL without being it, so the
            # rules about gas and fees would not apply.
            raise InvalidTransactionError("type must be a TransactionType")
        try:
            # The round trip re-checks types and ranges of transactions that
            # were built in Python instead of read from JSON.
            Transaction.from_dict(self.to_dict())
            self._check_fields()
        except InvalidTransactionError:
            raise
        except BlockchainError as error:
            raise InvalidTransactionError(str(error)) from error

    def _check_fields(self) -> None:
        if not self.chain_id:
            raise InvalidTransactionError("chain_id is empty")
        checks = {
            TransactionType.COINBASE: self._check_coinbase,
            TransactionType.TRANSFER: self._check_transfer,
            TransactionType.DEPLOY: self._check_deploy,
            TransactionType.CALL: self._check_call,
            TransactionType.STAKE: self._check_stake,
            TransactionType.UNSTAKE: self._check_stake,
        }
        checks[self.type]()

    def _check_coinbase(self) -> None:
        if self.sender is not None or self.fee or self.public_key or self.signature:
            raise InvalidTransactionError("a coinbase has no sender, fee or signature")
        if not is_account_address(self.recipient):
            raise InvalidTransactionError("a coinbase needs a valid recipient address")
        self._check_data(frozenset())

    def _check_transfer(self) -> None:
        if not is_account_address(self.recipient):
            # Contracts receive coins through CALL, which runs their code. A plain
            # transfer to one would be lost without the contract noticing.
            raise InvalidTransactionError("a transfer needs a valid recipient address")
        if self.amount == 0:
            raise InvalidTransactionError("a transfer must move at least 1 coin")
        self._check_data(frozenset({"memo"}) if self.data else frozenset())
        require_str(self.data.get("memo", ""), "memo", MAX_MEMO)

    def _check_deploy(self) -> None:
        if self.recipient is not None:
            raise InvalidTransactionError("a deployment has no recipient")
        self._check_data(frozenset({"code", "name"}))
        if not require_str(self.data["name"], "name", MAX_CONTRACT_NAME).strip():
            raise InvalidTransactionError("a contract needs a name")
        _ = self.code  # raises when the code is malformed

    def _check_call(self) -> None:
        if not is_contract_address(self.recipient):
            raise InvalidTransactionError("a call needs the address of a contract")
        self._check_data(frozenset({"args"}))
        check_call_args(_thaw(self.data["args"]))

    def _check_stake(self) -> None:
        if self.recipient is not None:
            raise InvalidTransactionError(f"{self.type} has no recipient")
        if self.amount == 0:
            raise InvalidTransactionError(f"{self.type} needs an amount")
        self._check_data(frozenset())

    def _check_data(self, keys: frozenset[str]) -> None:
        require_keys(_thaw(self.data), "data", keys)

    def _check_signature(self) -> None:
        if not is_account_address(self.sender):
            raise InvalidTransactionError("sender is not a valid address")
        if not is_hex(self.public_key, 66) or not is_hex(self.signature, 128):
            raise InvalidTransactionError("the transaction is not signed")
        public_key = bytes.fromhex(self.public_key)
        if address_from_public_key(public_key) != self.sender:
            raise InvalidTransactionError("the public key does not belong to the sender")
        if not verify(public_key, self.signing_bytes(), bytes.fromhex(self.signature)):
            raise InvalidTransactionError("the signature does not match the transaction")


def check_call_args(args: object) -> tuple[Value, ...]:
    """Check the arguments of a contract call read from outside.

    Raises:
        SerializationError: If they are not a short list of integers and strings.
    """
    if not isinstance(args, list | tuple):
        raise SerializationError("args must be a list")
    if len(args) > MAX_ARGS:
        raise SerializationError(f"a call takes at most {MAX_ARGS} arguments")
    return tuple(
        require_str(arg, "argument", MAX_STRING)
        if isinstance(arg, str)
        else require_int(arg, "argument")
        for arg in args
    )


_FIELDS = frozenset(
    {
        "type",
        "chain_id",
        "sender",
        "recipient",
        "amount",
        "fee",
        "sequence",
        "timestamp",
        "data",
        "public_key",
        "signature",
    }
)


def _optional_address(value: object, name: str) -> str | None:
    return None if value is None else require_str(value, name, 64)


# Payloads are shallow (the deepest is a list of instructions), so anything
# nested further than this is not a transaction.
_MAX_DEPTH = 4


def _freeze(value: Any, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        raise SerializationError("data is nested too deeply")
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item, depth + 1) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(item, depth + 1) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value
