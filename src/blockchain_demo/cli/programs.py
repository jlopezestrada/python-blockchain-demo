"""Commands that keep running until the user presses Ctrl+C: ``web`` and ``node``."""

from __future__ import annotations

import argparse
import sys
import time
import webbrowser
from collections.abc import Iterator, Mapping
from contextlib import nullcontext
from itertools import count
from typing import Any

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.cli.wallets import open_wallet, resolve_address
from blockchain_demo.config import ChainConfig, ConsensusType
from blockchain_demo.demos.console import (
    paragraph,
    plural,
    printable,
    short_address,
    short_hash,
    table,
)
from blockchain_demo.demos.mining import announce_difficulty, explain_difficulty
from blockchain_demo.errors import ConfigError, NetworkError, UnreachableError
from blockchain_demo.network.client import NodeClient
from blockchain_demo.network.node import Node
from blockchain_demo.network.playground import Playground
from blockchain_demo.network.server import NodeServer
from blockchain_demo.storage import BlockStore
from blockchain_demo.wallet import Keystore

CHAIN_FILE = "chain.jsonl"
RETARGET_INTERVAL = 10
"""Blocks between two adjustments of the difficulty, when a block time is given."""
DEFAULT_STAKE = 100
"""Coins that the validator of a new chain stakes when nobody else has a stake."""
LOOK_INTERVAL = 0.5
"""Seconds between two looks at the chain, to print what is new."""
RETRY_LOOKS = 20
"""Looks at the chain between two attempts to reach a peer that does not answer."""

_RULE_NAMES = {
    "consensus": "--consensus",
    "leading_zeros": "--difficulty",
    "target_block_time": "--block-time",
    "allocations": "--allocate",
    "stakes": "--stake",
}


# -- web -------------------------------------------------------------------------------


def run_web(arguments: argparse.Namespace) -> int:
    """Run three nodes with the web interface, and open it in the browser."""
    consensus = ConsensusType(arguments.consensus or ConsensusType.PROOF_OF_WORK)
    leading_zeros = arguments.difficulty
    if leading_zeros is None:
        leading_zeros = ChainConfig.leading_zeros
    if consensus is ConsensusType.PROOF_OF_WORK:
        announce_difficulty(leading_zeros)
    with Playground(
        consensus=consensus,
        difficulty=leading_zeros,
        block_time=arguments.block_time and arguments.block_time / 1000,
        host=arguments.host,
        port=arguments.port,
    ) as playground:
        print("The playground is running. Press Ctrl+C to stop it.\n")
        table(
            [],
            [
                ("open", playground.url),
                ("nodes", ", ".join(playground.members)),
                ("rules", _describe_rules(playground.config)),
                ("wallets", ", ".join(playground.wallets)),
            ],
        )
        paragraph("""
            The keys of these wallets are public knowledge, and nothing is saved when you stop.
            It is a place to try things out.
        """)
        sys.stdout.flush()
        if not arguments.no_browser:
            webbrowser.open(playground.url)
        playground.serve_forever()
    return 0


# -- node ------------------------------------------------------------------------------


def run_node(arguments: argparse.Namespace) -> int:
    """Run one node and print every new block."""
    keystore = Keystore(arguments.wallet_dir)
    rules = _requested_rules(arguments, keystore)
    miner = resolve_address(keystore, arguments.mine) if arguments.mine else None
    validator = arguments.validator
    wallets = {validator: open_wallet(keystore, validator)} if validator else {}
    path = arguments.data_dir / CHAIN_FILE if arguments.data_dir else None
    with BlockStore(path) if path else nullcontext() as store:
        stored = store.read_config() if store else None
        if stored is not None:
            config = _check_rules(stored, rules, f"the chain in {path}")
        elif arguments.peer:
            # Nodes with other rules would have another genesis block and refuse to talk.
            url = arguments.peer[0]
            config = _check_rules(NodeClient(url).config(), rules, f"the network of {url}")
        else:
            config = _new_config(rules, [wallet.address for wallet in wallets.values()])
        _check_producer(config, miner, validator)
        if miner:
            announce_difficulty(config.leading_zeros)
        chain = Blockchain(config, store=store)
        tip = chain.tip
        name = arguments.name or f"node-{arguments.port}"
        node = Node(chain, name=name, url=arguments.url, wallets=wallets)
        server = NodeServer(node, arguments.host, arguments.port)
        try:
            server.start()
            node.start()
            missing = _add_peers(node, arguments.peer)
            _introduce(node, server.url, miner, missing)
            if miner or wallets:
                node.start_production(miner)
            _follow(node, tip, missing)
        finally:
            node.stop()
            server.stop()
    return 0


def _requested_rules(arguments: argparse.Namespace, keystore: Keystore) -> dict[str, Any]:
    """Return the rules of the chain that the user asked for, and only those."""
    rules = {
        "consensus": arguments.consensus and ConsensusType(arguments.consensus),
        "leading_zeros": arguments.difficulty,
        "target_block_time": arguments.block_time,
        "allocations": {resolve_address(keystore, who): coins for who, coins in arguments.allocate},
        "stakes": {resolve_address(keystore, who): coins for who, coins in arguments.stake},
    }
    return {name: value for name, value in rules.items() if value not in (None, {})}


def _check_rules(config: ChainConfig, requested: Mapping[str, Any], source: str) -> ChainConfig:
    """Return the rules of an existing chain, unless the user expects others.

    Raises:
        ConfigError: If an option contradicts them. Ignoring it would be a surprise.
    """
    for name, value in requested.items():
        if getattr(config, name) != value:
            raise ConfigError(
                f"{source} already has its rules, and {_RULE_NAMES[name]} differs from them."
                " Leave that option out"
            )
    return config


def _new_config(requested: Mapping[str, Any], validators: list[str]) -> ChainConfig:
    rules = dict(requested)
    if rules.get("consensus") is ConsensusType.PROOF_OF_STAKE:
        rules.setdefault("stakes", dict.fromkeys(validators, DEFAULT_STAKE))
    elif "target_block_time" in rules:
        rules["retarget_interval"] = RETARGET_INTERVAL
    return ChainConfig(**rules)


def _check_producer(config: ChainConfig, miner: str | None, validator: str | None) -> None:
    if miner and config.is_proof_of_stake:
        raise ConfigError("this chain uses Proof of Stake: use --validator instead of --mine")
    if validator and not config.is_proof_of_stake:
        raise ConfigError("this chain uses Proof of Work: use --mine instead of --validator")


def _add_peers(node: Node, urls: list[str]) -> list[str]:
    """Connect to other nodes and return those that do not answer yet."""
    missing = []
    for url in urls:
        try:
            node.add_peer(url)
        except UnreachableError:
            missing.append(url)
    return missing


def _introduce(node: Node, url: str, miner: str | None, missing: list[str]) -> None:
    producer = miner or ", ".join(node.wallets) or "the other nodes"
    print(f"The node {printable(node.name)!r} is running. Press Ctrl+C to stop it.\n")
    table(
        [],
        [
            ("address", url),
            ("rules", _describe_rules(node.chain.config)),
            ("chain", f"{plural(node.chain.height, 'block')} after the genesis block"),
            ("peers", ", ".join(peer.url for peer in node.peers()) or "none yet"),
            ("blocks by", producer),
        ],
    )
    for peer in missing:
        print(f"\n{printable(peer)} does not answer. The node will keep trying.")
    print("\nNew blocks:", flush=True)


def _describe_rules(config: ChainConfig) -> str:
    seconds = f"{config.target_block_time / 1000:g} s"
    if config.is_proof_of_stake:
        return f"Proof of Stake, one slot every {seconds}"
    difficulty = f"Proof of Work, {explain_difficulty(config.leading_zeros)}"
    if config.retarget_interval:
        difficulty += f" at first, adjusted to one block every {seconds}"
    return difficulty


def _follow(node: Node, last: Block, missing: list[str]) -> None:
    """Print the blocks after ``last`` as they arrive, until Ctrl+C is pressed."""
    chain = node.chain
    for look in count(1):
        time.sleep(LOOK_INTERVAL)
        if missing and look % RETRY_LOOKS == 0:
            missing = _retry(node, missing)
        for block in _blocks_after(chain, last):
            if block.height <= last.height:
                print(f"  reorganised from height {block.height} on:")
            payments = plural(len(block.transactions) - 1, "transaction")
            print(
                f"  {block.height:>6}  {short_hash(block.hash)}"
                f"  by {short_address(block.proposer)}  {payments}",
                flush=True,
            )
            last = block


def _retry(node: Node, urls: list[str]) -> list[str]:
    """Try to reach the missing peers again and return those that still do not answer."""
    missing = []
    for url in urls:
        try:
            node.add_peer(url)
        except UnreachableError:
            missing.append(url)
        except NetworkError as error:
            print(f"  {printable(url)} is left out: {printable(str(error))}", flush=True)
        else:
            print(f"  {printable(url)} answers now", flush=True)
    return missing


def _blocks_after(chain: Blockchain, last: Block) -> Iterator[Block]:
    """Yield the blocks that are new since ``last``, also when it lost its place."""
    common: Block | None = last
    while common is not None and not chain.is_on_chain(common):
        common = chain.get_block(common.previous_hash)
    start = common.height + 1 if common else 1
    yield from chain.blocks(start, chain.height - start + 1)
