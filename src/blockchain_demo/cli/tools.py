"""Commands that check and measure: ``validate`` and ``benchmark``."""

from __future__ import annotations

import argparse
import signal
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.demos.console import (
    duration,
    heading,
    paragraph,
    plural,
    printable,
    style,
    table,
    title,
)
from blockchain_demo.demos.mining import measure_hash_rate
from blockchain_demo.errors import StorageError
from blockchain_demo.mining import scan
from blockchain_demo.storage import BlockStore
from blockchain_demo.transaction import Transaction
from blockchain_demo.validation import Issue, Validator
from blockchain_demo.wallet import Wallet

MAX_ISSUES = 20
"""Broken rules that are listed one by one. The others are only counted."""
MAX_ZEROS = 8


# -- validate --------------------------------------------------------------------------


def run_validate(arguments: argparse.Namespace) -> int:
    """Audit a stored chain. The exit code says whether it is valid."""
    path: Path = arguments.file
    if not path.is_file():
        raise StorageError(f"there is no file {path}")
    content = path.read_bytes()
    complete = content[: content.rfind(b"\n") + 1]
    if complete and len(complete) < len(content):
        print("The last line is incomplete, as if the node had been interrupted. It is ignored.\n")
    # Opening a store locks the file and may repair it. An audit must not change the
    # evidence, and a node may be using the file, so this works on a copy.
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / "chain"
        copy.write_bytes(complete)
        try:
            return _validate_copy(copy, path)
        except StorageError as error:
            raise StorageError(str(error).replace(str(copy), str(path))) from error


def _validate_copy(copy: Path, path: Path) -> int:
    with BlockStore(copy) as store:
        config = store.read_config()
        if config is None:
            raise StorageError(f"{path} is not a chain file")
        blocks = list(store.load(config))
        try:
            chain = Blockchain(config, store=store)
        except StorageError:
            issues = _find_issues(config, blocks)
            if not issues:
                raise  # the blocks are fine one by one, but they do not fit together
            _show_issues(path, issues)
            return 1
    _show_summary(path, chain)
    return 0


def _find_issues(config: ChainConfig, blocks: list[Block]) -> list[tuple[int, Issue]]:
    """List every problem of a file that has a single branch.

    The file keeps the blocks in the order of their arrival. With several branches they
    are not one chain, and an audit of all of them in a row would make no sense.
    """
    if [block.height for block in blocks] != list(range(1, len(blocks) + 1)):
        return []
    validator = Validator(config)
    report = validator.audit([validator.genesis.block, *blocks])
    return [(block.height, issue) for block in report.blocks for issue in block.issues]


def _show_issues(path: Path, issues: list[tuple[int, Issue]]) -> None:
    print(f"{style('NOT VALID', 'red')}  {path} breaks {plural(len(issues), 'rule')}.\n")
    table(
        ["block", "rule", "problem"],
        [[height, issue.code, printable(issue.message)] for height, issue in issues[:MAX_ISSUES]],
        right=[0],
    )
    if len(issues) > MAX_ISSUES:
        print(f"  and {len(issues) - MAX_ISSUES:,} more")


def _show_summary(path: Path, chain: Blockchain) -> None:
    payments = sum(len(block.transactions) - 1 for block in chain.chain[1:])
    consensus = "Proof of Stake" if chain.config.is_proof_of_stake else "Proof of Work"
    print(f"{style('VALID', 'green')}  Every hash, link, signature and balance is right.\n")
    table(
        [],
        [
            ("file", path),
            ("network", f"{printable(chain.config.name)}, {consensus}"),
            ("height", f"{chain.height:,}"),
            ("tip", chain.tip.hash),
            ("transactions", f"{payments:,}, without the block rewards"),
            ("coins", f"{chain.state.total_supply:,}"),
            ("side blocks", f"{len(chain.side_blocks()):,}"),
        ],
    )
    paragraph("""
        The file is consistent. It could still be another history than the one of the others:
        somebody who does all the work again gets a valid file too. So compare the hash of the tip
        with that of a node you trust.
    """)


# -- benchmark -------------------------------------------------------------------------


def run_benchmark(arguments: argparse.Namespace) -> int:
    """Measure hashes and signatures, and what they mean for the time per block."""
    processes: int = arguments.processes
    seconds: float = arguments.seconds
    title("BENCHMARK")

    heading("Hashes")
    rates = {1: measure_hash_rate(seconds)}
    if processes > 1:
        rates[processes] = _parallel_hash_rate(processes, round(rates[1] * seconds))
    table(
        ["processes", "hashes per second"],
        [[count, round(rate)] for count, rate in rates.items()],
        right=[0, 1],
    )

    heading("Time to mine a block")
    table(
        ["leading zeros", "expected hashes", *(plural(count, "process") for count in rates)],
        [
            [zeros, 16**zeros, *(duration(16**zeros / rate) for rate in rates.values())]
            for zeros in range(MAX_ZEROS + 1)
        ],
        right=range(2 + len(rates)),
    )
    paragraph("""
        These are averages. Checking a block takes a single hash, whatever the difficulty: hard
        to find and easy to check is the idea of proof of work.
    """)

    heading("Signatures")
    signing, verifying = _signature_rates(seconds)
    table(
        ["operation", "per second"],
        [["sign a payment", signing], ["check a payment", verifying]],
        right=[1],
    )
    return 0


def _parallel_hash_rate(processes: int, attempts: int) -> float:
    """Let several processes try ``attempts`` hashes each, and return their joint rate."""
    with ProcessPoolExecutor(
        processes,
        mp_context=get_context("spawn"),
        # Ctrl+C reaches the whole group of processes. Only this one should react.
        initializer=signal.signal,
        initargs=(signal.SIGINT, signal.SIG_IGN),
    ) as pool:
        _scan_everywhere(pool, processes, 1)  # starting the processes does not count
        started = time.perf_counter()
        _scan_everywhere(pool, processes, attempts)
        return processes * attempts / (time.perf_counter() - started)


def _scan_everywhere(pool: ProcessPoolExecutor, processes: int, attempts: int) -> None:
    impossible = 2**256 - 1
    tasks = [
        pool.submit(scan, b"\0" * 32, impossible, number * attempts, attempts)
        for number in range(processes)
    ]
    for task in tasks:
        task.result()


def _signature_rates(seconds: float) -> tuple[int, int]:
    """Return how many payments can be signed and checked per second."""
    wallet, ledger = Wallet.create(), Blockchain()
    signed: list[Transaction] = []
    started = time.perf_counter()
    while (signing := time.perf_counter() - started) < seconds or not signed:
        signed.append(wallet.transfer(ledger, wallet.address, 1, sequence=len(signed)))
    # Each of them once: results are remembered, so a second check would take no time.
    started = time.perf_counter()
    for transaction in signed:
        transaction.check()
    verifying = time.perf_counter() - started
    return round(len(signed) / signing), round(len(signed) / verifying)
