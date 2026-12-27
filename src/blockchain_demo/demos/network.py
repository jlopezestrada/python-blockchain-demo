"""Three nodes that lose contact, disagree and find back to a single history."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.demos.console import (
    heading,
    paragraph,
    plural,
    short_hash,
    table,
    title,
    try_next,
)
from blockchain_demo.demos.mining import mine
from blockchain_demo.demos.story import People, SimulatedClock
from blockchain_demo.errors import InvalidTransactionError, NetworkError
from blockchain_demo.network.client import NodeClient
from blockchain_demo.network.node import Node
from blockchain_demo.network.server import NodeServer

PATIENCE = 30.0
"""Seconds to wait for messages between the nodes, which need a few milliseconds."""


def network_demo(leading_zeros: int = 4) -> None:
    """Spend the same coins on both sides of a cut link, and see who keeps them."""
    title("A NETWORK OF THREE NODES")
    paragraph("""
        A node is a computer with its own copy of the chain. There is no central one. The three
        nodes of this demo, A, B and C, run in one program, but they only talk over HTTP, as if
        they were far away from each other.
    """)
    people = People("Alice", "Bob", "Charlie", "Miner A", "Miner B")
    alice, bob, charlie, miner_a, miner_b = (people[name] for name in people.names)
    clock = SimulatedClock()
    config = ChainConfig(
        leading_zeros=leading_zeros,
        allocations={wallet.address: 100 for wallet in (alice, bob, charlie)},
    )

    with _running_nodes(config, clock, "ABC") as (a, b, c):
        nodes = (a, b, c)

        def show() -> None:
            print()
            table(
                ["node", "talks to", "height", "tip", "Alice", "Bob", "Charlie"],
                [
                    [
                        node.name,
                        _neighbours(node, nodes),
                        node.chain.height,
                        short_hash(node.chain.tip.hash),
                        *(node.chain.balance_of(who.address) for who in (alice, bob, charlie)),
                    ]
                    for node in nodes
                ],
                right=[2, 4, 5, 6],
            )

        heading("1. A mines a block, B and C follow")
        table([], [(f"node {node.name}", f"listens on {node.url}") for node in nodes])
        clock.advance(10)
        mine(a.chain, miner_a.address, publish=a.submit_block)
        _wait_until(lambda: _agree(nodes))
        print("\n  A sends the block to its peers. They check it and add it to their own chains.")
        show()

        heading("2. The link between A and the others is cut")
        a.connected = False
        print("  B and C still reach each other. A is on its own, and does not even know it.")
        show()

        heading("3. Alice spends the same coins twice")
        clock.advance(10)
        # A wallet asks the node for the next sequence number. Both nodes say 0.
        to_bob = alice.transfer(NodeClient(str(a.url)), bob.address, 80, timestamp=clock())
        to_charlie = alice.transfer(NodeClient(str(b.url)), charlie.address, 80, timestamp=clock())
        NodeClient(str(a.url)).submit_transaction(to_bob)
        NodeClient(str(b.url)).submit_transaction(to_charlie)
        print("  She has 100 coins. She pays 80 to Bob on node A, and 80 to Charlie on node B.")
        print(
            f"  Both have the sequence number {to_bob.sequence}, so only one of them can be valid."
        )
        print("  But A and B do not know about each other. A mines one block, B mines two.")
        lost = mine(a.chain, miner_a.address, publish=a.submit_block)
        for _ in range(2):
            clock.advance(10)
            mine(b.chain, miner_b.address, publish=b.submit_block)
        _wait_until(lambda: _agree((b, c)))
        show()
        print("\n  The chain has split. This is a fork: two histories, and both are valid.")

        heading("4. The link is restored")
        a.connected = True
        _wait_until(lambda: _agree(nodes))
        print("  A learns that B has more work, fetches the missing blocks and changes sides.")
        print("  This is called a reorganisation.")
        show()
        print(f"\n  Dropped by A:  block {lost.height}, {short_hash(lost.hash)}")
        print("  Gone with it:  the payment of 80 coins from Alice to Bob")
        try:
            a.chain.add_transaction(to_bob)
        except InvalidTransactionError as error:
            print(f"  Why it cannot go into another block: {error}.")
            print("  That number belongs to the payment to Charlie now.")

        heading("5. Why shops wait for confirmations")
        confirmed = a.chain.find_transaction(to_charlie.hash)
        assert confirmed is not None
        print(f"  Charlie's payment has {plural(confirmed.confirmations, 'confirmation')}.")
    paragraph("""
        Bob saw his payment in a valid block, and it vanished all the same. A payment is not safe
        as soon as it is in a block. It gets safer with every block on top, because somebody who
        wants to replace it has to redo them all, faster than the rest of the network goes on.
    """)
    try_next(
        {
            "web": "cut and restore the link yourself, on the network page",
            "node --help": "run a real node, and connect it to others",
            "contract": "a program that lives on the chain and holds coins",
        }
    )


@contextmanager
def _running_nodes(
    config: ChainConfig, clock: Callable[[], int], names: str
) -> Iterator[list[Node]]:
    """Start one node per name, each with its server, and connect all of them."""
    nodes = [Node(Blockchain(config, clock=clock), name=name) for name in names]
    servers = [NodeServer(node, port=0) for node in nodes]
    try:
        for server in servers:
            server.start()
            server.node.start()
        for node in nodes:
            for other in nodes:
                if other is not node:
                    node.add_peer(str(other.url))
        yield nodes
    finally:
        for server in servers:
            server.node.stop()
            server.stop()


def _neighbours(node: Node, nodes: tuple[Node, ...]) -> str:
    reachable = [other.name for other in nodes if other is not node and other.connected]
    return ", ".join(reachable) if node.connected else "nobody"


def _agree(nodes: tuple[Node, ...]) -> bool:
    return len({node.chain.tip.hash for node in nodes}) == 1


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + PATIENCE
    while not condition():
        if time.monotonic() > deadline:
            raise NetworkError("the nodes did not reach an agreement in time")
        time.sleep(0.01)
