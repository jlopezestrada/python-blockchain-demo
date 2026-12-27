"""Nodes of the block tree.

Blocks point to their parent, so all known blocks form a tree that grows from the
genesis block. "The chain" is just the path from the genesis block to the best
leaf. Two miners who find a block at the same time create two branches, and the
next block decides which one survives.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from blockchain_demo.block import Block
from blockchain_demo.state import Receipt, State


@dataclass(slots=True, eq=False)
class BlockNode:
    """A validated block, its place in the tree and the state it leads to.

    Attributes:
        block: The block.
        parent: Node of the previous block, or ``None`` for the genesis block.
        state: Ledger after the block. ``None`` once the block is so deep that no
            other branch can start there, to save memory.
        receipts: Outcome of each transaction, in block order.
        total_work: Sum of the work of the block and all its ancestors.
        validators: Stakes after the block. Only filled in Proof of Stake chains,
            and kept when the state is dropped.
        height: Position in the chain. It is counted from the genesis block and not
            read from the header, which may lie when a broken chain is audited.
    """

    block: Block
    parent: BlockNode | None = field(repr=False)
    state: State | None = field(repr=False)
    receipts: tuple[Receipt, ...] = field(repr=False, default=())
    total_work: int = 0
    validators: tuple[tuple[str, int], ...] = field(repr=False, default=())
    height: int = field(init=False)

    def __post_init__(self) -> None:
        self.height = 0 if self.parent is None else self.parent.height + 1

    def ancestor_at(self, height: int) -> BlockNode:
        """Return the ancestor at a height, which must not be above this node."""
        return next(node for node in self.ancestors() if node.height == height)

    def ancestors(self) -> Iterator[BlockNode]:
        """Iterate from this node, itself included, down to the genesis block."""
        node: BlockNode | None = self
        while node is not None:
            yield node
            node = node.parent
