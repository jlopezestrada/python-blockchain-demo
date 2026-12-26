"""Chain configuration: the rules that every participant must share.

Two nodes can only agree on a ledger if they apply the same rules from the same
starting point. The configuration is therefore hashed into the genesis block:
nodes with different rules have different genesis blocks and refuse to talk to
each other instead of silently disagreeing later.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property
from types import MappingProxyType
from typing import Any

from blockchain_demo.crypto import is_contract_address, is_valid_address
from blockchain_demo.errors import ConfigError, SerializationError
from blockchain_demo.utils import MAX_INT, hash_object, require_int, require_keys, require_str

PROTOCOL_VERSION = 1
"""Raised when the rules of the code change, since nodes with other rules disagree."""

MAX_NAME = 24
MAX_LEADING_ZEROS = 12
"""Most leading zeros that can be configured: already 16**12 hashes per block."""
MAX_SUPPLY = MAX_INT // 2
"""Limit for the coins created at genesis. Leaves room for the block rewards."""
MAX_REWARD = 1_000_000
MAX_BLOCK_TRANSACTIONS = 1_000

DEFAULT_GENESIS_TIMESTAMP = 1_735_689_600_000  # 2025-01-01T00:00:00Z


class ConsensusType(StrEnum):
    """Ways to decide who may add the next block."""

    PROOF_OF_WORK = "pow"
    PROOF_OF_STAKE = "pos"


@dataclass(frozen=True, kw_only=True)
class ChainConfig:
    """The rules of one blockchain network.

    Attributes:
        name: Name of the network.
        consensus: Proof of Work or Proof of Stake.
        leading_zeros: Zero hex digits at the start of the first Proof of Work hashes.
        block_reward: New coins paid to the producer of each block.
        halving_interval: Blocks after which the reward halves; 0 for never.
        target_block_time: Intended milliseconds between blocks. It is the goal of
            the difficulty adjustment and the slot length in Proof of Stake.
        retarget_interval: Blocks between difficulty adjustments; 0 for never.
        max_block_transactions: Transactions allowed in a block, reward excluded.
        genesis_timestamp: Timestamp of the first block, in milliseconds.
        allocations: Coins that exist from the start, by address.
        stakes: Coins that are staked from the start, by address.
    """

    name: str = "blockchain-demo"
    consensus: ConsensusType = ConsensusType.PROOF_OF_WORK
    leading_zeros: int = 4
    block_reward: int = 50
    halving_interval: int = 1_000
    target_block_time: int = 10_000
    retarget_interval: int = 0
    max_block_transactions: int = 100
    genesis_timestamp: int = DEFAULT_GENESIS_TIMESTAMP
    allocations: Mapping[str, int] = field(default_factory=dict)
    stakes: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "consensus", ConsensusType(self.consensus))
        except ValueError:
            raise ConfigError("consensus must be 'pow' or 'pos'") from None
        try:
            self._check()
        except SerializationError as error:
            raise ConfigError(str(error)) from error
        object.__setattr__(self, "allocations", MappingProxyType(dict(self.allocations)))
        object.__setattr__(self, "stakes", MappingProxyType(dict(self.stakes)))

    def _check(self) -> None:
        if not require_str(self.name, "name", MAX_NAME).strip():
            raise ConfigError("the network needs a name")
        require_int(self.leading_zeros, "leading_zeros", 0, MAX_LEADING_ZEROS)
        require_int(self.block_reward, "block_reward", 0, MAX_REWARD)
        require_int(self.halving_interval, "halving_interval")
        require_int(self.target_block_time, "target_block_time", 1, 86_400_000)
        require_int(self.retarget_interval, "retarget_interval", 0, 100_000)
        require_int(
            self.max_block_transactions, "max_block_transactions", 1, MAX_BLOCK_TRANSACTIONS
        )
        require_int(self.genesis_timestamp, "genesis_timestamp")
        if self.retarget_interval == 1:
            raise ConfigError("retarget_interval needs at least 2 blocks to measure a duration")
        for name, balances in (("allocations", self.allocations), ("stakes", self.stakes)):
            for address, amount in balances.items():
                if not is_valid_address(address) or is_contract_address(address):
                    raise ConfigError(f"{name} has an invalid address: {address!r}")
                require_int(amount, f"{name} of {address}", 1)
        if sum(self.allocations.values()) + sum(self.stakes.values()) > MAX_SUPPLY:
            raise ConfigError(f"the initial supply cannot exceed {MAX_SUPPLY}")
        if self.consensus is ConsensusType.PROOF_OF_STAKE and not self.stakes:
            raise ConfigError("a Proof of Stake chain needs at least one initial stake")
        if self.consensus is ConsensusType.PROOF_OF_WORK and self.stakes:
            raise ConfigError("stakes only make sense on a Proof of Stake chain")

    @property
    def is_proof_of_stake(self) -> bool:
        """Whether validators, instead of miners, produce the blocks."""
        return self.consensus is ConsensusType.PROOF_OF_STAKE

    @property
    def initial_difficulty(self) -> int:
        """Expected number of hashes for the first blocks.

        A random hash starts with N zero hex digits once in ``16**N`` attempts.
        """
        return 1 if self.is_proof_of_stake else 16**self.leading_zeros

    def reward_at(self, height: int) -> int:
        """Return the new coins that the block at ``height`` may create.

        Halving the reward periodically puts a ceiling on the total supply, which
        is how Bitcoin will never have more than 21 million coins.
        """
        if self.halving_interval == 0:
            return self.block_reward
        return self.block_reward >> min(max(height - 1, 0) // self.halving_interval, 64)

    @cached_property
    def hash(self) -> str:
        """Hash of the whole configuration, stored in the genesis block."""
        return hash_object({"protocol": PROTOCOL_VERSION, **self.to_dict()})

    @property
    def chain_id(self) -> str:
        """Identifier that transactions are signed for.

        It includes part of the hash because names are not unique: a payment made
        on one demonstration chain must not be valid on another with the same name.
        """
        return f"{self.name}-{self.hash[:16]}"

    @property
    def max_clock_drift(self) -> int:
        """How far in the future a block may be, in milliseconds.

        Clocks are never exact, but a generous margin would let a validator publish
        blocks for slots that have not started yet.
        """
        return min(120_000, self.target_block_time // 2)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the configuration."""
        return {
            "name": self.name,
            "consensus": str(self.consensus),
            "leading_zeros": self.leading_zeros,
            "block_reward": self.block_reward,
            "halving_interval": self.halving_interval,
            "target_block_time": self.target_block_time,
            "retarget_interval": self.retarget_interval,
            "max_block_transactions": self.max_block_transactions,
            "genesis_timestamp": self.genesis_timestamp,
            "allocations": dict(self.allocations),
            "stakes": dict(self.stakes),
        }

    @classmethod
    def from_dict(cls, value: object) -> ChainConfig:
        """Rebuild a configuration from its JSON form.

        Raises:
            SerializationError: If fields are missing or unexpected.
            ConfigError: If a value is not acceptable.
        """
        raw = require_keys(value, "chain configuration", frozenset(cls.__dataclass_fields__))
        for name in ("allocations", "stakes"):
            if not isinstance(raw[name], dict):
                raise SerializationError(f"{name} must be an object")
        return cls(**raw)
