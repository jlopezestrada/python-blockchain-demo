"""Validation: deciding whether a block may join the chain.

Nothing that arrives from outside is trusted. A node recomputes every hash,
checks every signature and executes every transaction again. That is why a
blockchain does not need an administrator, and also why it is slower than a
database.

The same checks serve two purposes. When a block arrives, the first problem is
enough to reject it. When a whole chain is audited, all problems are collected, to
show how far the damage of a manipulation reaches.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from blockchain_demo.block import (
    MAX_BLOCK_GAS,
    MAX_BLOCK_SIZE,
    Block,
    BlockHeader,
    transactions_root,
)
from blockchain_demo.config import ChainConfig
from blockchain_demo.consensus import create_consensus
from blockchain_demo.crypto import is_account_address
from blockchain_demo.errors import (
    BlockchainError,
    InvalidBlockError,
    InvalidTransactionError,
    SerializationError,
)
from blockchain_demo.state import BlockContext, Receipt, State
from blockchain_demo.transaction import Transaction
from blockchain_demo.tree import BlockNode
from blockchain_demo.utils import ZERO_HASH


@dataclass(frozen=True, slots=True)
class Issue:
    """One broken rule.

    Attributes:
        code: Short machine-readable reason, such as ``"broken_link"``.
        message: Explanation for people.
    """

    code: str
    message: str


@dataclass(frozen=True, slots=True)
class BlockReport:
    """Everything that is wrong with one block."""

    height: int
    hash: str
    issues: tuple[Issue, ...]


_BAD_PROPOSER = ("bad_proposer", "the proposer is not a valid address")


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """Result of auditing a whole chain."""

    blocks: tuple[BlockReport, ...]

    @property
    def is_valid(self) -> bool:
        """Whether no rule is broken anywhere."""
        return bool(self.blocks) and not any(block.issues for block in self.blocks)

    @property
    def issue_count(self) -> int:
        """Number of broken rules."""
        return sum(len(block.issues) for block in self.blocks)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the report."""
        return {
            "valid": self.is_valid,
            "issue_count": self.issue_count,
            "blocks": [
                {
                    "height": block.height,
                    "hash": block.hash,
                    "issues": [
                        {"code": issue.code, "message": issue.message} for issue in block.issues
                    ],
                }
                for block in self.blocks
            ],
        }


def create_genesis(config: ChainConfig) -> BlockNode:
    """Build the first block, which follows from the configuration alone.

    It is the only block that nobody mines and nobody checks: it *is* the rules.
    """
    state = State.genesis(config.allocations, config.stakes)
    header = BlockHeader(
        height=0,
        previous_hash=ZERO_HASH,
        timestamp=config.genesis_timestamp,
        merkle_root=transactions_root([]),
        state_root=state.root(),
        difficulty=config.initial_difficulty,
        proposer="",
        message=f"Genesis Block {config.hash}",
    )
    return BlockNode(
        block=Block(header, ()),
        parent=None,
        state=state,
        validators=tuple(state.validators()),
    )


class Validator:
    """Applies the rules of one chain configuration to blocks."""

    def __init__(self, config: ChainConfig) -> None:
        self.config = config
        self.genesis = create_genesis(config)
        self.consensus = create_consensus(config)

    def connect(self, block: Block, parent: BlockNode, now: int | None) -> BlockNode:
        """Validate a block and return its node in the tree.

        Args:
            block: The candidate.
            parent: Node of the block that it extends.
            now: Current time, to refuse blocks from the future. ``None`` skips that
                check, for blocks that were already accepted once.

        Raises:
            InvalidBlockError: With the first broken rule.
        """
        self.check_header(block.header)
        inspection = _Inspection(self, block, parent, now)
        for issue in inspection.issues():
            raise InvalidBlockError(issue.code, issue.message)
        return inspection.node()

    def check_header(self, header: BlockHeader) -> None:
        """Check what is worth knowing before anybody works on the seal of a block.

        Raises:
            InvalidBlockError: If the header is malformed or nobody could be paid.
        """
        try:
            # Blocks that were built in Python instead of read from JSON have not been
            # through this check yet, and other nodes would refuse to read them.
            BlockHeader.from_dict(header.to_dict())
        except SerializationError as error:
            raise InvalidBlockError("malformed", str(error)) from error
        if not is_account_address(header.proposer):
            raise InvalidBlockError(*_BAD_PROPOSER)

    def audit(self, blocks: Sequence[Block]) -> ValidationReport:
        """Validate a complete chain from its first block and report every problem."""
        reports = []
        parent: BlockNode | None = None
        for position, original in enumerate(blocks):
            # Blocks remember their hash once computed. An audit must not rely on
            # that memory, so it works on a fresh copy.
            block, issues = _rebuild(original)
            if parent is None:
                node = self._audit_genesis(block, issues)
            else:
                inspection = _Inspection(self, block, parent, None)
                issues.extend(inspection.issues())
                node = inspection.node()
                parent.state = None  # not needed any more
            reports.append(BlockReport(position, block.hash, tuple(issues)))
            parent = node
        return ValidationReport(tuple(reports))

    def _audit_genesis(self, block: Block, issues: list[Issue]) -> BlockNode:
        node = create_genesis(self.config)
        if block != node.block:
            issues.append(Issue("bad_genesis", "the first block is not the one of this network"))
            node = BlockNode(block=block, parent=None, state=None)
        return node

    def coinbase(self, header: BlockHeader, others: Sequence[Transaction]) -> Transaction:
        """Return the only reward that is acceptable in a block.

        Nothing in it is left to the producer, so there is nothing else to check.
        """
        reward = self.config.reward_at(header.height)
        return Transaction.coinbase(
            chain_id=self.config.chain_id,
            recipient=header.proposer,
            amount=reward + sum(transaction.fee for transaction in others),
            height=header.height,
            timestamp=header.timestamp,
        )

    def execute(
        self, transactions: Sequence[Transaction], state: State, context: BlockContext
    ) -> tuple[Receipt, ...]:
        """Apply the transactions of a block, reward included, to a state.

        The reward is paid last, so it can only be spent from the next block on.

        Raises:
            InvalidTransactionError: If a transaction cannot be executed.
        """
        receipts = [Receipt(transaction=transactions[0].hash)]
        for position, transaction in enumerate(transactions[1:], start=1):
            try:
                receipts.append(state.apply(transaction, context))
            except InvalidTransactionError as error:
                raise InvalidTransactionError(f"transaction {position}: {error}") from error
        state.credit(str(transactions[0].recipient), transactions[0].amount)
        return tuple(receipts)

    def context(self, height: int, timestamp: int) -> BlockContext:
        """Return what contracts may know about a block."""
        return BlockContext(
            height=height, timestamp=timestamp, staking=self.config.is_proof_of_stake
        )


class _Inspection:
    """The checks of a single block, from the cheapest to the most expensive.

    The order matters. A forged block is rejected by its missing proof of work
    before the node spends time on signatures, so flooding it with junk is costly
    for the attacker and cheap for the node.
    """

    def __init__(self, rules: Validator, block: Block, parent: BlockNode, now: int | None) -> None:
        self.rules = rules
        self.block = block
        self.header = block.header
        self.parent = parent
        self.now = now
        self.state: State | None = None
        self.receipts: tuple[Receipt, ...] = ()

    def node(self) -> BlockNode:
        """Return the tree node of the block, once the checks have run."""
        return BlockNode(
            block=self.block,
            parent=self.parent,
            state=self.state,
            receipts=self.receipts,
            total_work=self.parent.total_work + self.rules.consensus.weight(self.header),
            validators=self._validators(),
        )

    def _validators(self) -> tuple[tuple[str, int], ...]:
        if self.state is None or not self.rules.config.is_proof_of_stake:
            return ()
        return tuple(self.state.validators())

    def issues(self) -> Iterator[Issue]:
        """Yield the broken rules, lazily."""
        yield from self._check_link()
        yield from self._check_time()
        yield from self._check_seal()
        body_is_fine = True
        for issue in self._check_body():
            body_is_fine = False
            yield issue
        if self.parent.state is None:
            yield Issue("unknown_state", "balances cannot be verified after an invalid block")
        elif body_is_fine:
            yield from self._check_execution(self.parent.state.copy())

    def _check_link(self) -> Iterator[Issue]:
        if self.header.previous_hash != self.parent.block.hash:
            yield Issue("broken_link", "previous_hash is not the hash of the block before")
        if self.header.height != self.parent.height + 1:
            yield Issue(
                "bad_height",
                f"the height is {self.header.height}, expected {self.parent.height + 1}",
            )

    def _check_time(self) -> Iterator[Issue]:
        if self.header.timestamp <= self.parent.block.timestamp:
            yield Issue("bad_timestamp", "the block is not later than the block before")
        latest = None if self.now is None else self.now + self.rules.config.max_clock_drift
        if latest is not None and self.header.timestamp > latest:
            # It may become valid later, so the sender is not necessarily to blame.
            yield Issue("too_early", "the block comes from the future")

    def _check_seal(self) -> Iterator[Issue]:
        expected = self.rules.consensus.expected_difficulty(self.parent)
        if self.header.difficulty != expected:
            yield Issue(
                "bad_difficulty", f"the difficulty is {self.header.difficulty}, expected {expected}"
            )
        problem = self.rules.consensus.check_seal(self.header, self.parent)
        if problem is not None:
            yield Issue(*problem)

    def _check_body(self) -> Iterator[Issue]:
        if not is_account_address(self.header.proposer):
            yield Issue(*_BAD_PROPOSER)
        transactions = self.block.transactions
        if self.block.compute_merkle_root() != self.header.merkle_root:
            yield Issue("bad_merkle_root", "the transactions are not those the header commits to")
        if len(transactions) > self.rules.config.max_block_transactions + 1:
            yield Issue("too_large", "the block has too many transactions")
        if self.block.size > MAX_BLOCK_SIZE:
            yield Issue("too_large", f"the transactions take more than {MAX_BLOCK_SIZE} bytes")
        if sum(transaction.gas_limit for transaction in transactions) > MAX_BLOCK_GAS:
            yield Issue("too_large", f"the contract calls may use more than {MAX_BLOCK_GAS} gas")
        if transactions[:1] != (self.rules.coinbase(self.header, transactions[1:]),):
            yield Issue("bad_coinbase", "the first transaction is not the reward of this block")
        for position, transaction in enumerate(transactions[1:], start=1):
            if transaction.is_coinbase:
                yield Issue("bad_coinbase", "there can only be one block reward")
                continue
            if transaction.chain_id != self.rules.config.chain_id:
                yield Issue("bad_transaction", f"transaction {position} is for another chain")
            try:
                transaction.check()
            except InvalidTransactionError as error:
                yield Issue("bad_transaction", f"transaction {position}: {error}")

    def _check_execution(self, state: State) -> Iterator[Issue]:
        context = self.rules.context(self.header.height, self.header.timestamp)
        try:
            self.receipts = self.rules.execute(self.block.transactions, state, context)
        except InvalidTransactionError as error:
            yield Issue("bad_state", str(error))
            return
        if state.root() != self.header.state_root:
            yield Issue("bad_state_root", "executing the block gives different balances")
        self.state = state


def _rebuild(block: Block) -> tuple[Block, list[Issue]]:
    try:
        return Block.from_dict(block.to_dict()), []
    except BlockchainError as error:
        return block, [Issue("malformed", str(error))]
