"""The Proof of Work search.

Mining is guessing: change the nonce, hash, compare, repeat. There is no smarter
way, and that is the point. Attempts are independent of each other, so the search
can be split among several processes and nobody is ever "almost there".
"""

from __future__ import annotations

import hashlib
import multiprocessing
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass

from blockchain_demo.utils import MAX_INT

BATCH_SIZE = 20_000
"""Attempts between two looks at the clock and the stop signal."""
_PARALLEL_CHUNK = 500_000


@dataclass(frozen=True, slots=True)
class MiningProgress:
    """How a search is going, or how it ended.

    Attributes:
        nonce: Last nonce tried; the winning one when ``found``.
        attempts: Hashes computed so far.
        seconds: Time spent.
        found: Whether the nonce solves the block.
    """

    nonce: int
    attempts: int
    seconds: float
    found: bool

    @property
    def hash_rate(self) -> float:
        """Hashes per second."""
        return self.attempts / self.seconds if self.seconds > 0 else 0.0


ProgressCallback = Callable[[MiningProgress], None]


def scan(seal_hash: bytes, difficulty: int, start: int, count: int) -> int | None:
    """Try ``count`` consecutive nonces and return the first that works, if any."""
    # Comparing bytes of equal length is the same as comparing the numbers, and
    # saves converting every hash to an integer.
    highest = ((2**256 - 1) // difficulty).to_bytes(32, "big")
    prefix = hashlib.sha256(seal_hash)
    for nonce in range(start, start + count):
        attempt = prefix.copy()
        attempt.update(nonce.to_bytes(8, "big"))
        if attempt.digest() <= highest:
            return nonce
    return None


def search(
    seal_hash: bytes,
    difficulty: int,
    *,
    start: int = 0,
    stop: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
) -> MiningProgress | None:
    """Look for a nonce that makes a block valid.

    Args:
        seal_hash: The part of the block hash that does not change.
        difficulty: Average number of attempts needed.
        start: First nonce to try. Miners that work for the same address should
            start at different places, or they would all repeat the same work.
        stop: Set it from another thread to abandon the search, for instance
            because somebody else found the block first.
        on_progress: Called after every batch of attempts.

    Returns:
        The result, or ``None`` if the search was stopped.
    """
    started = time.perf_counter()
    nonce = start
    while nonce <= MAX_INT:
        if stop is not None and stop.is_set():
            return None
        count = min(BATCH_SIZE, MAX_INT - nonce + 1)
        winner = scan(seal_hash, difficulty, nonce, count)
        last = nonce + count - 1 if winner is None else winner
        progress = MiningProgress(
            last, last - start + 1, time.perf_counter() - started, winner is not None
        )
        if on_progress is not None:
            on_progress(progress)
        if progress.found:
            return progress
        nonce += count
    return None


def search_parallel(
    seal_hash: bytes,
    difficulty: int,
    *,
    workers: int,
    start: int = 0,
    chunk: int = _PARALLEL_CHUNK,
) -> MiningProgress:
    """Do the same search with several processes at once.

    Processes, not threads, because Python threads take turns on a single core for
    this kind of work. Starting them takes a moment, so this only pays off when
    the difficulty is high.
    """
    started = time.perf_counter()
    context = multiprocessing.get_context("spawn")
    attempts = 0
    next_start = start
    with ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
        pending: dict[Future[int | None], int] = {}
        while True:
            while len(pending) < workers + 1:
                future = pool.submit(scan, seal_hash, difficulty, next_start, chunk)
                pending[future] = next_start
                next_start += chunk
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                chunk_start = pending.pop(future)
                winner = future.result()
                attempts += chunk if winner is None else winner - chunk_start + 1
                if winner is not None:
                    pool.shutdown(wait=False, cancel_futures=True)
                    return MiningProgress(winner, attempts, time.perf_counter() - started, True)
