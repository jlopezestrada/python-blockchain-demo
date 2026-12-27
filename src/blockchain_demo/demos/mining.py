"""Mining with a view: the same search as ``Blockchain.mine_block``, step by step.

With ``--verbose`` it shows the attempts next to the target that they have to meet.
Without it, a search that takes long shows a line that says how it is going. All of
it goes to the standard error output, so that it never mixes with the ledger.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.consensus import meets_difficulty
from blockchain_demo.demos.console import duration, plural, short_hash
from blockchain_demo.mining import BATCH_SIZE, MiningProgress, scan, search

logger = logging.getLogger(__name__)

FIRST_ATTEMPTS = 5
"""Attempts that are shown one by one before the summary lines."""
SLOW_DIFFICULTY = 5
"""Leading zeros from which it is worth saying how long it will take."""


def mine(chain: Blockchain, miner: str, publish: Callable[[Block], object] | None = None) -> Block:
    """Mine the next block for an address and add it to the chain.

    ``chain.mine_block(miner)`` does the same in one step.

    Args:
        chain: The chain to extend.
        miner: Address that receives the reward and the fees.
        publish: Where to hand in the block, such as ``node.submit_block``. By default,
            it is only added to the chain.
    """
    # 1. Choose the transactions and write the header. Only the nonce is missing.
    template = chain.create_block_template(miner)
    # 2. Try nonces from 0 on, until the hash of the block is small enough.
    watch = MiningWatch(template)
    try:
        result = search(template.header.seal_hash, template.difficulty, on_progress=watch)
    finally:
        watch.close()
    assert result is not None  # it only gives up when it is told to stop
    block = template.with_seal(nonce=result.nonce)
    # 3. Hand it in. The chain checks everything again before it accepts the block.
    (publish or chain.add_block)(block)
    return block


class MiningWatch:
    """Reports a search while it is going on."""

    def __init__(self, template: Block) -> None:
        self._template = template
        self._verbose = logger.isEnabledFor(logging.DEBUG)
        # Twenty lines per block or so, whatever the difficulty.
        self._interval = max(1, template.difficulty // 20 // BATCH_SIZE) * BATCH_SIZE
        self._next_report = self._interval
        self._last_line_at = time.monotonic()
        self._line_length = 0
        if self._verbose:
            self._show_first_attempts()

    def __call__(self, progress: MiningProgress) -> None:
        """Receive the progress of the search after every batch of attempts."""
        if self._verbose:
            if progress.found and progress.nonce >= FIRST_ATTEMPTS:
                self._show_attempt(progress.nonce)
            elif progress.attempts >= self._next_report and not progress.found:
                self._show_attempt(progress.nonce)
                self._next_report += self._interval
        elif not progress.found and time.monotonic() - self._last_line_at >= 1:
            self._last_line_at = time.monotonic()
            self._replace_line(
                f"  mining block {self._template.height}: {progress.attempts:,} hashes so far,"
                f" {progress.hash_rate:,.0f} per second"
            )

    def close(self) -> None:
        """Remove the progress line, if there is one."""
        if self._line_length:
            self._replace_line("")

    def _show_first_attempts(self) -> None:
        target = (2**256 - 1) // self._template.difficulty
        logger.debug(
            "Mining block %d. The hash must not be above the target:", self._template.height
        )
        logger.debug("  %-15s %s", "target", short_hash(f"{target:064x}", 32))
        for nonce in range(FIRST_ATTEMPTS):
            if self._show_attempt(nonce):
                break

    def _show_attempt(self, nonce: int) -> bool:
        block_hash = self._template.with_seal(nonce=nonce).hash
        found = meets_difficulty(block_hash, self._template.difficulty)
        verdict = f"found after {plural(nonce + 1, 'attempt')}" if found else "too high"
        logger.debug("  %-15s %s %s", f"nonce {nonce:,}", short_hash(block_hash, 32), verdict)
        return found

    def _replace_line(self, text: str) -> None:
        if not sys.stderr.isatty():
            return
        blank = " " * self._line_length
        print(f"\r{blank}\r{text}", end="", file=sys.stderr, flush=True)
        self._line_length = len(text)


def measure_hash_rate(seconds: float = 0.1) -> float:
    """Return how many hashes per second this computer can try, with one process."""
    attempts = 0
    started = time.perf_counter()
    while (elapsed := time.perf_counter() - started) < seconds:
        # Nobody will ever meet the highest difficulty, so the scan never ends early.
        scan(b"\0" * 32, 2**256 - 1, attempts, BATCH_SIZE)
        attempts += BATCH_SIZE
    return attempts / elapsed


def explain_difficulty(leading_zeros: int) -> str:
    """Return the difficulty in both forms, zeros and work."""
    zeros = plural(leading_zeros, "leading zero")
    return f"{zeros} = {plural(16**leading_zeros, 'expected hash')}"


def announce_difficulty(leading_zeros: int) -> None:
    """Say how long a block will take, when it is long enough to wonder."""
    if leading_zeros < SLOW_DIFFICULTY:
        return
    rate = measure_hash_rate()
    average = duration(16**leading_zeros / rate)
    print(
        f"{explain_difficulty(leading_zeros)} per block.\n"
        f"This computer tries about {rate:,.0f} per second: {average} per block on average.\n"
        "It is a lottery, so one block in twenty takes three times longer.\n",
        file=sys.stderr,
    )
