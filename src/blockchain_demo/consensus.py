"""Consensus: who may add the next block, and how everybody can check it.

A network without a boss needs a rule that makes proposing blocks costly to abuse
and cheap to verify. This module has the two best-known ones behind the same small
interface:

* :class:`ProofOfWork` makes miners burn computing power.
* :class:`ProofOfStake` picks validators at random, in proportion to the coins
  that they have locked.

Both also define how much a block *weighs*. When the chain splits, everybody
follows the branch with the greatest total weight.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from itertools import accumulate, islice

from blockchain_demo.block import Block, BlockHeader
from blockchain_demo.config import ChainConfig
from blockchain_demo.crypto import address_from_public_key, sign, verify
from blockchain_demo.tree import BlockNode
from blockchain_demo.utils import MAX_INT, hash_object, is_hex

MAX_ADJUSTMENT = 4
"""The difficulty changes at most by this factor at a time, up or down."""

STAKE_DELAY = 10
"""Blocks until staked coins take part in the draw, and until unstaked ones leave it."""

SEED_DELAY = 5
"""Age in blocks of the hash that decides the draw. Must be less than STAKE_DELAY."""

_BLOCK_SIGNING_DOMAIN = b"blockchain-demo/block\n"


class Consensus(ABC):
    """The rules that decide who may produce a block."""

    def __init__(self, config: ChainConfig) -> None:
        self.config = config

    @abstractmethod
    def expected_difficulty(self, parent: BlockNode) -> int:
        """Return the difficulty that a child of ``parent`` must declare."""

    @abstractmethod
    def check_seal(self, header: BlockHeader, parent: BlockNode) -> tuple[str, str] | None:
        """Check the proof that the producer was entitled to make the block.

        Returns:
            ``None`` when it is fine, or a ``(code, message)`` pair.
        """

    def weight(self, header: BlockHeader) -> int:
        """Return how much the block counts when choosing between branches."""
        return header.difficulty


class ProofOfWork(Consensus):
    """Find a number that makes the block hash small enough.

    Hashes are unpredictable, so the only way is to try. ``difficulty`` is the
    average number of attempts. Checking the result takes a single hash, and
    rewriting history means doing all the work again, faster than everyone else.
    """

    def expected_difficulty(self, parent: BlockNode) -> int:
        """Adjust the difficulty so that blocks keep their intended pace.

        Every ``retarget_interval`` blocks, the time they really took is compared
        with the time they should have taken. All nodes compute the same result
        from the same headers.
        """
        interval = self.config.retarget_interval
        current = parent.block.difficulty
        if interval == 0 or parent.height == 0 or parent.height % interval != 0:
            return current
        first = next(islice(parent.ancestors(), interval, None))
        gaps = interval
        if first.height == 0:
            # The genesis timestamp is a constant, not the moment mining began.
            first = next(islice(parent.ancestors(), interval - 1, None))
            gaps = interval - 1
        actual = max(parent.block.timestamp - first.block.timestamp, 1)
        adjusted = current * gaps * self.config.target_block_time // actual
        lowest, highest = current // MAX_ADJUSTMENT, current * MAX_ADJUSTMENT
        return max(1, min(max(adjusted, lowest), highest, MAX_INT))

    def check_seal(self, header: BlockHeader, parent: BlockNode) -> tuple[str, str] | None:
        """Check the proof of work."""
        del parent
        if header.public_key or header.signature:
            return "bad_seal", "Proof of Work blocks are not signed"
        if not meets_difficulty(header.hash, header.difficulty):
            return "bad_proof", "the block hash does not meet the difficulty"
        return None


class ProofOfStake(Consensus):
    """Draw the producer of each block among those who have coins at stake.

    Time after a block is divided in slots, and each slot has one winner that
    everybody can compute. If the winner is offline, the next slot has another.

    The draw must not be open to manipulation. If it used the current stakes and a
    seed that is known in advance, anyone could try amounts and addresses on paper
    until they found some that win, and only then stake them. So the stakes are
    taken from ``STAKE_DELAY`` blocks ago, and the seed is the hash of a later block
    that did not exist when those stakes were fixed.

    This is still a teaching version. Real networks also punish validators who sign
    two competing blocks, make them wait before they withdraw their coins, and use
    a source of randomness that no single validator can influence.
    """

    def expected_difficulty(self, parent: BlockNode) -> int:
        """Return 1: all blocks weigh the same, so the longest branch wins."""
        del parent
        return 1

    def slot_of(self, parent: BlockNode, timestamp: int) -> int:
        """Return the slot of a timestamp. Slot 1 starts one block time after the parent."""
        return (timestamp - parent.block.timestamp) // self.config.target_block_time

    def validators_for(self, parent: BlockNode) -> tuple[tuple[str, int], ...]:
        """Return the stakes that take part in the draw for the child of ``parent``."""
        return parent.ancestor_at(max(0, parent.height + 1 - STAKE_DELAY)).validators

    def proposer(self, parent: BlockNode, slot: int) -> str:
        """Return the validator that may produce a child of ``parent`` in a slot.

        The probability of each one is proportional to their stake.
        """
        validators = self.validators_for(parent)
        height = parent.height + 1
        source = parent.ancestor_at(max(0, height - SEED_DELAY))
        seed = hash_object(["proof-of-stake", source.block.hash, height, slot])
        ticket = int(seed, 16) % sum(stake for _, stake in validators)
        # Lay the stakes end to end on a line and see where the ticket falls.
        ends = accumulate(stake for _, stake in validators)
        return next(
            address for (address, _), end in zip(validators, ends, strict=True) if ticket < end
        )

    def next_turn(
        self, parent: BlockNode, addresses: Iterable[str], now: int
    ) -> tuple[str, int] | None:
        """Return the validator and timestamp of the turn that is open now, if it is ours.

        Args:
            parent: The block to build on.
            addresses: Validators whose keys are available.
            now: Current time in milliseconds.
        """
        slot = self.slot_of(parent, now)
        if slot < 1:
            return None
        winner = self.proposer(parent, slot)
        return (winner, now) if winner in set(addresses) else None

    def sign_block(self, block: Block, private_key: bytes) -> Block:
        """Seal a block with the key of its validator."""
        signature = sign(private_key, _BLOCK_SIGNING_DOMAIN + block.header.seal_hash)
        return block.with_seal(signature=signature.hex())

    def check_seal(self, header: BlockHeader, parent: BlockNode) -> tuple[str, str] | None:
        """Check that it was the turn of the proposer, and that they signed."""
        if header.nonce:
            return "bad_seal", "Proof of Stake blocks have no nonce"
        slot = self.slot_of(parent, header.timestamp)
        if slot < 1:
            return "bad_proposer", "the block is earlier than the first slot after its parent"
        # When a broken chain is audited, the stakes may be unknown at this point.
        known = bool(self.validators_for(parent))
        if known and self.proposer(parent, slot) != header.proposer:
            return "bad_proposer", f"it was not the turn of {header.proposer} in slot {slot}"
        if not is_hex(header.public_key, 66) or not is_hex(header.signature, 128):
            return "bad_seal", "the block is not signed"
        public_key = bytes.fromhex(header.public_key)
        if address_from_public_key(public_key) != header.proposer:
            return "bad_seal", "the block is signed by somebody other than its proposer"
        message = _BLOCK_SIGNING_DOMAIN + header.seal_hash
        if not verify(public_key, message, bytes.fromhex(header.signature)):
            return "bad_seal", "the signature of the proposer does not match the block"
        return None


def meets_difficulty(block_hash: str, difficulty: int) -> bool:
    """Tell whether a hash is small enough for a difficulty.

    A hash is a random number below ``2**256``. It is below ``2**256 / difficulty``
    once in ``difficulty`` attempts on average. With a difficulty of ``16**4`` this
    is the same as starting with four zeros.
    """
    return int(block_hash, 16) * difficulty < 2**256


def create_consensus(config: ChainConfig) -> Consensus:
    """Return the consensus rules that a configuration asks for."""
    return ProofOfStake(config) if config.is_proof_of_stake else ProofOfWork(config)
