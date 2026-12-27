"""Producing blocks in the background, while the node keeps answering.

A miner has to notice when somebody else finds the next block: whatever it is doing
then builds on a block that is no longer the last one, and would lose against the
branch that the others already follow. So a search is abandoned as soon as the tip
of the chain changes.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.crypto import is_contract_address, is_valid_address
from blockchain_demo.errors import BlockchainError, MiningError
from blockchain_demo.mining import MiningProgress, ProgressCallback
from blockchain_demo.wallet import Wallet

logger = logging.getLogger(__name__)

FORGE_INTERVAL = 0.2
"""Seconds between two looks at the clock to see whose turn it is to forge."""
ERROR_PAUSE = 1.0
"""Seconds to wait after a problem, which would otherwise repeat at full speed."""


@dataclass(frozen=True, slots=True)
class ProductionStatus:
    """How the production of blocks is going.

    Attributes:
        active: Whether blocks are produced automatically.
        miner: Who gets the reward of the current search, or of the last one.
        height: Height of the block of that search.
        attempts: Hashes that it has computed so far.
        hash_rate: Hashes per second.
    """

    active: bool = False
    miner: str | None = None
    height: int | None = None
    attempts: int = 0
    hash_rate: int = 0


class Producer:
    """Makes blocks for one node: on request, or continuously in a thread.

    Args:
        chain: The chain to extend.
        wallets: Validators whose keys are here. Only used with Proof of Stake.
        on_block: Called with every new block, to tell others about it.
    """

    def __init__(
        self,
        chain: Blockchain,
        wallets: Mapping[str, Wallet],
        on_block: Callable[[Block], None],
    ) -> None:
        self._chain = chain
        self._wallets = wallets
        self._on_block = on_block
        self._closed = threading.Event()
        # Two searches of the same node would only compete with each other.
        self._turn = threading.Lock()
        self._control = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = ProductionStatus()

    @property
    def active(self) -> bool:
        """Whether blocks are produced automatically."""
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stop.is_set()

    def status(self) -> ProductionStatus:
        """Return how the current or the last search is going."""
        last = self._status
        return ProductionStatus(self.active, last.miner, last.height, last.attempts, last.hash_rate)

    def mine_once(self, miner: str, on_progress: ProgressCallback | None = None) -> Block | None:
        """Mine one block, after a search that may already be running.

        Returns:
            The block, or ``None`` if somebody else was faster or the node stopped.

        Raises:
            BlockchainError: If the chain does not accept blocks of this miner.
        """
        return self._mine(miner, self._closed, on_progress)

    def start(self, miner: str | None = None, *, pause: float = 0.0) -> None:
        """Produce blocks in the background until :meth:`stop` is called.

        Args:
            miner: Address that receives the rewards. Proof of Stake ignores it: the
                reward goes to the validator whose turn it is.
            pause: Seconds to rest after each mined block.

        Raises:
            MiningError: If blocks cannot be produced like this.
        """
        if self._chain.config.is_proof_of_stake:
            if not self._wallets:
                raise MiningError("forging blocks needs the wallet of a validator")
            miner = None
        elif not is_valid_address(miner) or is_contract_address(miner):
            raise MiningError("mining needs the address of an account for the rewards")
        self.stop()
        with self._control:
            if self._closed.is_set():
                raise MiningError("the node was stopped")
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(miner, pause, self._stop), name="producer", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the automatic production and wait for its thread."""
        with self._control:
            self._stop.set()
            if self._thread is not None:
                self._thread.join()
                self._thread = None

    def close(self) -> None:
        """Stop for good, including the searches of :meth:`mine_once`."""
        self._closed.set()
        self.stop()

    def _run(self, miner: str | None, pause: float, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                if miner is None:
                    block = self._chain.forge_block(list(self._wallets.values()))
                    if block is not None:
                        self._on_block(block)
                    stop.wait(FORGE_INTERVAL)
                else:
                    self._mine(miner, stop, None)
                    stop.wait(pause)
            except BlockchainError as error:
                logger.warning("No block could be produced: %s", error)
                stop.wait(ERROR_PAUSE)

    def _mine(
        self, miner: str, cancelled: threading.Event, on_progress: ProgressCallback | None
    ) -> Block | None:
        with self._turn:
            if cancelled.is_set():
                return None
            abandon = threading.Event()
            tip = self._chain.tip
            self._status = ProductionStatus(miner=miner, height=tip.height + 1)

            def watch(progress: MiningProgress) -> None:
                self._status = ProductionStatus(
                    miner=miner,
                    height=tip.height + 1,
                    attempts=progress.attempts,
                    hash_rate=round(progress.hash_rate),
                )
                if cancelled.is_set() or self._chain.tip is not tip:
                    abandon.set()
                if on_progress is not None:
                    on_progress(progress)

            block = self._chain.mine_block(miner, stop=abandon, on_progress=watch)
        if block is not None:
            self._on_block(block)
        return block
