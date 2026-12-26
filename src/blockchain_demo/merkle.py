r"""Merkle trees: one hash that commits to a whole list.

A block header has to pin down every transaction of the block, yet stay small.
Hashing all of them in one go would do, but then proving that a single
transaction is in the block would need all the others. A Merkle tree hashes in
pairs instead, level by level, until one hash is left::

              root
             /    \
           ab      c        ab = H(1 || a || b)
          /  \     |        root = H(1 || ab || c)
         a    b    c        a, b, c = H(0 || transaction hash)

Changing any transaction changes the root. To prove that ``a`` belongs to it one
only needs ``b`` and ``c``: a block of 1000 transactions takes 10 hashes. That is
how a phone can check a payment without downloading the blockchain.

Two classic mistakes are avoided here.

**Leaves and inner nodes look different.** The hashed data starts with ``0x00``
for a leaf and with ``0x01`` for an inner node. Without that prefix an attacker
could present an inner node as if it were a leaf, and "prove" that the block
contains something nobody ever put in it (a second preimage of the root).

**A lone node moves up unchanged.** When a level has an odd number of nodes the
last one has no partner. Bitcoin pairs it with a copy of itself, so the lists
``[a, b, c]`` and ``[a, b, c, c]`` have the same root. An attacker could repeat
transactions of a valid block without changing its hash; nodes found the
altered block invalid, remembered its hash as bad, and then refused the genuine
block too. This is CVE-2012-2459. Without copies no two lists share a root.

The result is the same tree that Certificate Transparency uses (RFC 6962).
"""

from collections.abc import Iterable, Sequence
from typing import NamedTuple

from blockchain_demo.utils import is_hex, sha256

_LEAF_PREFIX = b"\x00"
_INNER_PREFIX = b"\x01"
_HASH_LENGTH = 64

_LEFT = "left"
_RIGHT = "right"


class ProofStep(NamedTuple):
    """One step on the way from a leaf up to the root.

    Attributes:
        side: ``"left"`` or ``"right"``, the side on which the *sibling* sits.
        hash: The hash of the sibling, 64 hex characters.
    """

    side: str
    hash: str


def merkle_root(leaves: Sequence[str]) -> str:
    """Return the root of the tree over ``leaves``.

    Args:
        leaves: Hashes of 64 lowercase hex characters. Their order matters.

    Returns:
        The root as 64 hex characters. An empty list gets the hash of no data at
        all, which no other list can have.

    Raises:
        ValueError: If a leaf is not such a hash.
    """
    level = _leaf_level(leaves)
    if not level:
        return sha256(b"").hex()
    while len(level) > 1:
        level = _next_level(level)
    return level[0].hex()


def merkle_proof(leaves: Sequence[str], index: int) -> list[ProofStep]:
    """Return the siblings that connect the leaf at ``index`` to the root.

    Args:
        leaves: The same hashes that were given to :func:`merkle_root`.
        index: Position of the leaf to prove, from 0.

    Returns:
        The steps from the bottom to the top. A level where the node has no
        partner adds no step, so the proof of an only leaf is empty.

    Raises:
        IndexError: If there is no leaf at ``index``. Negative numbers do not
            count from the end.
        ValueError: If a leaf is not a hash of 64 lowercase hex characters.
    """
    if not 0 <= index < len(leaves):
        raise IndexError(f"no leaf {index} in a tree of {len(leaves)}")
    proof = []
    level = _leaf_level(leaves)
    while len(level) > 1:
        # Pairs are (0, 1), (2, 3), ...: flipping the last bit finds the partner.
        sibling = index ^ 1
        if sibling < len(level):
            side = _LEFT if sibling < index else _RIGHT
            proof.append(ProofStep(side, level[sibling].hex()))
        level = _next_level(level)
        index //= 2
    return proof


def verify_merkle_proof(leaf: str, proof: Iterable[ProofStep], root: str) -> bool:
    """Tell whether ``proof`` shows that ``leaf`` is in the tree with this ``root``.

    The proof is only worth as much as the root: take the root from a block
    header that you trust, never from whoever sends the proof. A proof comes from
    a stranger, so a malformed one gives ``False`` and never an exception.

    Args:
        leaf: The hash to look for, 64 lowercase hex characters.
        proof: The result of :func:`merkle_proof`. Plain pairs work as well.
        root: The root to arrive at.
    """
    if not is_hex(leaf, _HASH_LENGTH):
        return False
    node = _leaf_node(leaf)
    try:
        for side, sibling in proof:
            if not is_hex(sibling, _HASH_LENGTH):
                return False
            if side == _LEFT:
                node = _inner_node(bytes.fromhex(sibling), node)
            elif side == _RIGHT:
                node = _inner_node(node, bytes.fromhex(sibling))
            else:
                return False
    except (TypeError, ValueError):  # not iterable, or a step that is not a pair
        return False
    return node.hex() == root


def _leaf_level(leaves: Sequence[str]) -> list[bytes]:
    # One loop and not two: a generator is empty the second time, and the result
    # would then be the root of the empty list.
    level = []
    for leaf in leaves:
        # bytes.fromhex() alone would accept capitals and spaces, and then lists
        # that are not equal would have the same root.
        if not is_hex(leaf, _HASH_LENGTH):
            raise ValueError("a leaf must be a hash of 64 lowercase hex characters")
        level.append(_leaf_node(leaf))
    return level


def _next_level(level: list[bytes]) -> list[bytes]:
    parents = [
        _inner_node(left, right) for left, right in zip(level[::2], level[1::2], strict=False)
    ]
    if len(level) % 2 == 1:
        parents.append(level[-1])  # promoted, not paired with a copy of itself
    return parents


def _leaf_node(leaf: str) -> bytes:
    return sha256(_LEAF_PREFIX + bytes.fromhex(leaf))


def _inner_node(left: bytes, right: bytes) -> bytes:
    return sha256(_INNER_PREFIX + left + right)
