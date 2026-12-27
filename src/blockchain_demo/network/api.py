"""What a node can be asked, as plain functions from a node to JSON documents.

Nothing in this module knows about HTTP, so everything can be tried in a Python shell::

    >>> status(node)["height"]
    3

Hashes are included in the answers although anybody can recompute them. They are a
convenience for people: other nodes only use what they have computed themselves.
"""

from __future__ import annotations

import time
from typing import Any

import blockchain_demo
from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain, ConfirmedTransaction
from blockchain_demo.errors import SerializationError, UnknownParentError
from blockchain_demo.merkle import verify_merkle_proof
from blockchain_demo.network.checks import (
    RequestError,
    not_found,
    read_fields,
    require_address,
)
from blockchain_demo.network.node import Node
from blockchain_demo.network.sync import blocks_after
from blockchain_demo.state import Receipt, State
from blockchain_demo.transaction import Transaction
from blockchain_demo.tree import BlockNode
from blockchain_demo.utils import is_hex, require_int, require_str

MAX_BLOCKS = 100
DEFAULT_BLOCKS = 20
MAX_ACCOUNTS = 200
MAX_HISTORY = 50
MAX_PENDING = 1_000
MAX_LOCATOR = 200

# -- the state of the node -------------------------------------------------------------


def tip_node(chain: Blockchain) -> BlockNode:
    """Return the tree node of the tip.

    It joins height, work and state of one moment, while asking for them one by one could
    mix two moments. The consensus rules also work on it.
    """
    with chain._lock:
        return chain._main[-1]


def status(node: Node, *, playground: bool = False) -> dict[str, Any]:
    """Summarise the node. Other nodes and the web interface ask for it all the time."""
    chain, config, tip = node.chain, node.chain.config, tip_node(node.chain)
    production = node.production
    return {
        "node_id": node.id,
        "name": node.name,
        "version": blockchain_demo.__version__,
        "chain_id": chain.chain_id,
        "network": config.name,
        "genesis_hash": chain.genesis.hash,
        "consensus": str(config.consensus),
        "height": tip.height,
        "tip_hash": tip.block.hash,
        "tip_timestamp": tip.block.timestamp,
        "total_work": tip.total_work,
        "difficulty": chain.validator.consensus.expected_difficulty(tip),
        "leading_zeros": config.leading_zeros,
        "reward": config.reward_at(tip.height + 1),
        "supply": _state_of(tip).total_supply,
        "mempool_size": len(chain.mempool),
        "peer_count": len(node.peers()),
        "connected": node.connected,
        "playground": playground,
        "production": {
            "active": production.active,
            "miner": production.miner,
            "height": production.height,
            "attempts": production.attempts,
            "hash_rate": production.hash_rate,
        },
        "retargeting": not config.is_proof_of_stake and config.retarget_interval > 0,
        "target_block_time": config.target_block_time,
    }


def _state_of(tip: BlockNode) -> State:
    if tip.state is None:  # pragma: no cover - only states far below the tip are dropped
        raise RuntimeError("the state of the tip is missing")
    return tip.state


def peers(node: Node) -> dict[str, Any]:
    """List the peers."""
    return {
        "peers": [
            {
                "url": peer.url,
                "name": peer.name,
                "height": peer.height,
                "tip_hash": peer.tip_hash,
                "total_work": peer.total_work,
                "last_seen": peer.last_seen,
                "failures": peer.failures,
            }
            for peer in node.peers()
        ]
    }


def validate(node: Node) -> dict[str, Any]:
    """Audit the whole chain again."""
    started = time.perf_counter()
    report = node.chain.validate().to_dict()
    return {**report, "seconds": round(time.perf_counter() - started, 3)}


# -- blocks ----------------------------------------------------------------------------


def block_view(chain: Blockchain, block: Block, *, receipts: bool = True) -> dict[str, Any]:
    """Describe a block, whether the chain knows it or not.

    Without ``receipts``, or for a block that was never executed, they are ``None``.
    """
    on_chain = chain.is_on_chain(block)
    outcomes: tuple[Receipt | None, ...] = chain.receipts(block.hash) if receipts else ()
    if len(outcomes) != len(block.transactions):
        outcomes = (None,) * len(block.transactions)
    return {
        "hash": block.hash,
        "header": block.header.to_dict(),
        "transactions": [
            {
                "hash": transaction.hash,
                "transaction": transaction.to_dict(),
                "receipt": None if receipt is None else receipt.to_dict(),
            }
            for transaction, receipt in zip(block.transactions, outcomes, strict=True)
        ],
        "size": block.size,
        "on_chain": on_chain,
        "confirmations": max(chain.height - block.height + 1, 1) if on_chain else 0,
    }


def blocks(node: Node, start: int | None = None, limit: int = DEFAULT_BLOCKS) -> dict[str, Any]:
    """Return consecutive blocks of the chain; without ``start``, the most recent ones."""
    require_int(limit, "limit", 1, MAX_BLOCKS)
    height = node.chain.height
    first = max(0, height - limit + 1) if start is None else require_int(start, "start")
    found = node.chain.blocks(first, limit)
    return {"blocks": [block_view(node.chain, block) for block in found], "height": height}


def block(node: Node, key: str) -> dict[str, Any]:
    """Return one block by its height or its hash."""
    if is_hex(key, 64):
        found = node.chain.get_block(key)
    elif key.isascii() and key.isdecimal() and len(key) <= 16:
        found = node.chain.block_at(int(key))
    else:
        raise SerializationError("a block is named by its height or by its hash of 64 hex digits")
    if found is None:
        raise not_found(f"there is no block {key}")
    return block_view(node.chain, found)


def forks(node: Node) -> dict[str, Any]:
    """Return the known blocks that are not part of the chain."""
    chain = node.chain
    side = sorted(chain.side_blocks(), key=lambda item: item.height)
    return {"blocks": [block_view(chain, block) for block in side]}


# -- transactions ----------------------------------------------------------------------


def confirmed_view(found: ConfirmedTransaction) -> dict[str, Any]:
    """Describe a transaction of the chain."""
    return {
        "status": "confirmed",
        "hash": found.transaction.hash,
        "transaction": found.transaction.to_dict(),
        "receipt": found.receipt.to_dict(),
        "block_hash": found.block.hash,
        "height": found.block.height,
        "position": found.position,
        "confirmations": found.confirmations,
    }


def pending_view(transaction: Transaction) -> dict[str, Any]:
    """Describe a transaction that waits for a block."""
    return {
        "status": "pending",
        "hash": transaction.hash,
        "transaction": transaction.to_dict(),
        "receipt": None,
        "block_hash": None,
        "height": None,
        "position": None,
        "confirmations": 0,
    }


def transaction(node: Node, transaction_hash: str) -> dict[str, Any]:
    """Return a transaction, confirmed or pending."""
    pending = node.chain.mempool.get(transaction_hash)
    # In this order, because a block can move it from the mempool to the chain meanwhile.
    found = node.chain.find_transaction(transaction_hash)
    if found is not None:
        return confirmed_view(found)
    if pending is not None:
        return pending_view(pending)
    raise not_found("this node does not know that transaction")


def proof(node: Node, transaction_hash: str) -> dict[str, Any]:
    """Return the evidence that a transaction is in a block."""
    evidence = node.chain.prove_transaction(transaction_hash)
    found = node.chain.find_transaction(transaction_hash)
    if evidence is None or found is None:
        raise not_found("that transaction is not in any block of the chain")
    root = evidence.header.merkle_root
    return {
        "transaction_hash": transaction_hash,
        "block_hash": evidence.header.hash,
        "height": evidence.header.height,
        "header": evidence.header.to_dict(),
        "position": found.position,
        "steps": [{"side": step.side, "hash": step.hash} for step in evidence.steps],
        "merkle_root": root,
        "valid": verify_merkle_proof(transaction_hash, evidence.steps, root),
    }


def mempool(node: Node) -> dict[str, Any]:
    """Return the pending transactions, those that a miner would pick first at the top."""
    chain = node.chain
    with chain._lock:
        ready = list(chain.mempool.select(_state_of(tip_node(chain))))
        everything = list(chain.mempool)
    # Transactions that come after a gap in the sequence numbers cannot be mined yet.
    hashes = {item.hash for item in ready}
    ordered = [*ready, *(item for item in everything if item.hash not in hashes)]
    return {
        "transactions": [
            {"hash": item.hash, "transaction": item.to_dict()} for item in ordered[:MAX_PENDING]
        ]
    }


def submit_transaction(node: Node, body: object, sender: str | None = None) -> dict[str, Any]:
    """Accept a signed transaction and pass it on."""
    received = Transaction.from_dict(body)
    return {"hash": received.hash, "added": node.submit_transaction(received, sender)}


# -- accounts --------------------------------------------------------------------------


def _account_view(state: State, names: dict[str, str], address: str) -> dict[str, Any]:
    account = state.account(address)
    return {
        "address": address,
        "balance": account.balance,
        "sequence": account.sequence,
        "stake": account.stake,
        "is_contract": address in names,
        "contract_name": names.get(address),
    }


def _contract_names(state: State) -> dict[str, str]:
    return {contract.address: contract.name for contract in state.contracts()}


def accounts(node: Node) -> dict[str, Any]:
    """Return the accounts with coins or history, the richest first."""
    state = _state_of(tip_node(node.chain))
    names = _contract_names(state)
    richest = sorted(state.accounts(), key=lambda item: (-item[1].balance - item[1].stake, item[0]))
    return {
        "accounts": [_account_view(state, names, address) for address, _ in richest[:MAX_ACCOUNTS]]
    }


def account(node: Node, address: str) -> dict[str, Any]:
    """Return everything about one address, with its most recent transactions first."""
    require_address(address, "the account")
    chain = node.chain
    state = _state_of(tip_node(chain))
    pending = [
        pending_view(item)
        for item in reversed(chain.pending_transactions())
        if address in (item.sender, item.recipient)
    ]
    confirmed = [confirmed_view(item) for item in chain.history(address)[:MAX_HISTORY]]
    return {
        **_account_view(state, _contract_names(state), address),
        "next_sequence": chain.next_sequence(address),
        "history": [*pending, *confirmed][:MAX_HISTORY],
    }


# -- between nodes ---------------------------------------------------------------------


def announce(node: Node, body: object) -> dict[str, Any]:
    """Accept another node as a peer, after checking that it follows the same rules."""
    url = require_str(read_fields(body, {"url"})["url"], "url", 200)
    return {"added": node.add_peer(url, permanent=False)}


def sync(node: Node, body: object) -> dict[str, Any]:
    """Return blocks for a node that is behind.

    The locator lists hashes of its chain from the tip downwards. The first one that is
    also on our chain is the point from which it needs our blocks.
    """
    node.require_connection()
    locator = read_fields(body, {"locator"})["locator"]
    if not isinstance(locator, list) or len(locator) > MAX_LOCATOR:
        raise SerializationError(f"locator must be a list of at most {MAX_LOCATOR} hashes")
    if not all(is_hex(item, 64) for item in locator):
        raise SerializationError("locator must only contain hashes of 64 hex digits")
    common = node.chain.common_height(locator)
    if common is None:
        raise RequestError(409, "no_common_block", "we do not even share the genesis block")
    chosen = blocks_after(node.chain, common)
    return {"start": common + 1, "blocks": [item.to_dict() for item in chosen]}


def submit_block(node: Node, body: object) -> dict[str, Any]:
    """Accept a block that another node has produced or passed on."""
    node.require_connection()
    fields = read_fields(body, {"block"}, {"sender"})
    received = Block.from_dict(fields["block"])
    sender = fields.get("sender")
    if sender is not None:
        require_str(sender, "sender", 200)
    try:
        result = node.submit_block(received, sender)
    except UnknownParentError as error:
        raise RequestError(
            422, error.code, f"{error}; a sender would let this node ask for it"
        ) from error
    return {"result": "syncing" if result is None else str(result)}
