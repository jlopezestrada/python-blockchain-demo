"""The memory pool: valid transactions that wait for a block.

Every node keeps its own pool. Space in a block is limited, so miners pick the
transactions that pay the highest fees first.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Iterator
from itertools import count

from blockchain_demo.errors import InvalidTransactionError
from blockchain_demo.state import State
from blockchain_demo.transaction import Transaction, TransactionType

MAX_POOL_SIZE = 5_000
MAX_PENDING_PER_SENDER = 50


class Mempool:
    """Pending transactions, grouped by sender and ordered by sequence.

    The pool does no locking of its own. :class:`~blockchain_demo.blockchain.Blockchain`
    only touches it while holding its lock.
    """

    def __init__(self, chain_id: str, max_size: int = MAX_POOL_SIZE) -> None:
        self.chain_id = chain_id
        self.max_size = max_size
        self._by_hash: dict[str, Transaction] = {}
        self._by_sender: dict[str, dict[int, Transaction]] = {}
        # Order of arrival, to break ties between equal fees fairly.
        self._arrival: dict[str, int] = {}
        self._counter = count()

    def __len__(self) -> int:
        return len(self._by_hash)

    def __contains__(self, transaction_hash: object) -> bool:
        return transaction_hash in self._by_hash

    def __iter__(self) -> Iterator[Transaction]:
        """Iterate in order of arrival."""
        return iter(list(self._by_hash.values()))

    def get(self, transaction_hash: str) -> Transaction | None:
        """Return a pending transaction, if it is here."""
        return self._by_hash.get(transaction_hash)

    def next_sequence(self, sender: str, state: State) -> int:
        """Return the first sequence of a sender that no transaction uses yet."""
        sequence = state.account(sender).sequence
        queue = self._by_sender.get(sender, {})
        while sequence in queue:
            sequence += 1
        return sequence

    def add(self, transaction: Transaction, state: State) -> bool:
        """Accept a transaction if it could be executed after those already pending.

        Args:
            transaction: The candidate.
            state: The state at the tip of the chain.

        Returns:
            ``False`` if the transaction was already in the pool.

        Raises:
            InvalidTransactionError: If the transaction is not acceptable.
        """
        if transaction.hash in self._by_hash:
            return False
        self.check(transaction, state)
        transaction.check()
        replaced = self._by_sender.get(str(transaction.sender), {}).get(transaction.sequence)
        if replaced is not None:
            self._remove(replaced)
        elif len(self._by_hash) >= self.max_size:
            self._make_room(transaction)
        self._insert(transaction)
        return True

    def check(self, transaction: Transaction, state: State) -> None:
        """Apply the rules that are cheap to check, so not the signature.

        Raises:
            InvalidTransactionError: If the transaction is not acceptable.
        """
        if transaction.is_coinbase or transaction.sender is None:
            raise InvalidTransactionError("only the producer of a block can create coins")
        transaction.check_fields()
        if transaction.chain_id != self.chain_id:
            raise InvalidTransactionError(
                f"the transaction is for chain {transaction.chain_id!r}, not {self.chain_id!r}"
            )
        if transaction.fee < transaction.minimum_fee:
            raise InvalidTransactionError(
                f"this {transaction.type} needs a fee of at least {transaction.minimum_fee}"
            )
        account = state.account(str(transaction.sender))
        queue = self._by_sender.get(str(transaction.sender), {})
        if transaction.sequence < account.sequence:
            raise InvalidTransactionError(
                f"sequence number {transaction.sequence} was already used,"
                f" the next one is {account.sequence}"
            )
        if transaction.sequence >= account.sequence + MAX_PENDING_PER_SENDER:
            raise InvalidTransactionError(
                f"sequence number {transaction.sequence} is too far ahead of {account.sequence}"
            )
        replaced = queue.get(transaction.sequence)
        if replaced is not None and transaction.fee <= replaced.fee:
            raise InvalidTransactionError(
                f"sequence number {transaction.sequence} is taken by a pending transaction;"
                f" offer a fee above {replaced.fee} to replace it"
            )
        others = [
            pending for sequence, pending in queue.items() if sequence != transaction.sequence
        ]
        committed = sum(pending.cost for pending in others)
        if committed + transaction.cost > account.balance:
            raise InvalidTransactionError(
                f"the sender has {account.balance} coins, {committed} of them committed to"
                f" pending transactions, and needs {transaction.cost}"
            )
        if transaction.type is TransactionType.UNSTAKE:
            # It costs nothing but its fee, so without this check anybody could fill
            # the pool for free with withdrawals of coins that were never staked.
            staked = account.stake + sum(
                pending.amount for pending in others if pending.type is TransactionType.STAKE
            )
            if transaction.amount > staked:
                raise InvalidTransactionError(
                    f"the sender has {staked} coins staked, not {transaction.amount}"
                )

    def _make_room(self, transaction: Transaction) -> None:
        """Drop the least attractive transaction, if the new one pays more."""
        # Only the last transaction of each sender can go without leaving a gap
        # that would block the ones after it.
        last_ones = [
            queue[max(queue)]
            for sender, queue in self._by_sender.items()
            if sender != transaction.sender
        ]
        worst = min(last_ones, key=lambda item: (item.fee, -self._arrival[item.hash]), default=None)
        if worst is None or worst.fee >= transaction.fee:
            raise InvalidTransactionError("the pool is full and the fee is too low to get in")
        self._remove(worst)

    def select(self, state: State) -> Iterator[Transaction]:
        """Yield transactions in the order in which a miner wants to include them.

        The highest fee goes first, but never before earlier transactions of the
        same sender, because sequence numbers have to be consecutive.
        """
        heap: list[tuple[int, int, Transaction]] = []

        def push(sender: str, sequence: int) -> None:
            transaction = self._by_sender[sender].get(sequence)
            if transaction is not None:
                entry = (-transaction.fee, self._arrival[transaction.hash], transaction)
                heapq.heappush(heap, entry)

        for sender in self._by_sender:
            push(sender, state.account(sender).sequence)
        while heap:
            _, _, transaction = heapq.heappop(heap)
            yield transaction
            push(str(transaction.sender), transaction.sequence + 1)

    def discard(self, transactions: Iterable[Transaction]) -> None:
        """Forget transactions, for instance because they are now in a block."""
        for transaction in transactions:
            if transaction.hash in self._by_hash:
                self._remove(transaction)

    def refresh(self, state: State) -> None:
        """Drop what can no longer be executed after the chain has changed."""
        for sender, queue in list(self._by_sender.items()):
            account = state.account(sender)
            available = account.balance
            for sequence in sorted(queue):
                transaction = queue[sequence]
                if sequence < account.sequence or transaction.cost > available:
                    self._remove(transaction)
                else:
                    available -= transaction.cost

    def _insert(self, transaction: Transaction) -> None:
        self._by_hash[transaction.hash] = transaction
        self._by_sender.setdefault(str(transaction.sender), {})[transaction.sequence] = transaction
        self._arrival[transaction.hash] = next(self._counter)

    def _remove(self, transaction: Transaction) -> None:
        sender = str(transaction.sender)
        del self._by_hash[transaction.hash]
        del self._arrival[transaction.hash]
        del self._by_sender[sender][transaction.sequence]
        if not self._by_sender[sender]:
            del self._by_sender[sender]
