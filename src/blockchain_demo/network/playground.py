"""A whole network in one program, to play with in the browser.

Three nodes, A, B and C, each with its own chain and its own HTTP server, are
connected through the same protocol that separate computers would use. Nothing is
simulated except the distance. The first one also serves the web interface and,
unlike a real node, keeps wallets and signs for them, so that nobody has to handle
keys to make a first payment.

The wallets of Alice, Bob and Charlie are not secret at all: their keys derive from
their names, and are the same for everybody who runs this program.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig, ConsensusType
from blockchain_demo.consensus import ProofOfStake
from blockchain_demo.contracts.library import EXAMPLES
from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import MiningError, NetworkError, SerializationError
from blockchain_demo.mining import MiningProgress
from blockchain_demo.network.api import block_view, tip_node
from blockchain_demo.network.checks import (
    RequestError,
    not_found,
    read_fields,
    require_bool,
)
from blockchain_demo.network.node import Node
from blockchain_demo.network.server import NodeServer
from blockchain_demo.network.signing import build_transaction, resolve_address
from blockchain_demo.tamper import walkthrough
from blockchain_demo.transaction import Transaction
from blockchain_demo.utils import now_ms, require_int, require_str
from blockchain_demo.wallet import Wallet

logger = logging.getLogger(__name__)

DEMO_NAMES = ("alice", "bob", "charlie")
INITIAL_COINS = 1_000
INITIAL_STAKES = {"alice": 60, "bob": 30, "charlie": 10}
DEFAULT_SLOT = 5_000
"""Milliseconds of a Proof of Stake slot: long enough to follow, short enough to wait."""
RETARGET_INTERVAL = 10
MAX_WALLETS = 50
MAX_MINED_BLOCKS = 30
MINING_PATIENCE = 120.0
"""Seconds after which a request for several blocks returns with those it has."""
PRODUCTION_PAUSE = 2.0
"""Seconds between two blocks of the automatic mining, so that people can follow it."""
POLL_INTERVAL = 1.0
SCHEDULED_SLOTS = 5
_MAX_HISTORY_DIFFICULTY = 16**5
"""Above this, the blocks of the initial history would delay the start too much."""
_WALLET_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


@dataclass(frozen=True, slots=True)
class Member:
    """One of the three nodes, with its server and the wallet that earns its rewards."""

    node: Node
    server: NodeServer
    owner: str


class Playground:
    """Three connected nodes and the wallets to use them.

    Use it as a context manager, or call :meth:`start` and :meth:`stop`.

    Args:
        config: Rules of the chain. Without it, they follow from the next three arguments
            and Alice, Bob and Charlie start with some coins.
        consensus: Proof of Work or Proof of Stake.
        difficulty: Zero hex digits at the start of the first Proof of Work hashes.
        block_time: Seconds between blocks. With Proof of Work it switches on the
            adjustment of the difficulty, which needs a goal. With Proof of Stake it is
            the length of a slot.
        host: Address on which node A listens. The other two always stay local.
        port: Port of node A; 0 picks a free one, as for the other two.

    Raises:
        ConfigError: If the rules are not acceptable.
        NetworkError: If the port is not available.
    """

    def __init__(
        self,
        config: ChainConfig | None = None,
        *,
        consensus: ConsensusType | str = ConsensusType.PROOF_OF_WORK,
        difficulty: int = 4,
        block_time: float | None = None,
        host: str = "127.0.0.1",
        port: int = 8000,
    ) -> None:
        self.config = config or _create_config(consensus, difficulty, block_time)
        self.wallets = {name: Wallet.from_demo_name(name) for name in DEMO_NAMES}
        self.members: dict[str, Member] = {}
        self._lock = threading.Lock()
        self._started = False
        self._closed = threading.Event()
        self._simulated_time: int | None = None
        try:
            for name, owner in zip("ABC", DEMO_NAMES, strict=True):
                self._add_member(name, owner, host, port)
        except NetworkError:
            self.stop()
            raise

    def _add_member(self, name: str, owner: str, host: str, port: int) -> None:
        node = Node(
            Blockchain(self.config, clock=self._now),
            name=name,
            wallets={owner: self.wallets[owner]},
            poll_interval=POLL_INTERVAL,
        )
        if self.members:
            server = NodeServer(node, port=0)
        else:
            server = NodeServer(node, host, port, playground=self)
        self.members[name] = Member(node, server, owner)

    # -- life cycle --------------------------------------------------------------------

    @property
    def url(self) -> str:
        """Address of the web interface."""
        return self.members["A"].server.url

    def __enter__(self) -> Playground:
        self.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    def start(self) -> None:
        """Start the nodes with a short history, already in agreement."""
        if self._started:
            return
        self._started = True
        members = list(self.members.values())
        self._create_history(members[0].node.chain)
        for member in members:
            member.server.start()
        for member in members[1:]:
            member.node.sync_with(members[0].server.url)
        for member in members:
            for other in members:
                if other is not member:
                    member.node.add_peer(other.server.url)
        for member in members:
            member.node.start()
            if self.config.is_proof_of_stake:
                member.node.start_production()

    def serve_forever(self) -> None:
        """Start if necessary, and wait until :meth:`stop` is called or Ctrl+C is pressed."""
        self.start()
        while not self._closed.wait(0.5):
            pass  # in short waits, because Windows would not notice Ctrl+C in a long one

    def stop(self) -> None:
        """Stop everything and wait for the threads."""
        self._closed.set()
        for member in self.members.values():
            member.node.stop()
        for member in self.members.values():
            member.server.stop()

    def _now(self) -> int:
        return now_ms() if self._simulated_time is None else self._simulated_time

    def _create_history(self, chain: Blockchain) -> None:
        """Add a few blocks, as if the network had been running for a while.

        They carry timestamps of the last moments. That is no fraud: the clock of whoever
        makes a block is the only source of its timestamp.
        """
        wallets = [self.wallets[name] for name in DEMO_NAMES]
        alice, bob, charlie = wallets
        affordable = all(chain.balance_of(wallet.address) >= 100 for wallet in wallets)
        if not affordable or self.config.initial_difficulty > _MAX_HISTORY_DIFFICULTY:
            return
        pace = self.config.target_block_time
        now = now_ms()

        def add_block(blocks_ago: int, miner: Wallet, *transactions: Transaction) -> None:
            self._simulated_time = now - blocks_ago * pace
            for transaction in transactions:
                chain.add_transaction(transaction)
            if self.config.is_proof_of_stake:
                chain.forge_block(wallets)
            else:
                chain.mine_block(miner.address)

        # Each transaction was signed in the middle of the wait for its block.
        first, second, third = (now - blocks * pace - pace // 2 for blocks in (3, 2, 1))
        code = EXAMPLES["counter"].code
        try:
            add_block(
                3,
                alice,
                alice.transfer(
                    chain, bob.address, 50, fee=2, memo="Concert tickets", timestamp=first
                ),
                bob.transfer(chain, charlie.address, 20, fee=1, memo="Lunch", timestamp=first),
            )
            counter = alice.deploy(chain, "counter", code, timestamp=second)
            add_block(
                2,
                bob,
                charlie.transfer(chain, alice.address, 10, fee=1, memo="Coffee", timestamp=second),
                counter,
            )
            address = contract_address(alice.address, counter.sequence)
            add_block(1, charlie, bob.call(chain, address, "increment", timestamp=third))
        finally:
            self._simulated_time = None

    # -- answers for the web interface -------------------------------------------------

    def overview(self) -> dict[str, Any]:
        """Return the wallets, the nodes and, in Proof of Stake, whose turn it is."""
        return {
            "wallets": [
                {"name": name, "address": wallet.address}
                for name, wallet in list(self.wallets.items())
            ],
            "nodes": [_member_view(member) for member in self.members.values()],
            "slot_schedule": self._slot_schedule(),
        }

    def _slot_schedule(self) -> list[dict[str, Any]] | None:
        chain = self.members["A"].node.chain
        consensus = chain.validator.consensus
        if not isinstance(consensus, ProofOfStake):
            return None
        tip = tip_node(chain)
        length = self.config.target_block_time
        current = max(1, consensus.slot_of(tip, now_ms()))
        return [
            {
                "slot": slot,
                "starts_at": tip.block.timestamp + slot * length,
                "proposer": consensus.proposer(tip, slot),
            }
            for slot in range(current, current + SCHEDULED_SLOTS)
        ]

    def create_wallet(self, body: object) -> dict[str, Any]:
        """Create a wallet with a random key, which lives as long as this program."""
        name = require_str(read_fields(body, {"name"})["name"], "name", 64).strip().lower()
        if not _WALLET_NAME.fullmatch(name):
            raise SerializationError(
                "a wallet name has up to 32 letters, digits, hyphens or underscores"
            )
        wallet = Wallet.create()
        with self._lock:
            if name in self.wallets:
                raise RequestError(409, "name_taken", f"there is already a wallet called {name}")
            if len(self.wallets) >= MAX_WALLETS:
                raise RequestError(409, "too_many", f"{MAX_WALLETS} wallets are enough to play")
            self.wallets[name] = wallet
        # Should it ever stake coins, somebody has to forge its blocks.
        self.members["A"].node.wallets[name] = wallet
        return {"name": name, "address": wallet.address}

    def create_transaction(self, body: object) -> dict[str, Any]:
        """Sign a transaction with one of the wallets and send it to a node."""
        node = self._member(body.get("node") if isinstance(body, dict) else None).node
        transaction = build_transaction(body, self.wallets, node.chain)
        node.submit_transaction(transaction)
        return {"hash": transaction.hash, "transaction": transaction.to_dict()}

    def mine(self, body: object) -> dict[str, Any]:
        """Mine some blocks on one of the nodes and report how hard it was."""
        fields = read_fields(body, (), {"miner", "count", "node"})
        member = self._member(fields.get("node"))
        count = require_int(fields.get("count", 1), "count", 1, MAX_MINED_BLOCKS)
        miner = resolve_address(fields.get("miner", member.owner), self.wallets)
        self._require_proof_of_work()
        deadline = time.monotonic() + MINING_PATIENCE
        found: list[dict[str, Any]] = []
        while len(found) < count and not self._closed.is_set() and time.monotonic() < deadline:
            results: list[MiningProgress] = []
            # It gives no block when another node was faster. Then the search starts again.
            block = member.node.mine_once(miner, results.append)
            if block is not None:
                found.append(
                    {
                        "hash": block.hash,
                        "height": block.height,
                        "nonce": block.nonce,
                        "attempts": results[-1].attempts,
                        "seconds": round(results[-1].seconds, 4),
                    }
                )
        return {"blocks": found}

    def set_production(self, body: object) -> dict[str, Any]:
        """Switch the automatic mining of a node on or off."""
        fields = read_fields(body, {"active"}, {"node"})
        member = self._member(fields.get("node"))
        active = require_bool(fields["active"], "active")
        self._require_proof_of_work()
        if active:
            miner = self.wallets[member.owner].address
            member.node.start_production(miner, pause=PRODUCTION_PAUSE)
        else:
            member.node.stop_production()
        return {"node": member.node.name, "active": active}

    def set_connected(self, name: str, body: object) -> dict[str, Any]:
        """Cut or restore the connection between a node and the others."""
        connected = require_bool(read_fields(body, {"connected"})["connected"], "connected")
        member = self._member(name)
        member.node.connected = connected
        return _member_view(member)

    def tamper(self, body: object) -> dict[str, Any]:
        """Attack a copy of the chain of node A and show what an honest node sees."""
        fields = read_fields(body, {"height", "position"}, {"amount", "recipient"})
        height = require_int(fields["height"], "height")
        position = require_int(fields["position"], "position")
        amount = require_int(fields["amount"], "amount") if "amount" in fields else None
        recipient = (
            resolve_address(fields["recipient"], self.wallets) if "recipient" in fields else None
        )
        chain = self.members["A"].node.chain
        blocks = chain.chain
        steps = walkthrough(
            chain.validator,
            blocks,
            height,
            position,
            amount=amount,
            recipient=recipient,
            signer=self._sender_of(blocks, height, position),
        )
        return {
            "steps": [
                {
                    **step.to_dict(),
                    "blocks": [block_view(chain, item, receipts=False) for item in step.blocks],
                }
                for step in steps
            ],
            "original": [block_view(chain, item, receipts=False) for item in blocks],
        }

    def _sender_of(self, blocks: list[Block], height: int, position: int) -> Wallet | None:
        """Return the wallet that signed a transaction, if it is one of ours."""
        if not (height < len(blocks) and position < len(blocks[height].transactions)):
            return None
        sender = blocks[height].transactions[position].sender
        return next((item for item in list(self.wallets.values()) if item.address == sender), None)

    def _member(self, name: object) -> Member:
        if name is None:
            return self.members["A"]
        member = self.members.get(require_str(name, "node", 64).upper())
        if member is None:
            raise not_found(f"there is no node {name!r}, only {', '.join(self.members)}")
        return member

    def _require_proof_of_work(self) -> None:
        if self.config.is_proof_of_stake:
            raise MiningError(
                "nobody mines on this chain: with Proof of Stake, validators forge a block when"
                " it is their turn, and the three nodes always do so"
            )


def _member_view(member: Member) -> dict[str, Any]:
    node = member.node
    tip = tip_node(node.chain)
    return {
        "name": node.name,
        "url": member.server.url,
        "height": tip.height,
        "tip_hash": tip.block.hash,
        "total_work": tip.total_work,
        "connected": node.connected,
        "mempool_size": len(node.chain.mempool),
        "producing": node.production.active,
    }


def _create_config(
    consensus: ConsensusType | str, difficulty: int, block_time: float | None
) -> ChainConfig:
    addresses = {name: Wallet.from_demo_name(name).address for name in DEMO_NAMES}
    allocations = dict.fromkeys(addresses.values(), INITIAL_COINS)
    milliseconds = None if block_time is None else round(block_time * 1_000)
    if consensus == ConsensusType.PROOF_OF_STAKE:
        return ChainConfig(
            name="playground",
            consensus=ConsensusType.PROOF_OF_STAKE,
            target_block_time=DEFAULT_SLOT if milliseconds is None else milliseconds,
            allocations=allocations,
            stakes={addresses[name]: stake for name, stake in INITIAL_STAKES.items()},
        )
    if milliseconds is None:
        return ChainConfig(name="playground", leading_zeros=difficulty, allocations=allocations)
    return ChainConfig(
        name="playground",
        leading_zeros=difficulty,
        target_block_time=milliseconds,
        retarget_interval=RETARGET_INTERVAL,
        allocations=allocations,
    )
