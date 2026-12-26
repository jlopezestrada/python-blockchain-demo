import hashlib
from itertools import pairwise

import pytest

from blockchain_demo.merkle import ProofStep, merkle_proof, merkle_root, verify_merkle_proof


def h(data):
    return hashlib.sha256(data).digest()


def make_leaves(count):
    return [h(f"transaction {number}".encode()).hex() for number in range(count)]


def reference_root(entries):
    """Compute the tree hash by the recursive definition in RFC 6962, section 2.1."""
    if not entries:
        return h(b"")
    if len(entries) == 1:
        return h(b"\x00" + entries[0])
    split = 1
    while split * 2 < len(entries):
        split *= 2
    return h(b"\x01" + reference_root(entries[:split]) + reference_root(entries[split:]))


# --- Roots ----------------------------------------------------------------------


def test_reference_agrees_with_certificate_transparency():
    # The published test vectors have entries of other lengths than ours. They
    # show that the reference used below is right.
    entries = [
        bytes.fromhex(entry)
        for entry in (
            "",
            "00",
            "10",
            "2021",
            "3031",
            "40414243",
            "5051525354555657",
            "606162636465666768696a6b6c6d6e6f",
        )
    ]
    roots = [
        "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
        "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
        "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
        "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
        "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
        "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
        "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
        "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
    ]
    assert [reference_root(entries[: size + 1]).hex() for size in range(8)] == roots


@pytest.mark.parametrize("size", range(34))
def test_root_matches_the_reference(size):
    leaves = make_leaves(size)
    assert merkle_root(leaves) == reference_root([bytes.fromhex(leaf) for leaf in leaves]).hex()


def test_small_trees_by_hand():
    a, b, c = make_leaves(3)
    leaf_a, leaf_b, leaf_c = (h(b"\x00" + bytes.fromhex(leaf)) for leaf in (a, b, c))
    assert merkle_root([]) == hashlib.sha256(b"").hexdigest()
    assert merkle_root([a]) == leaf_a.hex()
    ab = h(b"\x01" + leaf_a + leaf_b)
    assert merkle_root([a, b]) == ab.hex()
    assert merkle_root([a, b, c]) == h(b"\x01" + ab + leaf_c).hex()


def test_root_accepts_any_sequence_and_does_not_change_it():
    leaves = make_leaves(5)
    copy = list(leaves)
    assert merkle_root(tuple(leaves)) == merkle_root(leaves)
    assert leaves == copy


def test_root_of_a_generator_is_not_the_root_of_the_empty_list():
    # A generator can be read only once. The type hints ask for a sequence, but
    # nothing enforces them in an interactive session.
    leaves = make_leaves(5)
    assert merkle_root(leaf for leaf in leaves) == merkle_root(leaves)
    assert merkle_root(iter([])) == merkle_root([])


def test_root_commits_to_content_order_and_length():
    leaves = make_leaves(9)
    root = merkle_root(leaves)
    for index in range(9):
        changed = list(leaves)
        changed[index] = "0" * 64
        assert merkle_root(changed) != root
        assert merkle_root(leaves[:index] + leaves[index + 1 :]) != root
    for index in range(8):
        swapped = list(leaves)
        swapped[index], swapped[index + 1] = swapped[index + 1], swapped[index]
        assert merkle_root(swapped) != root
    assert len({merkle_root(leaves[:size]) for size in range(10)}) == 10


@pytest.mark.parametrize(
    "bad", ["", "ab", "g" * 64, "A" * 64, " " * 64, "0" * 63, "0" * 65, None, 5]
)
def test_malformed_leaves_are_refused(bad):
    good = make_leaves(2)
    with pytest.raises(ValueError, match="64 lowercase hex"):
        merkle_root([*good, bad])
    with pytest.raises(ValueError, match="64 lowercase hex"):
        merkle_proof([*good, bad], 0)


# --- Proofs ---------------------------------------------------------------------


@pytest.mark.parametrize("size", range(34))
def test_proofs_for_every_leaf(size):
    leaves = make_leaves(size)
    root = merkle_root(leaves)
    for index, leaf in enumerate(leaves):
        proof = merkle_proof(leaves, index)
        assert len(proof) <= (size - 1).bit_length()
        assert verify_merkle_proof(leaf, proof, root)
        # The proof is for this leaf and this tree only.
        assert not verify_merkle_proof(leaves[index - 1] if size > 1 else "0" * 64, proof, root)
        assert not verify_merkle_proof(leaf, proof, merkle_root([*leaves, "0" * 64]))
    for index in (-1, size, size + 1):
        with pytest.raises(IndexError, match="no leaf"):
            merkle_proof(leaves, index)


def test_every_change_to_a_proof_is_noticed():
    leaves = make_leaves(13)
    root = merkle_root(leaves)
    for index, leaf in enumerate(leaves):
        proof = merkle_proof(leaves, index)
        for position, (side, sibling) in enumerate(proof):
            other_side = "right" if side == "left" else "left"
            replacements = [
                [],
                [ProofStep(other_side, sibling)],
                [ProofStep(side, "0" * 64)],
                [ProofStep(side, sibling)] * 2,
            ]
            for replacement in replacements:
                changed = proof[:position] + replacement + proof[position + 1 :]
                assert not verify_merkle_proof(leaf, changed, root)
        for position, (below, above) in enumerate(pairwise(proof)):
            reordered = [*proof[:position], above, below, *proof[position + 2 :]]
            assert not verify_merkle_proof(leaf, reordered, root)


def test_sides_name_the_place_of_the_sibling():
    leaves = make_leaves(3)
    nodes = [h(b"\x00" + bytes.fromhex(leaf)).hex() for leaf in leaves]
    assert merkle_proof(leaves, 0) == [("right", nodes[1]), ("right", nodes[2])]
    assert merkle_proof(leaves, 1) == [("left", nodes[0]), ("right", nodes[2])]
    # The lone third leaf is promoted, so its first level adds no step.
    assert merkle_proof(leaves, 2) == [("left", merkle_root(leaves[:2]))]


def test_a_proof_survives_a_trip_through_json():
    leaves = make_leaves(6)
    as_lists = [list(step) for step in merkle_proof(leaves, 4)]
    assert verify_merkle_proof(leaves[4], as_lists, merkle_root(leaves))
    assert verify_merkle_proof(leaves[4], iter(as_lists), merkle_root(leaves))


LEAVES = make_leaves(2)
ROOT = merkle_root(LEAVES)
SIBLING = merkle_proof(LEAVES, 0)[0].hash


@pytest.mark.parametrize(
    "proof",
    [
        None,
        5,
        "left",
        [None],
        [5],
        [()],
        [("right",)],
        [("right", SIBLING, "extra")],
        [("right", None)],
        [("right", 5)],
        [("right", "")],
        [("right", "zz" * 32)],
        [("right", SIBLING.upper())],
        [("up", SIBLING)],
        [(None, SIBLING)],
        [([], SIBLING)],
        [{"side": "right", "hash": SIBLING}],
        {"right": SIBLING},
    ],
)
def test_malformed_proofs_are_rejected(proof):
    assert verify_merkle_proof(LEAVES[0], [("right", SIBLING)], ROOT)
    assert verify_merkle_proof(LEAVES[0], proof, ROOT) is False


@pytest.mark.parametrize("junk", [None, 5, "", "ab", b"ab", [], ROOT.upper(), ROOT + "\n"])
def test_malformed_leaf_or_root_is_rejected(junk):
    proof = merkle_proof(LEAVES, 0)
    assert verify_merkle_proof(LEAVES[0], proof, ROOT)
    assert verify_merkle_proof(junk, proof, ROOT) is False
    assert verify_merkle_proof(LEAVES[0], proof, junk) is False


def test_nothing_is_in_the_empty_tree():
    empty = merkle_root([])
    assert not verify_merkle_proof("0" * 64, [], empty)
    assert not verify_merkle_proof(empty, [], empty)


# --- Attacks --------------------------------------------------------------------


def test_an_inner_node_cannot_pass_for_a_leaf():
    # Second preimage: drop the lowest level of the tree and claim that the inner
    # nodes above it are the leaves.
    leaves = make_leaves(4)
    root = merkle_root(leaves)
    inner = [merkle_root(leaves[:2]), merkle_root(leaves[2:])]
    assert merkle_root(inner) != root

    shortened = merkle_proof(leaves, 0)[1:]
    assert shortened == [("right", inner[1])]
    assert not verify_merkle_proof(inner[0], shortened, root)
    assert not verify_merkle_proof(root, [], root)

    # Without the prefixes the attack works, which is why they are there.
    def naive_root(level):
        if len(level) == 1:
            return level[0]
        half = len(level) // 2
        return h(bytes.fromhex(naive_root(level[:half]) + naive_root(level[half:]))).hex()

    naive_inner = [naive_root(leaves[:2]), naive_root(leaves[2:])]
    assert naive_root(naive_inner) == naive_root(leaves)


@pytest.mark.parametrize("size", range(1, 34))
def test_repeating_the_last_leaves_changes_the_root(size):
    # CVE-2012-2459: with Bitcoin's rule [a, b, c] and [a, b, c, c] share a root.
    leaves = make_leaves(size)
    root = merkle_root(leaves)
    for repeated in range(1, size + 1):
        assert merkle_root(leaves + leaves[-repeated:]) != root


def test_equal_leaves_are_allowed():
    leaf = make_leaves(1)[0]
    roots = {merkle_root([leaf] * size) for size in range(1, 20)}
    assert len(roots) == 19
    leaves = [leaf] * 7
    assert all(
        verify_merkle_proof(leaf, merkle_proof(leaves, i), merkle_root(leaves)) for i in range(7)
    )
