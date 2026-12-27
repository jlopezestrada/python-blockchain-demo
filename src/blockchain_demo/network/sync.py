"""Synchronisation: how a node that is behind catches up.

It describes its own chain with a *locator*: the hashes of its latest blocks, then of
fewer and fewer older ones, down to the genesis block. The other node looks for the
first of them that is also on its own chain. That is where the two histories part, and
the blocks after it are the ones that are missing. Both halves of that conversation are
in this module.
"""

from __future__ import annotations

from collections.abc import Callable

from blockchain_demo.block import Block
from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.errors import InvalidBlockError, NetworkError
from blockchain_demo.network.client import SYNC_LIMIT, NodeClient

MAX_SYNC_SIZE = 8_000_000
"""Transaction bytes in one answer, so that it stays below what a client accepts."""


def blocks_after(chain: Blockchain, height: int) -> list[Block]:
    """Return the blocks that follow a height, as many as fit in one answer."""
    chosen: list[Block] = []
    size = 0
    for block in chain.blocks(height + 1, SYNC_LIMIT):
        size += block.size
        if chosen and size > MAX_SYNC_SIZE:
            break
        chosen.append(block)
    return chosen


def fetch_blocks(chain: Blockchain, client: NodeClient, is_wanted: Callable[[], bool]) -> int:
    """Ask another node for the blocks that a chain lacks, until there are no more.

    Every block is validated, so the other node cannot do worse than waste our time. It
    does not matter whether its blocks continue our chain or compete with it. A branch
    that competes is kept aside block by block, and the chain switches to it by itself
    once it has more work.

    Args:
        chain: The chain to complete.
        client: Connection to the other node.
        is_wanted: Asked before every request, to be able to stop.

    Returns:
        Number of new blocks.

    Raises:
        NetworkError: If the other node cannot be reached or sends an invalid block.
    """
    added = 0
    last: Block | None = None
    while is_wanted():
        locator = chain.locator()
        if last is not None:
            # The last block may still be on a side branch, which the locator of our own
            # chain does not mention. Without this, we would get the same blocks again.
            locator.insert(0, last.hash)
        blocks = client.sync(locator)
        if not blocks or (last is not None and blocks[-1].height <= last.height):
            break
        for block in blocks:
            try:
                added += chain.add_block(block) is not AddBlockResult.ALREADY_KNOWN
            except InvalidBlockError as error:
                raise NetworkError(f"{client.url} sent an invalid block: {error}") from error
        last = blocks[-1]
    return added
