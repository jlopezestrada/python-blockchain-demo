"""The Proof of Work search: it finds what a naive search finds, and it can be stopped."""

import hashlib
import threading

import pytest

from blockchain_demo import mining
from blockchain_demo.consensus import meets_difficulty
from blockchain_demo.mining import MiningProgress, scan, search, search_parallel
from blockchain_demo.utils import MAX_INT, sha256

SEAL = sha256(b"a block without its seal")
IMPOSSIBLE = 2**255
"""One hash in 2**255 meets this difficulty. No test will ever find it."""


def block_hash(nonce, seal_hash=SEAL):
    """The hash of a block without a signature, as the block header defines it."""
    return hashlib.sha256(seal_hash + nonce.to_bytes(8, "big")).hexdigest()


def naive_search(difficulty, start=0):
    nonce = start
    while not meets_difficulty(block_hash(nonce), difficulty):
        nonce += 1
    return nonce


@pytest.fixture
def small_batches(monkeypatch):
    monkeypatch.setattr(mining, "BATCH_SIZE", 10)


def test_scan_returns_the_first_nonce_that_a_naive_search_would_find():
    for difficulty in (1, 2, 3, 16, 100, 256):
        for start in (0, 1_000):
            first = naive_search(difficulty, start)
            assert scan(SEAL, difficulty, start, 10_000) == first
            # The limits of the range: the winner is the last one, or just outside.
            assert scan(SEAL, difficulty, start, first - start + 1) == first
            assert scan(SEAL, difficulty, start, first - start) is None


def test_the_limit_is_the_same_as_in_the_validation():
    """The miner compares bytes and the validator compares numbers."""
    value = int(block_hash(0), 16)
    hardest = (2**256 - 1) // value  # the greatest difficulty that this hash meets
    assert meets_difficulty(block_hash(0), hardest)
    assert not meets_difficulty(block_hash(0), hardest + 1)
    assert scan(SEAL, hardest, 0, 1) == 0
    assert scan(SEAL, hardest + 1, 0, 1) is None


def test_search_reports_exactly_what_it_did(small_batches):
    winner = naive_search(256)
    assert winner > 20  # several batches
    result = search(SEAL, 256)
    assert (result.nonce, result.attempts, result.found) == (winner, winner + 1, True)
    assert result.seconds > 0
    assert result.hash_rate == result.attempts / result.seconds


def test_search_can_start_anywhere(small_batches):
    start = naive_search(256) + 1
    result = search(SEAL, 256, start=start)
    assert result.nonce == naive_search(256, start)
    assert result.attempts == result.nonce - start + 1


def test_progress_is_reported_after_every_batch(small_batches):
    winner = naive_search(256)
    calls = []
    result = search(SEAL, 256, on_progress=calls.append)
    batches = winner // 10
    assert [(call.nonce, call.attempts, call.found) for call in calls] == [
        *((10 * number + 9, 10 * number + 10, False) for number in range(batches)),
        (winner, winner + 1, True),
    ]
    assert calls[-1] == result
    assert [call.seconds for call in calls] == sorted(call.seconds for call in calls)


def test_a_search_that_is_stopped_returns_nothing(small_batches):
    stop = threading.Event()
    calls = []

    def third_time_lucky(progress):
        calls.append(progress)
        if len(calls) == 3:
            stop.set()

    assert search(SEAL, IMPOSSIBLE, stop=stop, on_progress=third_time_lucky) is None
    assert [call.attempts for call in calls] == [10, 20, 30]
    # A signal that was given before the search began counts as well.
    assert search(SEAL, 1, stop=stop, on_progress=calls.append) is None
    assert len(calls) == 3


def test_a_search_can_be_stopped_from_another_thread():
    stop, going = threading.Event(), threading.Event()
    results = []
    thread = threading.Thread(
        target=lambda: results.append(
            search(SEAL, IMPOSSIBLE, stop=stop, on_progress=lambda _: going.set())
        )
    )
    thread.start()
    assert going.wait(10)
    assert thread.is_alive()
    stop.set()
    thread.join(10)
    assert not thread.is_alive()
    assert results == [None]


def test_a_search_ends_with_the_last_nonce(small_batches):
    calls = []
    assert search(SEAL, IMPOSSIBLE, start=MAX_INT - 24, on_progress=calls.append) is None
    assert [call.nonce for call in calls] == [MAX_INT - 15, MAX_INT - 5, MAX_INT]
    assert calls[-1].attempts == 25


def test_the_hash_rate_of_an_instant():
    assert MiningProgress(nonce=5, attempts=6, seconds=2.0, found=True).hash_rate == 3.0
    assert MiningProgress(nonce=5, attempts=6, seconds=0.0, found=True).hash_rate == 0.0


def test_several_processes_find_a_valid_nonce():
    """Which one they find depends on who is faster, but it has to be a good one."""
    chunk = 50
    first = naive_search(256, start=7)
    assert first >= 7 + 3 * chunk  # so that some chunks end without a result
    result = search_parallel(SEAL, 256, workers=2, start=7, chunk=chunk)
    assert result.found
    assert result.nonce >= first
    assert meets_difficulty(block_hash(result.nonce), 256)
    # It is the first of its chunk. The other chunks that ended count in full.
    chunk_start = 7 + (result.nonce - 7) // chunk * chunk
    assert result.nonce == naive_search(256, chunk_start)
    in_other_chunks = result.attempts - (result.nonce - chunk_start + 1)
    assert in_other_chunks >= 0
    assert in_other_chunks % chunk == 0
    assert result.seconds > 0
