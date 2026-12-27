"""Blocks: batches of transactions sealed into the chain.

A block has two parts. The *header* is a small fixed set of fields that
summarises everything: it names the previous block by its hash, commits to the
transactions through a Merkle root and to the resulting balances through a state
root. The *body* is the list of transactions.

Changing one character anywhere changes a root, which changes the header, which
changes the block hash, which breaks the link held by the next block. That chain
of consequences is what "tamper-evident" means.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from blockchain_demo.errors import SerializationError
from blockchain_demo.merkle import merkle_root
from blockchain_demo.transaction import Transaction
from blockchain_demo.utils import (
    canonical_json,
    is_hex,
    require_int,
    require_keys,
    require_str,
    sha256,
    sha256_hex,
)

MAX_MESSAGE = 100
MAX_BLOCK_SIZE = 1_000_000
"""Largest sum of transaction sizes in a block, in bytes."""
MAX_BLOCK_GAS = 1_000_000
"""Largest sum of the gas limits of the contract calls in a block.

Every node has to execute the block before the next one arrives.
"""


@dataclass(frozen=True, kw_only=True)
class BlockHeader:
    """The part of a block that is hashed.

    Attributes:
        height: Position in the chain. The genesis block is at height 0.
        previous_hash: Hash of the block before this one.
        timestamp: Creation time in milliseconds.
        merkle_root: Commitment to the ordered list of transactions.
        state_root: Commitment to every balance and contract after this block.
        difficulty: Expected number of hashes needed to seal the block.
        proposer: Address of the miner or validator that produced the block.
        message: Short free text. The genesis block names its configuration here.
        nonce: The number miners look for in Proof of Work.
        public_key: Key of the validator, in Proof of Stake.
        signature: Signature of the validator, in Proof of Stake.
    """

    height: int
    previous_hash: str
    timestamp: int
    merkle_root: str
    state_root: str
    difficulty: int
    proposer: str
    message: str = ""
    nonce: int = 0
    public_key: str = ""
    signature: str = ""

    @cached_property
    def seal_hash(self) -> bytes:
        """Digest of everything except the seal (nonce and signature).

        A miner computes this once and then only hashes 40 bytes per attempt. A
        validator signs it.
        """
        fields = self.to_dict()
        del fields["nonce"], fields["signature"]
        return sha256(canonical_json(fields))

    @cached_property
    def hash(self) -> str:
        """The block hash: SHA-256 of the seal hash, the nonce and the signature."""
        return sha256_hex(
            self.seal_hash + self.nonce.to_bytes(8, "big") + self.signature.encode("ascii")
        )

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the header."""
        return {
            "height": self.height,
            "previous_hash": self.previous_hash,
            "timestamp": self.timestamp,
            "merkle_root": self.merkle_root,
            "state_root": self.state_root,
            "difficulty": self.difficulty,
            "proposer": self.proposer,
            "message": self.message,
            "nonce": self.nonce,
            "public_key": self.public_key,
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, value: object) -> BlockHeader:
        """Rebuild a header from its JSON form.

        Raises:
            SerializationError: If a field is missing, unexpected or mistyped.
        """
        raw = require_keys(value, "block header", _HEADER_FIELDS)
        return cls(
            height=require_int(raw["height"], "height"),
            previous_hash=_require_hash(raw["previous_hash"], "previous_hash"),
            timestamp=require_int(raw["timestamp"], "timestamp"),
            merkle_root=_require_hash(raw["merkle_root"], "merkle_root"),
            state_root=_require_hash(raw["state_root"], "state_root"),
            difficulty=require_int(raw["difficulty"], "difficulty", 1),
            proposer=require_str(raw["proposer"], "proposer", 64),
            message=require_str(raw["message"], "message", MAX_MESSAGE),
            nonce=require_int(raw["nonce"], "nonce"),
            public_key=_require_hex_or_empty(raw["public_key"], "public_key", 66),
            signature=_require_hex_or_empty(raw["signature"], "signature", 128),
        )


@dataclass(frozen=True)
class Block:
    """A header and the transactions it commits to."""

    header: BlockHeader
    transactions: tuple[Transaction, ...]

    @property
    def height(self) -> int:
        """Position in the chain."""
        return self.header.height

    @property
    def hash(self) -> str:
        """Hash that identifies the block."""
        return self.header.hash

    @property
    def previous_hash(self) -> str:
        """Hash of the block before this one."""
        return self.header.previous_hash

    @property
    def timestamp(self) -> int:
        """Creation time in milliseconds."""
        return self.header.timestamp

    @property
    def difficulty(self) -> int:
        """Expected number of hashes needed to seal the block."""
        return self.header.difficulty

    @property
    def nonce(self) -> int:
        """Number found by the miner."""
        return self.header.nonce

    @property
    def proposer(self) -> str:
        """Address of the miner or validator."""
        return self.header.proposer

    @property
    def size(self) -> int:
        """Sum of the sizes of the transactions, in bytes."""
        return sum(transaction.size for transaction in self.transactions)

    def compute_merkle_root(self) -> str:
        """Recompute the Merkle root from the transactions."""
        return transactions_root(self.transactions)

    def with_seal(self, *, nonce: int = 0, signature: str = "") -> Block:
        """Return the same block with a nonce or a signature filled in."""
        return replace(self, header=replace(self.header, nonce=nonce, signature=signature))

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the block."""
        return {
            "header": self.header.to_dict(),
            "transactions": [transaction.to_dict() for transaction in self.transactions],
        }

    @classmethod
    def from_dict(cls, value: object) -> Block:
        """Rebuild a block from its JSON form.

        Hashes are not part of that form on purpose: they are always recomputed,
        never believed.

        Raises:
            SerializationError: If the data does not have the shape of a block.
        """
        raw = require_keys(value, "block", {"header", "transactions"})
        if not isinstance(raw["transactions"], list):
            raise SerializationError("transactions must be a list")
        return cls(
            header=BlockHeader.from_dict(raw["header"]),
            transactions=tuple(Transaction.from_dict(item) for item in raw["transactions"]),
        )


def transactions_root(transactions: Sequence[Transaction]) -> str:
    """Return the Merkle root of a list of transactions."""
    return merkle_root([transaction.hash for transaction in transactions])


_HEADER_FIELDS = frozenset(BlockHeader.__dataclass_fields__)


def _require_hash(value: object, name: str) -> str:
    if not is_hex(value, 64):
        raise SerializationError(f"{name} must be 64 lowercase hex characters")
    return str(value)


def _require_hex_or_empty(value: object, name: str, length: int) -> str:
    if value != "" and not is_hex(value, length):
        raise SerializationError(f"{name} must be {length} lowercase hex characters or empty")
    return str(value)
