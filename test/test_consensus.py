"""Consensus: how hard a block has to be, whose turn it is, and what a seal proves."""

from collections import Counter
from dataclasses import replace
from math import sqrt

import pytest

from blockchain_demo.block import Block, BlockHeader
from blockchain_demo.config import ChainConfig
from blockchain_demo.consensus import (
    SEED_DELAY,
    STAKE_DELAY,
    ProofOfStake,
    ProofOfWork,
    create_consensus,
    meets_difficulty,
)
from blockchain_demo.crypto import sign
from blockchain_demo.tree import BlockNode
from blockchain_demo.utils import MAX_INT, ZERO_HASH, hash_object

TARGET = 10_000
GENESIS_TIME = 1_000


def child(parent, timestamp, difficulty=1, validators=(), message=""):
    """A node that has never been validated: enough for rules that only read headers."""
    header = BlockHeader(
        height=parent.height + 1 if parent else 0,
        previous_hash=parent.block.hash if parent else ZERO_HASH,
        timestamp=timestamp,
        merkle_root=ZERO_HASH,
        state_root=ZERO_HASH,
        difficulty=difficulty,
        proposer="",
        message=message,
    )
    return BlockNode(Block(header, ()), parent, None, validators=validators)


def line(timestamps, difficulty=1, validators=()):
    """The last node of a chain whose blocks have these timestamps."""
    node = None
    for timestamp in timestamps:
        node = child(node, timestamp, difficulty, validators)
    return node


def pow_rules(**fields):
    return ProofOfWork(ChainConfig(target_block_time=TARGET, **fields))


# -- the difficulty --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("largest", "difficulty"),
    [
        (2**256 - 1, 1),
        (2**255 - 1, 2),
        ((2**256 - 1) // 3, 3),
        (2**252 - 1, 16),
        (2**240 - 1, 16**4),
        ((2**256 - 1) // 1_000, 1_000),
    ],
)
def test_a_hash_meets_the_difficulty_up_to_an_exact_limit(largest, difficulty):
    assert meets_difficulty(f"{largest:064x}", difficulty)
    if difficulty > 1:
        assert not meets_difficulty(f"{largest + 1:064x}", difficulty)
        assert not meets_difficulty(f"{largest:064x}", difficulty + 1)


def test_a_power_of_16_counts_leading_zeros():
    assert meets_difficulty("0000" + "f" * 60, 16**4)
    assert not meets_difficulty("0001" + "0" * 60, 16**4)


def test_the_configuration_chooses_the_rules(config, pos_config):
    assert type(create_consensus(config)) is ProofOfWork
    assert type(create_consensus(pos_config)) is ProofOfStake


def test_the_difficulty_never_changes_without_retargeting():
    rules = pow_rules(retarget_interval=0)
    # Blocks that come one millisecond after another would raise it otherwise.
    node = line(range(GENESIS_TIME, GENESIS_TIME + 12), difficulty=77)
    assert {rules.expected_difficulty(item) for item in node.ancestors()} == {77}


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (4 * TARGET, 1_000),  # right on time
        (2 * TARGET, 2_000),  # twice as fast, twice as hard
        (8 * TARGET, 500),
        (3 * TARGET, 1_333),  # rounded down
        (TARGET, 4_000),
        (TARGET - 2_000, 4_000),  # it would be 5,000, but that is too much at once
        (4, 4_000),
        (16 * TARGET, 250),
        (20 * TARGET, 250),  # it would be 200
        (10_000 * TARGET, 250),
    ],
)
def test_the_difficulty_follows_the_time_that_the_blocks_took(elapsed, expected):
    rules = pow_rules(retarget_interval=4)
    # Blocks 0 to 4 are slow, which must not matter for the window from 4 to 8.
    before = [0, 500_000, 900_000, 5_000_000, 6_000_000]
    last = before[-1] + elapsed
    node = line([*before, last - 3, last - 2, last - 1, last], difficulty=1_000)
    assert node.height == 8
    assert rules.expected_difficulty(node) == expected


def test_the_difficulty_only_changes_at_the_end_of_a_window():
    rules = pow_rules(retarget_interval=4)
    node = line(range(GENESIS_TIME, GENESIS_TIME + 13), difficulty=1_000)
    changed = [item.height for item in node.ancestors() if rules.expected_difficulty(item) != 1_000]
    assert changed == [12, 8, 4]


def test_the_first_window_ignores_the_age_of_the_genesis_block():
    """The genesis timestamp is a constant. Mining may begin years later."""
    rules = pow_rules(retarget_interval=4)
    start = GENESIS_TIME + 365 * 86_400_000
    on_time = [GENESIS_TIME, *(start + TARGET * number for number in range(4))]
    assert rules.expected_difficulty(line(on_time, difficulty=1_000)) == 1_000
    twice_as_fast = [GENESIS_TIME, *(start + TARGET // 2 * number for number in range(4))]
    assert rules.expected_difficulty(line(twice_as_fast, difficulty=1_000)) == 2_000


def test_the_smallest_window_works_too():
    rules = pow_rules(retarget_interval=2)
    # One gap, between blocks 1 and 2.
    assert rules.expected_difficulty(line([0, 99, 99 + 2 * TARGET], difficulty=1_000)) == 500
    # Two gaps, between blocks 2 and 4.
    times = [0, 99, 100, 101, 100 + TARGET]
    assert rules.expected_difficulty(line(times, difficulty=1_000)) == 2_000


@pytest.mark.parametrize("start", [1, 2, 3])
def test_the_difficulty_never_falls_below_1(start):
    rules = pow_rules(retarget_interval=2)
    assert rules.expected_difficulty(line([0, 1, 10**9], difficulty=start)) == 1


def test_the_difficulty_stays_within_the_integers_of_the_protocol():
    rules = pow_rules(retarget_interval=2)
    assert rules.expected_difficulty(line([0, 1, 2], difficulty=MAX_INT - 5)) == MAX_INT


def test_clocks_that_go_backwards_do_not_break_the_audit_of_a_bad_chain():
    rules = pow_rules(retarget_interval=2)
    assert rules.expected_difficulty(line([0, 500, 500], difficulty=100)) == 400
    assert rules.expected_difficulty(line([0, 500, 100], difficulty=100)) == 400


def test_a_proof_of_work_block_weighs_its_difficulty():
    assert pow_rules().weight(line([1], difficulty=65_536).block.header) == 65_536


# -- the seal in Proof of Work ----------------------------------------------------------


def test_the_seal_of_proof_of_work():
    rules, parent = pow_rules(), line([0])
    header = child(parent, 5, difficulty=4).block.header
    seals = [replace(header, nonce=nonce) for nonce in range(100)]
    good = [seal for seal in seals if int(seal.hash, 16) < 2**254]
    bad = [seal for seal in seals if int(seal.hash, 16) >= 2**254]
    assert good
    assert bad
    assert {rules.check_seal(seal, parent) for seal in good} == {None}
    refusal = ("bad_proof", "the block hash does not meet the difficulty")
    assert {rules.check_seal(seal, parent) for seal in bad} == {refusal}


@pytest.mark.parametrize("extra", [{"public_key": "02" * 33}, {"signature": "ab" * 64}])
def test_a_proof_of_work_block_has_no_signature(extra):
    rules, parent = pow_rules(), line([0])
    header = replace(child(parent, 5, difficulty=1).block.header, **extra)
    assert rules.check_seal(header, parent) == ("bad_seal", "Proof of Work blocks are not signed")


# -- the draw in Proof of Stake ---------------------------------------------------------


@pytest.fixture
def pos(pos_config):
    return ProofOfStake(pos_config)


def test_every_proof_of_stake_block_weighs_the_same(pos):
    parent = line([0], difficulty=1)
    assert pos.expected_difficulty(parent) == 1
    assert pos.weight(parent.block.header) == 1


def test_slots_start_one_block_time_after_the_parent(pos):
    parent = line([GENESIS_TIME])
    slots = {
        delay: pos.slot_of(parent, GENESIS_TIME + delay)
        for delay in (0, 4_999, 5_000, 9_999, 10_000, 50_000)
    }
    assert slots == {0: 0, 4_999: 0, 5_000: 1, 9_999: 1, 10_000: 2, 50_000: 10}


def test_the_winner_is_who_owns_the_drawn_coin(pos):
    """The same draw, done naively: one entry in a list for each staked coin."""
    parent = line([0], validators=(("A", 3), ("B", 1), ("C", 6)))
    coins = ["A"] * 3 + ["B"] + ["C"] * 6
    drawn = Counter()
    for slot in range(1, 200):
        seed = hash_object(["proof-of-stake", parent.block.hash, 1, slot])
        ticket = int(seed, 16) % 10
        assert pos.proposer(parent, slot) == coins[ticket]
        drawn[ticket] += 1
    assert len(drawn) == 10  # every coin was drawn, the first and the last included


def test_slots_are_won_in_proportion_to_the_stake(pos, pos_chain, alice, bob, charlie):
    genesis = pos_chain.validator.genesis
    draws = 4_000
    wins = Counter(pos.proposer(genesis, slot) for slot in range(1, draws + 1))
    assert set(wins) == {alice.address, bob.address, charlie.address}
    for person, share in ((alice, 0.6), (bob, 0.3), (charlie, 0.1)):
        four_deviations = 4 * sqrt(draws * share * (1 - share))
        assert abs(wins[person.address] - draws * share) < four_deviations


def test_stakes_take_part_in_the_draw_ten_blocks_later(pos):
    """Each block here has a different validator, named after its height."""
    node = None
    for height in range(25):
        node = child(node, height, validators=((f"since {height}", 1),))
    nodes = list(node.ancestors())[::-1]
    # The child of the block at height h is at height h + 1.
    seen = {parent.height + 1: pos.validators_for(parent)[0][0] for parent in nodes}
    assert STAKE_DELAY == 10
    assert {seen[height] for height in range(1, 11)} == {"since 0"}
    assert [seen[height] for height in (11, 12, 25)] == ["since 1", "since 2", "since 15"]
    assert pos.proposer(nodes[24], 1) == "since 15"


def test_the_draw_depends_on_the_hash_of_the_block_five_back(pos):
    assert SEED_DELAY == 5

    def winners(changed, length=9):
        """Who wins each slot after a chain with an unusual message in one block."""
        node = None
        for height in range(length):
            message = "changed" if height == changed else ""
            node = child(node, height, validators=(("A", 1), ("B", 1)), message=message)
        return [pos.proposer(node, slot) for slot in range(1, 65)]

    # The child is at height 9 and the seed is the hash of block 4. That hash also
    # depends on the blocks before it, but not on those after it.
    usual = winners(changed=None)
    assert [height for height in range(9) if winners(changed=height) != usual] == [0, 1, 2, 3, 4]
    # Near the start, the genesis block is the seed.
    early = winners(changed=None, length=4)
    assert [height for height in range(4) if winners(height, length=4) != early] == [0]


def test_each_height_and_each_slot_has_its_own_draw(pos):
    genesis = line([0], validators=(("A", 1), ("B", 1)))
    second = child(genesis, 1, validators=genesis.validators)
    first_draws = [pos.proposer(genesis, slot) for slot in range(1, 65)]
    assert set(first_draws) == {"A", "B"}
    assert [pos.proposer(second, slot) for slot in range(1, 65)] != first_draws


def test_the_turn_is_only_ours_when_we_win_the_open_slot(pos):
    parent = line([GENESIS_TIME], validators=(("A", 1), ("B", 1)))
    for delay in (0, 4_999):
        assert pos.next_turn(parent, ["A", "B"], GENESIS_TIME + delay) is None
    for slot in range(1, 20):
        now = GENESIS_TIME + 5_000 * slot + 123
        winner = pos.proposer(parent, slot)
        loser = "B" if winner == "A" else "A"
        assert pos.next_turn(parent, ["A", "B"], now) == (winner, now)
        assert pos.next_turn(parent, [winner], now) == (winner, now)
        assert pos.next_turn(parent, [loser], now) is None
        assert pos.next_turn(parent, [], now) is None


# -- the seal in Proof of Stake ---------------------------------------------------------


@pytest.fixture
def turn(pos, pos_chain, clock, alice, bob, charlie):
    """The genesis node, and a signed block of whoever wins slot 1."""
    parent = pos_chain.validator.genesis
    people = {person.address: person for person in (alice, bob, charlie)}
    now = clock.advance(5_000)
    winner = people[pos.proposer(parent, 1)]
    template = pos_chain.create_block_template(winner.address, public_key=winner.public_key)
    assert template.timestamp == now
    return parent, winner, template


def test_a_signed_block_in_its_slot_has_a_good_seal(pos, turn):
    parent, winner, template = turn
    block = pos.sign_block(template, winner.private_key)
    assert pos.check_seal(block.header, parent) is None
    # The signature is the seal: it is not part of what is signed.
    assert block.header.seal_hash == template.header.seal_hash
    assert block.hash != template.hash


def test_what_can_be_wrong_with_the_seal_of_a_validator(pos, turn, alice, bob):
    parent, winner, template = turn
    other = alice if winner != alice else bob
    block = pos.sign_block(template, winner.private_key)

    def problem(changed, signer=winner):
        if signer is not None:
            changed = pos.sign_block(changed, signer.private_key)
        return pos.check_seal(changed.header, parent)

    def edited(source, **fields):
        return replace(source, header=replace(source.header, **fields))

    not_signed = ("bad_seal", "the block is not signed")
    assert problem(template, signer=None) == not_signed
    assert problem(edited(template, public_key="")) == not_signed
    # Only a block that was built in Python can have a key that is not hexadecimal.
    assert problem(edited(template, public_key="no key")) == not_signed

    # The key of the thief, with their own name on it or not.
    assert problem(edited(template, public_key=other.public_key), signer=other) == (
        "bad_seal",
        "the block is signed by somebody other than its proposer",
    )
    stolen = edited(template, public_key=other.public_key, proposer=other.address)
    assert problem(stolen, signer=other) == (
        "bad_proposer",
        f"it was not the turn of {other.address} in slot 1",
    )

    no_match = ("bad_seal", "the signature of the proposer does not match the block")
    assert problem(template, signer=other) == no_match
    assert problem(edited(block, message="edited after it was signed"), signer=None) == no_match
    # A signature for something else, a transaction for instance, is not a seal.
    unprefixed = replace(
        template, header=replace(template.header, signature=sign_raw(winner, template))
    )
    assert problem(unprefixed, signer=None) == no_match

    assert problem(edited(block, nonce=1), signer=None) == (
        "bad_seal",
        "Proof of Stake blocks have no nonce",
    )
    early = edited(template, timestamp=parent.block.timestamp + 4_999)
    assert problem(early) == (
        "bad_proposer",
        "the block is earlier than the first slot after its parent",
    )


def sign_raw(wallet, block):
    """What a wallet would sign if seals did not have a prefix of their own."""
    return sign(wallet.private_key, block.header.seal_hash).hex()


# -- the tree ---------------------------------------------------------------------------


def test_nodes_know_their_ancestors_and_count_their_own_height():
    node = line([1, 2, 3, 4])
    assert [item.height for item in node.ancestors()] == [3, 2, 1, 0]
    assert node.ancestor_at(1).block.timestamp == 2
    assert node.ancestor_at(3) is node
    # A header that lies about its height must not confuse the rest of an audit.
    liar = Block(replace(node.block.header, height=500), ())
    assert BlockNode(liar, node, None).height == 4
