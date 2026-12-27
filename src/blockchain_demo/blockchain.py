"""The blockchain: a tree of validated blocks and the best path through it.

This class ties the other modules together. It accepts transactions into the
mempool, packs them into blocks, accepts blocks from others, chooses the best
branch when the chain splits and answers questions about the ledger.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import takewhile

from blockchain_demo.block import (
    MAX_BLOCK_GAS,
    MAX_BLOCK_SIZE,
    Block,
    BlockHeader,
    transactions_root,
)
from blockchain_demo.config import ChainConfig
from blockchain_demo.consensus import ProofOfStake
from blockchain_demo.contracts.vm import ExecutionResult, Trace, Value
from blockchain_demo.errors import (
    InvalidBlockError,
    InvalidTransactionError,
    MiningError,
    StorageError,
    UnknownParentError,
)
from blockchain_demo.mempool import Mempool
from blockchain_demo.merkle import ProofStep, merkle_proof
from blockchain_demo.mining import ProgressCallback, search, search_parallel
from blockchain_demo.state import Account, BlockContext, Contract, Receipt, State
from blockchain_demo.storage import BlockStore
from blockchain_demo.transaction import Transaction, check_call_args
from blockchain_demo.tree import BlockNode
from blockchain_demo.utils import ZERO_HASH, now_ms, require_int
from blockchain_demo.validation import ValidationReport, Validator
from blockchain_demo.wallet import Wallet

logger = logging.getLogger(__name__)

MAX_REORG_DEPTH = 100
"""Blocks this deep are final: no competing branch may start below them.

It bounds the memory of a node, and the damage of somebody who secretly prepares a
long alternative history.
"""

_COINBASE_ROOM = 1_000
"""Bytes of a block that are kept free for the block reward."""


class AddBlockResult(StrEnum):
    """What happened to a valid block."""

    EXTENDED = "extended"
    """It is the new tip of the chain."""
    SIDE_BRANCH = "side_branch"
    """It is kept, but another branch has more work."""
    REORGANISED = "reorganised"
    """Its branch now has the most work and has become the chain."""
    ALREADY_KNOWN = "already_known"
    """It was here before."""


@dataclass(frozen=True, slots=True)
class ConfirmedTransaction:
    """A transaction of the chain and where it is.

    Attributes:
        transaction: The transaction.
        receipt: Its outcome.
        block: The block that contains it.
        position: Its position in the block.
        confirmations: Blocks that would have to be redone to erase it, counting
            its own. The more there are, the safer the payment.
    """

    transaction: Transaction
    receipt: Receipt
    block: Block
    position: int
    confirmations: int


@dataclass(frozen=True, slots=True)
class InclusionProof:
    """Evidence that a transaction is in a block, without the rest of the block.

    A phone wallet can keep only the headers and ask any node, trusted or not, for
    one of these. See :func:`~blockchain_demo.merkle.verify_merkle_proof`.
    """

    transaction_hash: str
    header: BlockHeader
    steps: tuple[ProofStep, ...]


class Blockchain:
    """A ledger that follows the rules of a :class:`ChainConfig`.

    All public methods can be called from several threads.

    Args:
        config: Rules of the network. The defaults suit a local demonstration.
        store: Where to keep the blocks. Without it, they only live in memory.
            Blocks that are already there are validated again and loaded.
        clock: Source of the current time in milliseconds. Tests and simulations
            replace it.
    """

    def __init__(
        self,
        config: ChainConfig | None = None,
        *,
        store: BlockStore | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.config = config or ChainConfig()
        self.chain_id = self.config.chain_id
        self.validator = Validator(self.config)
        self.mempool = Mempool(self.chain_id)
        self._clock = clock
        self._lock = threading.RLock()
        self._store: BlockStore | None = None
        genesis = self.validator.genesis
        self._nodes: dict[str, BlockNode] = {genesis.block.hash: genesis}
        self._main: list[BlockNode] = [genesis]
        self._side: dict[str, BlockNode] = {}
        self._final_height = 0
        self._locations: dict[str, tuple[int, int]] = {}
        if store is not None:
            self._load(store)

    # -- reading -----------------------------------------------------------------------

    @property
    def chain(self) -> list[Block]:
        """All the blocks, from the genesis block to the tip."""
        with self._lock:
            return [node.block for node in self._main]

    @property
    def height(self) -> int:
        """Height of the tip."""
        # Even this needs the lock: during a reorganisation the chain is cut short
        # for a moment, before the blocks of the new branch are appended.
        with self._lock:
            return self._main[-1].height

    @property
    def tip(self) -> Block:
        """The most recent block."""
        with self._lock:
            return self._main[-1].block

    @property
    def tip_node(self) -> BlockNode:
        """The tip together with its height, accumulated work and resulting state.

        Asking for them one by one could mix two moments. Do not change the state.
        """
        with self._lock:
            return self._main[-1]

    def last_block(self) -> Block:
        """Return the most recent block."""
        return self.tip

    @property
    def genesis(self) -> Block:
        """The first block."""
        return self.validator.genesis.block

    @property
    def total_work(self) -> int:
        """Accumulated weight of the chain. The chain with the most work wins."""
        with self._lock:
            return self._main[-1].total_work

    @property
    def state(self) -> State:
        """A copy of the ledger at the tip."""
        with self._lock:
            return self._tip_state().copy()

    def block_at(self, height: int) -> Block | None:
        """Return the block of the chain at a height, if there is one."""
        with self._lock:
            return self._main[height].block if 0 <= height < len(self._main) else None

    def blocks(self, start: int, limit: int) -> list[Block]:
        """Return up to ``limit`` consecutive blocks from height ``start``."""
        with self._lock:
            return [node.block for node in self._main[max(start, 0) : max(start, 0) + limit]]

    def get_block(self, block_hash: str) -> Block | None:
        """Return a known block by its hash, even if it is on a side branch."""
        with self._lock:
            node = self._nodes.get(block_hash)
            return node.block if node else None

    def receipts(self, block_hash: str) -> tuple[Receipt, ...]:
        """Return the outcomes of the transactions of a known block."""
        with self._lock:
            node = self._nodes.get(block_hash)
            return node.receipts if node else ()

    def is_on_chain(self, block: Block) -> bool:
        """Tell whether a block belongs to the chain and not to a side branch."""
        return self.block_at(block.height) == block

    def side_blocks(self) -> list[Block]:
        """Return the valid blocks that lost against another branch."""
        with self._lock:
            return [node.block for node in self._side.values()]

    def account(self, address: str) -> Account:
        """Return balance, sequence number and stake of an address."""
        with self._lock:
            return self._tip_state().account(address)

    def balance_of(self, address: str) -> int:
        """Return the coins that an address can spend."""
        return self.account(address).balance

    def next_sequence(self, address: str) -> int:
        """Return the sequence number for a new transaction, after the pending ones."""
        with self._lock:
            return self.mempool.next_sequence(address, self._tip_state())

    def pending_transactions(self) -> list[Transaction]:
        """Return the transactions that wait for a block, in the order of the miners.

        Those that wait for a missing sequence number come last.
        """
        with self._lock:
            ready = list(self.mempool.select(self._tip_state()))
            everything = list(self.mempool)
        hashes = {transaction.hash for transaction in ready}
        return [*ready, *(item for item in everything if item.hash not in hashes)]

    def find_transaction(self, transaction_hash: str) -> ConfirmedTransaction | None:
        """Return a transaction of the chain, or ``None`` if it has no confirmation."""
        with self._lock:
            location = self._locations.get(transaction_hash)
            return None if location is None else self._confirmed(*location)

    def history(self, address: str) -> list[ConfirmedTransaction]:
        """Return the transactions that name an address, the most recent first."""
        with self._lock:
            return [
                self._confirmed(node.height, position)
                for node in reversed(self._main)
                for position in reversed(range(len(node.block.transactions)))
                if address
                in (
                    node.block.transactions[position].sender,
                    node.block.transactions[position].recipient,
                    node.receipts[position].contract,
                )
            ]

    def _confirmed(self, height: int, position: int) -> ConfirmedTransaction:
        node = self._main[height]
        return ConfirmedTransaction(
            transaction=node.block.transactions[position],
            receipt=node.receipts[position],
            block=node.block,
            position=position,
            confirmations=self.height - height + 1,
        )

    def prove_transaction(self, transaction_hash: str) -> InclusionProof | None:
        """Build a compact proof that a transaction is in the chain."""
        with self._lock:
            location = self._locations.get(transaction_hash)
            if location is None:
                return None
            height, position = location
            block = self._main[height].block
            leaves = [transaction.hash for transaction in block.transactions]
            return InclusionProof(
                transaction_hash, block.header, tuple(merkle_proof(leaves, position))
            )

    def contracts(self) -> list[Contract]:
        """Return the deployed contracts."""
        with self._lock:
            return list(self._tip_state().contracts())

    def contract(self, address: str) -> Contract:
        """Return a deployed contract.

        Raises:
            ContractError: If there is none at that address.
        """
        with self._lock:
            return self._tip_state().contract(address)

    def dry_run(
        self,
        address: str,
        *args: Value,
        caller: str | None = None,
        amount: int = 0,
        trace: Trace | None = None,
    ) -> ExecutionResult:
        """Run a contract to read something from it, or to see what a call would do.

        It costs nothing and changes nothing.

        Args:
            address: The contract.
            args: Arguments of the call. The first one is usually a method name.
            caller: Address that would make the call. By default, the contract.
            amount: Coins that would be sent along.
            trace: Called before every instruction, to watch the machine at work.

        Raises:
            ContractError: If there is no contract at that address.
            SerializationError: If the arguments are not acceptable.
            InvalidTransactionError: If the caller does not have ``amount`` coins.
        """
        checked = check_call_args(args)
        require_int(amount, "amount")
        with self._lock:
            state, context = self._tip_state(), self._next_context()
        # The state of a connected block never changes, so there is no need to hold
        # the lock while the contract runs.
        return state.dry_run(
            address,
            checked,
            caller=caller or address,
            amount=amount,
            context=context,
            trace=trace,
        )

    def validate(self) -> ValidationReport:
        """Audit the whole chain again, from the genesis block."""
        return self.validator.audit(self.chain)

    def is_chain_valid(self) -> bool:
        """Tell whether every block of the chain follows the rules."""
        return self.validate().is_valid

    # -- transactions ------------------------------------------------------------------

    def add_transaction(self, transaction: Transaction) -> bool:
        """Accept a transaction into the mempool.

        Returns:
            ``False`` if it was already pending.

        Raises:
            InvalidTransactionError: If it could not be executed.
        """
        with self._lock:
            if transaction.hash in self.mempool:
                return False
            self.mempool.check(transaction, self._tip_state())
        # Verifying the signature is slow. It happens after the cheap checks, so junk
        # costs little, and without the lock, so the rest of the node can go on. The
        # result is remembered for the second check inside ``Mempool.add``.
        transaction.check()
        with self._lock:
            state = self._tip_state()
            if transaction.sequence == state.account(str(transaction.sender)).sequence:
                # It is next in line, so it can be tried for real. This comes before
                # it enters the pool, where it could push out somebody else's.
                state.copy().apply(transaction, self._next_context())
            return self.mempool.add(transaction, state)

    # -- producing blocks --------------------------------------------------------------

    def create_block_template(
        self,
        proposer: str,
        *,
        public_key: str = "",
        message: str = "",
        timestamp: int | None = None,
    ) -> Block:
        """Prepare the next block, complete except for its seal.

        The most profitable transactions of the mempool are executed one by one
        until the block is full. Those that fail are dropped from the mempool.

        Raises:
            InvalidBlockError: If the proposer is not a valid address or the message
                is too long.
        """
        with self._lock:
            parent = self._main[-1]
            when = (
                max(self._clock(), parent.block.timestamp + 1) if timestamp is None else timestamp
            )
            context = self.validator.context(parent.height + 1, when)
            draft = BlockHeader(
                height=context.height,
                previous_hash=parent.block.hash,
                timestamp=when,
                merkle_root=ZERO_HASH,
                state_root=ZERO_HASH,
                difficulty=self.validator.consensus.expected_difficulty(parent),
                proposer=proposer,
                message=message,
                public_key=public_key,
            )
            self.validator.check_header(draft)
            state = self._tip_state().copy()
            chosen = self._select_transactions(state, context)
            coinbase = self.validator.coinbase(draft, chosen)
            state.credit(proposer, coinbase.amount)
            transactions = (coinbase, *chosen)
            header = replace(
                draft, merkle_root=transactions_root(transactions), state_root=state.root()
            )
            return Block(header, transactions)

    def mine_block(
        self,
        miner: str,
        *,
        message: str = "",
        workers: int = 1,
        stop: threading.Event | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Block | None:
        """Mine the next block with Proof of Work and add it to the chain.

        The lock is not held during the search, so the ledger stays usable.

        Args:
            miner: Address that receives the reward and the fees.
            message: Short text to leave in the block for posterity.
            workers: Processes that search at the same time.
            stop: Set it from another thread to abandon the search. Several workers
                do not look at it.
            on_progress: Called regularly during a search with a single worker.

        Returns:
            The block, or ``None`` if the search was stopped.

        Raises:
            MiningError: If the chain does not use Proof of Work.
            InvalidBlockError: If ``miner`` is not a valid address, or the block was
                rejected in the end.
        """
        if self.config.is_proof_of_stake:
            raise MiningError("this chain uses Proof of Stake, blocks are forged by validators")
        template = self.create_block_template(miner, message=message)
        seal_hash, difficulty = template.header.seal_hash, template.difficulty
        if workers > 1:
            result = search_parallel(seal_hash, difficulty, workers=workers)
        else:
            found = search(seal_hash, difficulty, stop=stop, on_progress=on_progress)
            if found is None:
                return None
            result = found
        block = template.with_seal(nonce=result.nonce)
        self.add_block(block)
        logger.debug(
            "Mined block %d with nonce %d after %d attempts in %.2f s",
            block.height,
            block.nonce,
            result.attempts,
            result.seconds,
        )
        return block

    def forge_block(self, wallets: Iterable[Wallet], *, message: str = "") -> Block | None:
        """Produce the next Proof of Stake block if it is the turn of one of the wallets.

        Returns:
            The block, or ``None`` if the current slot belongs to somebody else.

        Raises:
            MiningError: If the chain does not use Proof of Stake.
        """
        consensus = self.validator.consensus
        if not isinstance(consensus, ProofOfStake):
            raise MiningError("this chain uses Proof of Work, blocks have to be mined")
        by_address = {wallet.address: wallet for wallet in wallets}
        with self._lock:
            turn = consensus.next_turn(self._main[-1], by_address, self._clock())
            if turn is None:
                return None
            wallet, timestamp = by_address[turn[0]], turn[1]
            template = self.create_block_template(
                wallet.address, public_key=wallet.public_key, message=message, timestamp=timestamp
            )
            block = consensus.sign_block(template, wallet.private_key)
            self.add_block(block)
            return block

    def _select_transactions(self, state: State, context: BlockContext) -> list[Transaction]:
        chosen: list[Transaction] = []
        failed: list[Transaction] = []
        blocked: set[str | None] = set()
        size = gas = 0
        for transaction in self.mempool.select(self._tip_state()):
            if len(chosen) == self.config.max_block_transactions:
                break
            if transaction.sender in blocked:
                continue
            if (
                size + transaction.size > MAX_BLOCK_SIZE - _COINBASE_ROOM
                or gas + transaction.gas_limit > MAX_BLOCK_GAS
            ):
                blocked.add(transaction.sender)
                continue
            try:
                state.apply(transaction, context)
            except InvalidTransactionError as error:
                logger.info("Dropping transaction %s: %s", transaction.hash[:12], error)
                blocked.add(transaction.sender)
                failed.append(transaction)
                continue
            chosen.append(transaction)
            size += transaction.size
            gas += transaction.gas_limit
        self.mempool.discard(failed)
        return chosen

    # -- accepting blocks --------------------------------------------------------------

    def add_block(self, block: Block) -> AddBlockResult:
        """Validate a block and attach it to the block that it extends.

        Raises:
            UnknownParentError: If the block before it is not known. The caller
                should fetch the missing blocks first.
            InvalidBlockError: If the block breaks a rule.
        """
        return self._connect(block, self._clock())

    def _connect(self, block: Block, now: int | None) -> AddBlockResult:
        with self._lock:
            if block.hash in self._nodes:
                return AddBlockResult.ALREADY_KNOWN
            parent = self._nodes.get(block.previous_hash)
            if parent is None:
                raise UnknownParentError(f"block {block.previous_hash[:12]} is not known")
            if parent.state is None:
                raise InvalidBlockError(
                    "too_deep", f"the chain cannot be changed {MAX_REORG_DEPTH} blocks back"
                )
            node = self.validator.connect(block, parent, now)
            if self._store is not None:
                self._store.append(block)
            self._nodes[block.hash] = node
            if parent is self._main[-1]:
                self._append(node)
                result = AddBlockResult.EXTENDED
            elif node.total_work > self.total_work:
                self._reorganise(node)
                result = AddBlockResult.REORGANISED
            else:
                # On a tie, the first block seen stays. The next one will decide.
                self._side[block.hash] = node
                return AddBlockResult.SIDE_BRANCH
            self.mempool.refresh(self._tip_state())
            self._finalise()
            return result

    def _append(self, node: BlockNode) -> None:
        self._main.append(node)
        for position, transaction in enumerate(node.block.transactions):
            self._locations[transaction.hash] = (node.height, position)
        self.mempool.discard(node.block.transactions)

    def _reorganise(self, node: BlockNode) -> None:
        """Switch to the branch that ends in ``node``."""
        pending = list(self.mempool)
        self.mempool.discard(pending)
        branch = list(takewhile(lambda item: not self._is_main(item), node.ancestors()))
        fork_height = branch[-1].height - 1
        abandoned = self._main[fork_height + 1 :]
        del self._main[fork_height + 1 :]
        for old in abandoned:
            self._side[old.block.hash] = old
            for transaction in old.block.transactions:
                del self._locations[transaction.hash]
        for new in reversed(branch):
            self._side.pop(new.block.hash, None)
            self._append(new)
        # Payments of the abandoned blocks are not lost, they wait for a new block. They
        # go back first, because the pending ones of the same senders come after them.
        undone = [item for old in abandoned for item in old.block.transactions[1:]]
        for transaction in (*undone, *pending):
            if transaction.hash not in self._locations:
                self._restore(transaction)
        logger.info(
            "Chain reorganised at height %d: %d blocks replaced by %d",
            fork_height,
            len(abandoned),
            len(branch),
        )

    def _restore(self, transaction: Transaction) -> None:
        try:
            self.mempool.add(transaction, self._tip_state())
        except InvalidTransactionError as error:
            logger.info("Transaction %s is no longer valid: %s", transaction.hash[:12], error)

    def _is_main(self, node: BlockNode) -> bool:
        return node.height < len(self._main) and self._main[node.height] is node

    def _finalise(self) -> None:
        """Forget what is only needed to switch to branches that are too old."""
        final_height = self.height - MAX_REORG_DEPTH
        if final_height <= self._final_height:
            return
        for node in self._main[self._final_height : final_height]:
            node.state = None
        self._final_height = final_height
        stale: set[BlockNode] = set()
        for node in sorted(self._side.values(), key=lambda item: item.height):
            if node.height <= final_height or node.parent in stale:
                stale.add(node)
                del self._side[node.block.hash]
                del self._nodes[node.block.hash]

    def _tip_state(self) -> State:
        state = self._main[-1].state
        if state is None:  # pragma: no cover - only states far below the tip are dropped
            raise RuntimeError("the state of the tip is missing")
        return state

    def _next_context(self) -> BlockContext:
        return self.validator.context(self.height + 1, self._clock())

    # -- synchronisation ---------------------------------------------------------------

    def locator(self) -> list[str]:
        """Return hashes that let another node find where our chains split.

        They are dense near the tip and get sparser towards the genesis block, so
        a few dozen describe a chain of any length.
        """
        with self._lock:
            hashes = []
            height, step = self.height, 1
            while height > 0:
                hashes.append(self._main[height].block.hash)
                if len(hashes) >= 10:
                    step *= 2
                height -= step
            hashes.append(self.genesis.hash)
            return hashes

    def common_height(self, locator: Iterable[str]) -> int | None:
        """Return the height of the first locator hash that is on our chain."""
        with self._lock:
            for block_hash in locator:
                node = self._nodes.get(block_hash)
                if node is not None and self._is_main(node):
                    return node.height
            return None

    # -- persistence -------------------------------------------------------------------

    def _load(self, store: BlockStore) -> None:
        for number, block in enumerate(store.load(self.config), start=1):
            try:
                # The clock check is for new blocks. These were accepted in their day.
                self._connect(block, now=None)
            except InvalidBlockError as error:
                raise StorageError(
                    f"{store.path} is damaged: block {number} is not valid ({error})"
                ) from error
        self._store = store
