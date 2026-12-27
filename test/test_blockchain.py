"""The chain as a whole: producing blocks, choosing between branches, remembering."""

import logging
import random
import threading
from collections import Counter
from contextlib import suppress
from dataclasses import replace

import pytest

from blockchain_demo import blockchain
from blockchain_demo.block import Block
from blockchain_demo.blockchain import MAX_REORG_DEPTH, AddBlockResult, Blockchain
from blockchain_demo.consensus import meets_difficulty
from blockchain_demo.contracts.assembler import assemble
from blockchain_demo.contracts.library import EXAMPLES
from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import (
    BlockchainError,
    ContractError,
    InvalidBlockError,
    InvalidTransactionError,
    MiningError,
    SerializationError,
    StorageError,
    UnknownParentError,
)
from blockchain_demo.merkle import verify_merkle_proof
from blockchain_demo.mining import search
from blockchain_demo.state import Account
from blockchain_demo.storage import BlockStore
from blockchain_demo.transaction import Transaction
from blockchain_demo.wallet import Wallet

EXTENDED, SIDE_BRANCH = AddBlockResult.EXTENDED, AddBlockResult.SIDE_BRANCH
REORGANISED, ALREADY_KNOWN = AddBlockResult.REORGANISED, AddBlockResult.ALREADY_KNOWN

MINER = Wallet.from_demo_name("miner")
RIVAL = Wallet.from_demo_name("rival")


def fingerprint(chain):
    """Everything that must stay the same when nothing is supposed to happen."""
    return (
        [block.hash for block in chain.chain],
        chain.total_work,
        chain.state.root(),
        [transaction.hash for transaction in chain.pending_transactions()],
        [block.hash for block in chain.side_blocks()],
    )


def hashes(items):
    return [item.hash for item in items]


def mine(chain, count=1, miner=MINER, message=""):
    return [chain.mine_block(miner.address, message=message) for _ in range(count)]


def give(chain, blocks):
    return [chain.add_block(block) for block in blocks]


@pytest.fixture
def twin(config, clock):
    """Another node of the same network that has not heard of anybody yet."""
    return Blockchain(config, clock=clock)


# -- reading ---------------------------------------------------------------------------


def test_a_new_chain_only_has_the_genesis_block(chain, config, alice, charlie):
    genesis = chain.genesis
    assert genesis.height == 0
    assert chain.chain == [genesis]
    assert chain.tip == chain.last_block() == genesis
    assert (chain.height, chain.total_work) == (0, 0)
    assert chain.chain_id == config.chain_id
    assert chain.balance_of(alice.address) == 1_000
    assert chain.account(charlie.address) == Account(balance=1_000)
    assert chain.side_blocks() == chain.pending_transactions() == chain.contracts() == []
    assert chain.receipts(genesis.hash) == ()
    assert chain.is_chain_valid()


def test_the_default_configuration_is_that_of_the_demonstration():
    assert Blockchain().config.leading_zeros == 4


def test_a_payment_from_the_pool_to_the_ledger(chain, alice, bob):
    payment = alice.transfer(chain, bob.address, 30, fee=2)
    assert chain.add_transaction(payment) is True
    assert chain.pending_transactions() == [payment]
    assert chain.find_transaction(payment.hash) is None  # no confirmation yet
    assert chain.balance_of(bob.address) == 1_000

    block = chain.mine_block(MINER.address, message="first!")
    assert chain.tip is block is chain.tip_node.block
    assert block.header.message == "first!"
    assert block.proposer == MINER.address
    assert meets_difficulty(block.hash, 16)
    assert block.transactions[1:] == (payment,)
    assert chain.pending_transactions() == []
    assert chain.account(alice.address) == Account(balance=968, sequence=1)
    assert chain.balance_of(bob.address) == 1_030
    assert chain.balance_of(MINER.address) == 52
    assert chain.state.root() == block.header.state_root


def test_blocks_can_be_found_by_height_and_by_hash(chain):
    blocks = [chain.genesis, *mine(chain, 5)]
    assert [chain.block_at(height) for height in range(-1, 7)] == [None, *blocks, None]
    assert chain.blocks(2, 3) == blocks[2:5]
    assert chain.blocks(4, 100) == blocks[4:]
    assert chain.blocks(-3, 2) == blocks[:2]
    assert chain.blocks(6, 10) == []
    assert all(chain.get_block(block.hash) is block for block in blocks)
    assert chain.get_block("0" * 64) is None
    assert chain.receipts("0" * 64) == ()
    assert all(chain.is_on_chain(block) for block in blocks)


def test_the_list_of_blocks_is_a_copy(chain):
    chain.chain.clear()
    chain.state.credit(MINER.address, 1_000_000)
    assert chain.height == 0
    assert chain.balance_of(MINER.address) == 0


def test_confirmations_grow_with_every_block(chain, alice, bob):
    payment = alice.transfer(chain, bob.address, 1)
    chain.add_transaction(payment)
    (block,) = mine(chain)
    for confirmations in (1, 2, 3):
        found = chain.find_transaction(payment.hash)
        assert (found.transaction, found.block, found.position) == (payment, block, 1)
        assert found.receipt == chain.receipts(block.hash)[1]
        assert found.confirmations == confirmations
        mine(chain)
    reward = chain.find_transaction(block.transactions[0].hash)
    assert (reward.position, reward.transaction.recipient) == (0, MINER.address)


def test_the_history_of_an_address_starts_with_the_latest(chain, alice, bob, charlie):
    first = alice.transfer(chain, bob.address, 1, fee=1)
    chain.add_transaction(first)
    second = bob.transfer(chain, charlie.address, 2, fee=2)
    chain.add_transaction(second)
    mine(chain)
    third = charlie.transfer(chain, alice.address, 3)
    chain.add_transaction(third)
    mine(chain, miner=bob)

    def names(address):
        return [item.transaction for item in chain.history(address)]

    assert names(alice.address) == [third, first]
    # The better fee comes first in the block, hence last in the history.
    assert names(bob.address) == [chain.tip.transactions[0], first, second]
    assert names(charlie.address) == [third, second]
    assert names(RIVAL.address) == []
    assert [item.confirmations for item in chain.history(alice.address)] == [1, 2]


def test_a_proof_that_a_payment_is_in_the_chain(chain, alice, bob):
    for amount in (1, 2, 3, 4):
        chain.add_transaction(alice.transfer(chain, bob.address, amount))
    (block,) = mine(chain)
    for transaction in block.transactions:
        proof = chain.prove_transaction(transaction.hash)
        assert proof.transaction_hash == transaction.hash
        assert proof.header == block.header
        assert verify_merkle_proof(transaction.hash, proof.steps, block.header.merkle_root)
        assert not verify_merkle_proof("0" * 64, proof.steps, block.header.merkle_root)
    assert chain.prove_transaction("0" * 64) is None


# -- contracts -------------------------------------------------------------------------


@pytest.fixture
def counter(chain, alice):
    """The address of a counter contract in ``chain``, which has been used once."""
    deployment = alice.deploy(chain, "counter", EXAMPLES["counter"].code)
    chain.add_transaction(deployment)
    mine(chain)
    address = contract_address(deployment.hash)
    chain.add_transaction(alice.call(chain, address, "increment"))
    mine(chain)
    return address


def test_a_contract_lives_in_the_chain(chain, counter, alice, bob):
    assert [contract.address for contract in chain.contracts()] == [counter]
    assert chain.contract(counter).creator == alice.address
    assert chain.contract(counter).storage == {"count": 1}
    with pytest.raises(ContractError, match="there is no contract at"):
        chain.contract(contract_address("a" * 64))
    kinds = [str(item.transaction.type) for item in chain.history(counter)]
    assert kinds == ["call", "deploy"]


def test_a_dry_run_changes_nothing(chain, counter, bob, clock):
    before = fingerprint(chain)
    steps = []
    result = chain.dry_run(counter, "increment", caller=bob.address, trace=steps.append)
    assert (result.return_value, result.storage) == (2, {"count": 2})
    assert [step.instruction for step in steps][-2:] == [("LOG", "incremented"), ("RETURN",)]
    assert chain.dry_run(counter, "get").return_value == 1
    refused = chain.dry_run(counter, "get", caller=bob.address, amount=5)
    assert refused.error == "this contract does not accept coins"
    assert fingerprint(chain) == before


def test_a_dry_run_sees_the_next_block_and_a_caller(chain, clock, alice, bob):
    code = assemble(
        'CALLER\nPUSH " "\nHEIGHT\nPUSH " "\nTIMESTAMP\nCONCAT\nCONCAT\nCONCAT\nCONCAT\nRETURN'
    )
    deployment = alice.deploy(chain, "world", code)
    chain.add_transaction(deployment)
    mine(chain)
    address = contract_address(deployment.hash)
    now = clock.advance(5_000)
    assert chain.dry_run(address).return_value == f"{address} 2 {now}"
    seen = chain.dry_run(address, caller=bob.address).return_value
    assert seen == f"{bob.address} 2 {now}"


def test_a_dry_run_checks_what_it_is_given(chain, counter, bob):
    for args in ((1.5,), (-1,), ("x" * 257,), (1,) * 17):
        with pytest.raises(SerializationError):
            chain.dry_run(counter, *args)
    for amount in (-1, "5", 1.0):
        with pytest.raises(SerializationError, match="amount must be"):
            chain.dry_run(counter, "get", caller=bob.address, amount=amount)
    with pytest.raises(InvalidTransactionError, match="the caller only has 1000 coins"):
        chain.dry_run(counter, "get", caller=bob.address, amount=1_001)
    with pytest.raises(ContractError):
        chain.dry_run(bob.address, "get")


# -- accepting transactions ------------------------------------------------------------


def test_the_same_transaction_is_only_accepted_once(chain, alice, bob):
    payment = alice.transfer(chain, bob.address, 5)
    assert chain.add_transaction(payment) is True
    assert chain.add_transaction(Transaction.from_dict(payment.to_dict())) is False
    assert chain.pending_transactions() == [payment]
    mine(chain)
    with pytest.raises(InvalidTransactionError, match="sequence number 0 was already used"):
        chain.add_transaction(payment)


def test_the_next_sequence_counts_what_is_pending(chain, alice, bob):
    assert chain.next_sequence(alice.address) == 0
    for expected in (1, 2):
        chain.add_transaction(alice.transfer(chain, bob.address, 5))
        assert chain.next_sequence(alice.address) == expected
    mine(chain)
    assert chain.next_sequence(alice.address) == 2
    assert chain.next_sequence(bob.address) == 0


def test_a_bad_transaction_does_not_get_into_the_pool(chain, alice, bob, pos_chain):
    good = alice.transfer(chain, bob.address, 5)
    nowhere = contract_address("a" * 64)
    cases = [
        (replace(good, amount=6), "the signature does not match the transaction"),
        (alice.transfer(chain, bob.address, 1_001), "the sender has 1000 coins"),
        (alice.transfer(pos_chain, bob.address, 5), "the transaction is for chain 'test-pos-"),
        (alice.call(chain, nowhere, "x"), f"there is no contract at {nowhere}"),
        (alice.stake(chain, 5), "staking needs a Proof of Stake chain"),
        (chain.mine_block(MINER.address).transactions[0], "only the producer of a block can"),
    ]
    before = fingerprint(chain)
    for transaction, message in cases:
        with pytest.raises(InvalidTransactionError) as refusal:
            chain.add_transaction(transaction)
        assert str(refusal.value).startswith(message)
    assert fingerprint(chain) == before


def test_junk_is_refused_before_its_signature_is_verified(chain, alice, bob, monkeypatch):
    def refuse(_):
        raise AssertionError("this is expensive")

    payment = alice.transfer(chain, bob.address, 5_000)
    monkeypatch.setattr(Transaction, "check", refuse)
    with pytest.raises(InvalidTransactionError, match="the sender has 1000 coins"):
        chain.add_transaction(payment)


def test_a_transaction_that_fails_when_tried_pushes_nobody_out(chain, alice, bob, charlie):
    """Otherwise anybody could empty a full pool with promises of high fees."""
    chain.mempool.max_size = 2
    pending = [
        bob.transfer(chain, alice.address, 1, fee=1),
        charlie.transfer(chain, alice.address, 1, fee=1),
    ]
    for payment in pending:
        chain.add_transaction(payment)
    bad = alice.call(chain, contract_address("a" * 64), "x", fee=500)
    with pytest.raises(InvalidTransactionError, match="there is no contract"):
        chain.add_transaction(bad)
    assert chain.pending_transactions() == pending

    # The same goes for an older payment of the same sender.
    bad = bob.call(chain, contract_address("a" * 64), "x", fee=500, sequence=0)
    with pytest.raises(InvalidTransactionError, match="there is no contract"):
        chain.add_transaction(bad)
    assert chain.pending_transactions() == pending


def test_a_transaction_that_waits_for_another_is_not_tried_yet(chain, alice, bob):
    """Its turn comes after the deployment that is still pending."""
    deployment = alice.deploy(chain, "counter", EXAMPLES["counter"].code)
    chain.add_transaction(deployment)
    address = contract_address(deployment.hash)
    call = alice.call(chain, address, "increment")
    assert chain.add_transaction(call)
    (block,) = mine(chain)
    assert call in block.transactions
    assert chain.contract(address).storage == {"count": 1}


# -- preparing a block -----------------------------------------------------------------


def test_the_template_takes_the_best_fees_that_fit(config, clock, alice, bob, charlie):
    chain = Blockchain(replace(config, max_block_transactions=3), clock=clock)
    first = alice.transfer(chain, bob.address, 1, fee=1)
    chain.add_transaction(first)
    second = alice.transfer(chain, bob.address, 1, fee=9)  # has to wait for the first
    chain.add_transaction(second)
    cheap = bob.transfer(chain, alice.address, 1)
    chain.add_transaction(cheap)
    good = charlie.transfer(chain, alice.address, 1, fee=5)
    chain.add_transaction(good)
    template = chain.create_block_template(MINER.address)
    assert template.transactions[1:] == (good, first, second)
    assert template.transactions[0].amount == 50 + 5 + 1 + 9
    mine(chain, 2)
    assert chain.tip.transactions[1:] == (cheap,)


def test_preparing_a_block_does_not_change_the_chain(chain, alice, bob):
    chain.add_transaction(alice.transfer(chain, bob.address, 1))
    before = fingerprint(chain)
    template = chain.create_block_template(MINER.address, message="maybe")
    assert (template.height, template.nonce) == (1, 0)
    assert fingerprint(chain) == before
    # Two templates in a row are the same block: nothing was used up.
    assert chain.create_block_template(MINER.address, message="maybe") == template


def test_the_timestamp_of_a_block(chain, clock):
    (block,) = mine(chain)
    assert block.timestamp == clock.now
    # The clock has not moved, or has even been set back: time still goes on.
    assert mine(chain)[0].timestamp == clock.now + 1
    clock.advance(-3_000)
    assert mine(chain)[0].timestamp == block.timestamp + 2
    clock.advance(120_000)
    assert mine(chain)[0].timestamp == clock.now
    chosen = chain.create_block_template(MINER.address, timestamp=clock.now + 77)
    assert chosen.timestamp == clock.now + 77
    # A clock that is far behind the chain makes our own blocks look like the future.
    clock.advance(-60_000)
    with pytest.raises(InvalidBlockError) as refusal:
        mine(chain)
    assert refusal.value.code == "too_early"


def test_a_transaction_that_has_become_impossible_is_dropped(chain, alice, bob, caplog):
    """The second one is not tried when it arrives, because it is not next in line."""
    nowhere = contract_address("a" * 64)
    chain.add_transaction(alice.transfer(chain, bob.address, 1))
    bad = alice.call(chain, nowhere, "x")
    chain.add_transaction(bad)
    later = alice.transfer(chain, bob.address, 3, fee=100)
    chain.add_transaction(later)
    chain.add_transaction(bob.transfer(chain, alice.address, 7))
    with caplog.at_level(logging.INFO):
        (block,) = mine(chain)
    assert [transaction.amount for transaction in block.transactions[1:]] == [1, 7]
    assert f"Dropping transaction {bad.hash[:12]}: there is no contract at {nowhere}" in caplog.text
    # The one after it cannot be executed either, but it may still be: it stays.
    assert chain.pending_transactions() == [later]
    assert chain.next_sequence(alice.address) == 1
    chain.add_transaction(alice.transfer(chain, bob.address, 2))
    (block,) = mine(chain)
    assert [transaction.amount for transaction in block.transactions[1:]] == [2, 3]


@pytest.mark.parametrize("limit", ["MAX_BLOCK_SIZE", "MAX_BLOCK_GAS"])
def test_a_full_block_leaves_the_rest_for_the_next_one(
    chain, counter, alice, bob, charlie, monkeypatch, limit
):
    """A big transaction that does not fit must not keep smaller ones out."""
    calls = [
        alice.call(chain, counter, "increment", fee=30),
        bob.call(chain, counter, *(["increment"] * 16), fee=20),
    ]
    for call in calls:
        chain.add_transaction(call)
    after_big = bob.transfer(chain, alice.address, 1, fee=15)
    chain.add_transaction(after_big)
    small = charlie.transfer(chain, alice.address, 1)
    chain.add_transaction(small)
    assert small.size < calls[1].size
    room = {
        "MAX_BLOCK_SIZE": calls[0].size + calls[1].size + 1_000,  # the reward needs some
        "MAX_BLOCK_GAS": 3_000 + 2_000,  # what their fees pay for
    }[limit]
    with monkeypatch.context() as patch:
        patch.setattr(blockchain, limit, room)
        template = chain.create_block_template(MINER.address)
        # With exactly this much room both calls get in, and with less only one.
        assert template.transactions[1:3] == tuple(calls)
        patch.setattr(blockchain, limit, room - 1)
        template = chain.create_block_template(MINER.address)
        assert template.transactions[1:] == (calls[0], small)
    mine(chain)
    assert chain.pending_transactions() == []


# -- mining ----------------------------------------------------------------------------


def test_a_search_can_be_abandoned(chain):
    stop = threading.Event()
    stop.set()
    before = fingerprint(chain)
    assert chain.mine_block(MINER.address, stop=stop) is None
    assert fingerprint(chain) == before


def test_the_ledger_stays_usable_during_the_search(chain, alice, bob):
    """Another thread sends a payment and reads the chain while this one mines."""
    payment = alice.transfer(chain, bob.address, 5)
    seen = []

    def use_the_ledger(_):
        thread = threading.Thread(
            target=lambda: seen.append((chain.add_transaction(payment), chain.height))
        )
        thread.start()
        thread.join(5)

    block = chain.mine_block(MINER.address, on_progress=use_the_ledger)
    assert seen[0] == (True, 0)
    assert len(block.transactions) == 1  # too late for this block
    assert chain.pending_transactions() == [payment]


def test_somebody_else_can_be_faster(chain, twin):
    """The proof of work is valid, but by then the block has a rival that came first."""
    (rival,) = mine(twin, miner=RIVAL)
    block = chain.mine_block(MINER.address, on_progress=lambda _: chain.add_block(rival))
    assert chain.tip == rival
    assert chain.side_blocks() == [block]
    assert not chain.is_on_chain(block)
    assert chain.balance_of(MINER.address) == 0


def test_mining_with_several_processes(chain, caplog):
    with caplog.at_level(logging.DEBUG, logger="blockchain_demo.blockchain"):
        block = chain.mine_block(MINER.address, workers=2)
    assert chain.tip is block
    assert meets_difficulty(block.hash, 16)
    assert f"Mined block 1 with nonce {block.nonce} after" in caplog.text


@pytest.mark.parametrize(
    ("miner", "message", "code"),
    [("nobody", "", "bad_proposer"), (MINER.address, "x" * 101, "malformed")],
)
def test_nobody_works_on_a_block_that_would_be_refused(chain, miner, message, code, monkeypatch):
    before = fingerprint(chain)
    monkeypatch.setattr(blockchain, "search", None)
    with pytest.raises(InvalidBlockError) as refusal:
        chain.mine_block(miner, message=message)
    assert refusal.value.code == code
    assert fingerprint(chain) == before


def test_each_consensus_has_its_own_way_to_make_blocks(chain, pos_chain, alice):
    with pytest.raises(MiningError, match="uses Proof of Stake"):
        pos_chain.mine_block(alice.address)
    with pytest.raises(MiningError, match="uses Proof of Work"):
        chain.forge_block([alice])


# -- Proof of Stake --------------------------------------------------------------------


def forge(chain, clock, wallets, slots=1):
    """Let slots go by until one of the wallets has produced ``slots`` blocks."""
    blocks = []
    while len(blocks) < slots:
        clock.advance(chain.config.target_block_time)
        block = chain.forge_block(wallets)
        if block is not None:
            blocks.append(block)
    return blocks


def test_validators_produce_blocks_in_their_turns(pos_chain, clock, alice, bob, charlie):
    people = [alice, bob, charlie]
    clock.now = pos_chain.genesis.timestamp + 4_999
    assert pos_chain.forge_block(people) is None  # the first slot has not begun
    clock.now += 1
    winner = pos_chain.validator.consensus.proposer(pos_chain.validator.genesis, 1)
    losers = [person for person in people if person.address != winner]
    assert pos_chain.forge_block(losers) is None
    assert pos_chain.forge_block([]) is None
    block = pos_chain.forge_block(people, message="my turn")
    assert pos_chain.tip is block
    assert (block.proposer, block.timestamp) == (winner, clock.now)
    assert (block.nonce, block.header.message) == (0, "my turn")
    assert pos_chain.balance_of(winner) == 1_050
    assert pos_chain.forge_block(people) is None  # one block per slot

    # If the winner of a slot is absent, somebody else gets the next one.
    forge(pos_chain, clock, losers, slots=3)
    assert pos_chain.total_work == pos_chain.height == 4
    assert pos_chain.is_chain_valid()


def test_a_new_stake_has_to_wait_ten_blocks(pos_config, clock, alice, bob):
    """With 99.9% of the stake, Bob wins at once as soon as he takes part in the draw."""
    config = replace(pos_config, stakes={alice.address: 1})
    chain = Blockchain(config, clock=clock)
    chain.add_transaction(bob.stake(chain, 999))
    chain.add_transaction(bob.transfer(chain, alice.address, 1))
    forge(chain, clock, [alice])
    assert chain.account(bob.address) == Account(balance=0, sequence=2, stake=999)
    makers = []
    for _ in range(12):
        clock.advance(5_000)
        makers.append(chain.forge_block([alice, bob]).proposer)
    # Blocks 2 to 10 use the stakes from the genesis block, block 11 those of block 1.
    assert makers[:9] == [alice.address] * 9
    assert makers[9:] == [bob.address] * 3


def test_a_validator_that_leaves_takes_part_for_ten_more_blocks(pos_config, clock, alice, bob):
    chain = Blockchain(
        replace(pos_config, stakes={alice.address: 1, bob.address: 999}), clock=clock
    )
    chain.add_transaction(bob.unstake(chain, 999))
    forge(chain, clock, [bob])
    assert chain.account(bob.address).stake == 0
    clock.advance(5_000)
    assert chain.forge_block([bob]) is not None  # no stake, and still in the draw
    while chain.height < 10:
        forge(chain, clock, [alice, bob])
    # From block 11 on, every slot belongs to the only validator that is left.
    for _ in range(3):
        clock.advance(5_000)
        assert chain.forge_block([bob]) is None
        assert chain.forge_block([alice]) is not None
    with pytest.raises(InvalidTransactionError, match="the last validator cannot leave"):
        chain.add_transaction(alice.unstake(chain, 1))
    assert chain.is_chain_valid()


def test_the_longest_proof_of_stake_branch_wins(pos_config, clock, alice, bob, charlie):
    people = [alice, bob, charlie]
    here, there = (Blockchain(pos_config, clock=clock) for _ in range(2))
    clock.now += 100_000
    ours = forge(here, clock, people, slots=2)
    theirs = forge(there, clock, people, slots=3)
    assert give(there, ours) == [SIDE_BRANCH, SIDE_BRANCH]
    assert give(here, theirs) == [SIDE_BRANCH, SIDE_BRANCH, REORGANISED]
    assert here.chain == there.chain
    assert here.is_chain_valid()


# -- choosing between branches ---------------------------------------------------------


def test_what_can_happen_to_a_valid_block(chain, twin):
    ours, theirs = mine(chain, 2), mine(twin, 3, miner=RIVAL)
    copy = Blockchain(chain.config, clock=chain._clock)
    assert give(copy, ours) == [EXTENDED, EXTENDED]
    assert give(copy, ours) == [ALREADY_KNOWN, ALREADY_KNOWN]
    assert copy.add_block(copy.genesis) is ALREADY_KNOWN
    # The rival branch is shorter, then as long, then longer.
    assert give(copy, theirs) == [SIDE_BRANCH, SIDE_BRANCH, REORGANISED]
    assert copy.chain == twin.chain
    assert copy.side_blocks() == ours
    assert give(copy, ours + theirs) == [ALREADY_KNOWN] * 5
    assert copy.get_block(ours[0].hash) == ours[0]
    assert copy.receipts(ours[0].hash)[0].transaction == ours[0].transactions[0].hash
    assert not copy.is_on_chain(ours[0])


def test_blocks_are_accepted_in_their_json_form(chain, twin, alice, bob):
    chain.add_transaction(alice.transfer(chain, bob.address, 5, memo="café"))
    for block in mine(chain, 3):
        assert twin.add_block(Block.from_dict(block.to_dict())) is EXTENDED
    assert fingerprint(twin) == fingerprint(chain)


def test_with_equal_work_the_first_branch_stays_and_the_next_block_decides(chain, twin):
    (ours,), (theirs,) = mine(chain), mine(twin, miner=RIVAL)
    assert chain.add_block(theirs) is SIDE_BRANCH
    assert twin.add_block(ours) is SIDE_BRANCH
    assert (chain.tip, twin.tip) == (ours, theirs)  # the network is split
    (decider,) = mine(twin, miner=RIVAL)
    assert chain.add_block(decider) is REORGANISED
    assert twin.add_block(decider) is ALREADY_KNOWN
    assert chain.chain == twin.chain
    assert chain.balance_of(MINER.address) == 0
    assert chain.balance_of(RIVAL.address) == 100


def test_a_block_without_a_known_parent(chain, twin):
    first, second = mine(twin, 2)
    before = fingerprint(chain)
    with pytest.raises(UnknownParentError) as refusal:
        chain.add_block(second)
    assert refusal.value.code == "unknown_parent"
    assert str(refusal.value) == f"block {first.hash[:12]} is not known"
    assert fingerprint(chain) == before
    assert give(chain, [first, second]) == [EXTENDED, EXTENDED]


def test_a_bad_block_leaves_no_trace(chain, twin, alice, bob):
    chain.add_transaction(alice.transfer(chain, bob.address, 5))
    mine(chain)
    before = fingerprint(chain)
    (honest,) = mine(twin)
    stolen = replace(honest, transactions=())
    for _ in range(2):  # it is not remembered as known either
        with pytest.raises(InvalidBlockError) as refusal:
            chain.add_block(stolen)
        assert refusal.value.code == "bad_merkle_root"
    assert fingerprint(chain) == before
    # Its hash is that of the honest block, which must not suffer for it.
    assert chain.add_block(honest) is SIDE_BRANCH


def test_a_reorganisation_does_not_leave_a_gap_in_the_pool(chain, twin, alice, bob, charlie):
    """Bob can pay twice only with the coins that Alice sends him. The other branch lacks them."""
    first = bob.transfer(chain, charlie.address, 800)
    chain.add_transaction(first)
    chain.add_transaction(alice.transfer(chain, bob.address, 500))
    mine(chain)
    second = bob.transfer(chain, charlie.address, 600)
    chain.add_transaction(second)

    assert give(chain, mine(twin, 2, miner=RIVAL))[-1] is REORGANISED
    pending = chain.pending_transactions()
    assert first in pending  # it comes before the second one, which has to go
    assert second not in pending
    assert chain.next_sequence(bob.address) == 1
    (block,) = mine(chain)
    assert first in block.transactions


def test_another_program_cannot_take_the_address_of_a_contract(chain, twin, alice, bob):
    """Alice deploys one contract on each branch, and Bob has already paid the first."""
    honest = alice.deploy(chain, "counter", EXAMPLES["counter"].code)
    chain.add_transaction(honest)
    mine(chain)
    address = contract_address(honest.hash)
    call = bob.call(chain, address, "increment")
    chain.add_transaction(call)
    trap = alice.deploy(twin, "counter", assemble("STOP"))
    twin.add_transaction(trap)
    assert give(chain, mine(twin, 2, miner=RIVAL))[-1] is REORGANISED

    assert [contract.address for contract in chain.contracts()] == [contract_address(trap.hash)]
    (block,) = mine(chain)
    assert call not in block.transactions
    assert chain.account(bob.address) == Account(balance=1_000)


def test_a_block_from_the_future_is_accepted_when_its_time_comes(chain, twin, clock):
    block = twin.create_block_template(MINER.address, timestamp=clock.now + 5_001)
    block = block.with_seal(nonce=search(block.header.seal_hash, 16).nonce)
    with pytest.raises(InvalidBlockError) as refusal:
        chain.add_block(block)
    assert refusal.value.code == "too_early"
    clock.advance(1)
    assert chain.add_block(block) is EXTENDED


@pytest.mark.parametrize("depth", [1, 3, 10])
def test_a_reorganisation_moves_everything_to_the_other_branch(
    config, clock, alice, bob, charlie, caplog, depth
):
    here, there = (Blockchain(config, clock=clock) for _ in range(2))
    common = alice.transfer(here, bob.address, 1)
    here.add_transaction(common)
    give(there, mine(here, 2))

    # On our branch, Alice and Bob pay in every block. The other one knows Bob's
    # first payment, and one of Alice that uses the same coins for something else.
    ours = []
    for _ in range(depth):
        here.add_transaction(alice.transfer(here, bob.address, 10, fee=1))
        here.add_transaction(bob.transfer(here, charlie.address, 20))
        ours += mine(here)
    shared = ours[0].transactions[2]
    assert shared.sender == bob.address
    there.add_transaction(shared)
    double_spend = alice.transfer(there, charlie.address, 990)
    there.add_transaction(double_spend)
    theirs = mine(there, depth + 1, miner=RIVAL)
    waiting = charlie.transfer(here, bob.address, 5)
    here.add_transaction(waiting)

    with caplog.at_level(logging.INFO, logger="blockchain_demo.blockchain"):
        assert give(here, theirs) == [SIDE_BRANCH] * depth + [REORGANISED]
    assert here.chain == there.chain
    assert here.state.root() == there.state.root() == here.tip.header.state_root
    assert here.total_work == there.total_work == 16 * (depth + 3)
    assert here.side_blocks() == ours
    assert here.is_chain_valid()

    # Alice has 9 coins left and her sequence number 1 is used, so her payments are
    # gone. Those of Bob wait for a new block, except for the one that is in both.
    lost = [block.transactions[1] for block in ours]
    kept = [block.transactions[2] for block in ours[1:]]
    assert here.account(alice.address) == Account(balance=9, sequence=2)
    assert here.pending_transactions() == [*kept, waiting]
    assert here.next_sequence(bob.address) == depth
    for transaction in lost + kept:
        assert here.find_transaction(transaction.hash) is None
    assert here.find_transaction(ours[0].transactions[0].hash) is None
    assert here.find_transaction(shared.hash).block == theirs[0]
    assert here.find_transaction(double_spend.hash).confirmations == depth + 1
    assert here.find_transaction(common.hash).confirmations == depth + 3

    # The log says what was lost. The rewards of the old blocks are not even tried.
    reports = [record.getMessage() for record in caplog.records]
    assert [report.split(" is no longer valid")[0] for report in reports[:-1]] == [
        f"Transaction {transaction.hash[:12]}" for transaction in lost
    ]
    assert reports[-1] == (f"Chain reorganised at height 2: {depth} blocks replaced by {depth + 1}")

    (block,) = mine(here)
    assert set(hashes(block.transactions[1:])) == set(hashes([waiting, *kept]))
    assert here.pending_transactions() == []


def test_a_branch_can_win_again(chain, twin):
    ours, theirs = mine(chain, 1), mine(twin, 2, miner=RIVAL)
    assert give(chain, theirs) == [SIDE_BRANCH, REORGANISED]
    # The abandoned branch goes on somewhere else and comes back longer.
    other = Blockchain(chain.config, clock=chain._clock)
    give(other, ours)
    ours += mine(other, 2)
    assert give(chain, ours[1:]) == [SIDE_BRANCH, REORGANISED]
    assert chain.chain == other.chain
    assert chain.side_blocks() == theirs
    assert chain.is_chain_valid()


def test_a_shorter_branch_with_more_work_wins(config, clock):
    """Length says nothing by itself: somebody who mines faster has a greater difficulty."""
    config = replace(config, retarget_interval=2)
    slow, fast = (Blockchain(config, clock=clock) for _ in range(2))
    clock.now += 1_000_000
    quick = mine(fast, 3)  # one millisecond between blocks
    assert [block.difficulty for block in quick] == [16, 16, 64]
    clock.now -= 500_000
    long = []
    for _ in range(5):
        long += mine(slow, miner=RIVAL)
        clock.advance(100_000)
    assert [block.difficulty for block in long] == [16, 16, 4, 4, 1]
    assert (slow.total_work, fast.total_work) == (41, 96)

    clock.now += 1_000_000
    assert give(slow, quick) == [SIDE_BRANCH, SIDE_BRANCH, REORGANISED]
    assert (slow.height, slow.tip) == (3, quick[-1])
    assert slow.block_at(4) is None
    assert slow.side_blocks() == long
    assert give(fast, long) == [SIDE_BRANCH] * 5
    assert slow.is_chain_valid()


def test_pending_payments_that_a_new_block_makes_impossible_are_dropped(chain, twin, alice, bob):
    chain.add_transaction(alice.transfer(chain, bob.address, 600))
    twin.add_transaction(alice.transfer(twin, bob.address, 700, timestamp=1))
    chain.add_transaction(alice.transfer(chain, bob.address, 350))
    assert chain.add_block(mine(twin)[0]) is EXTENDED
    # Sequence number 0 has been used, and the 300 coins left are not enough for 350.
    assert chain.pending_transactions() == []
    assert chain.balance_of(alice.address) == 300


# -- retargeting -----------------------------------------------------------------------


def test_the_difficulty_follows_the_miners(config, clock):
    chain = Blockchain(replace(config, retarget_interval=4), clock=clock)

    def next_window(seconds):
        """Mine four blocks and return their difficulties."""
        difficulties = []
        for _ in range(4):
            clock.advance(int(seconds * 1_000))
            difficulties.append(mine(chain)[0].difficulty)
        return difficulties

    assert chain.genesis.timestamp < clock.now
    clock.advance(365 * 86_400_000)  # the genesis block is old, which does not count
    assert next_window(10) == [16] * 4
    assert next_window(5) == [16] * 4  # right on time so far
    assert next_window(0.1) == [32] * 4
    assert next_window(20) == [128] * 4  # not 3,200: at most four times as much
    assert next_window(1_000) == [64] * 4
    assert next_window(10) == [16] * 4  # not 1: at most four times less
    assert chain.total_work == 4 * (16 + 16 + 32 + 128 + 64 + 16)
    assert chain.is_chain_valid()


# -- finality --------------------------------------------------------------------------


@pytest.fixture
def shallow(monkeypatch):
    monkeypatch.setattr(blockchain, "MAX_REORG_DEPTH", 4)


def branch_from(chain, height, length, clock, miner=RIVAL):
    """Blocks that a node would mine if it only knew the chain up to ``height``."""
    other = Blockchain(chain.config, clock=clock)
    give(other, chain.blocks(1, height))
    return mine(other, length, miner=miner)


def test_the_past_is_final_from_a_certain_depth_on(chain, clock, shallow):
    mine(chain, 10)
    too_deep = branch_from(chain, 5, 6, clock)
    just_right = branch_from(chain, 6, 5, clock)
    before = fingerprint(chain)
    for block in (too_deep[0], branch_from(chain, 0, 1, clock)[0]):
        with pytest.raises(InvalidBlockError) as refusal:
            chain.add_block(block)
        assert refusal.value.code == "too_deep"
        assert str(refusal.value) == "the chain cannot be changed 4 blocks back"
    assert fingerprint(chain) == before
    assert give(chain, just_right) == [SIDE_BRANCH] * 4 + [REORGANISED]
    assert chain.height == 11
    assert chain.is_chain_valid()


def test_only_the_states_that_may_be_needed_are_kept(chain, clock, shallow):
    mine(chain, 10)
    with_state = [node.height for node in chain._main if node.state is not None]
    assert with_state == [6, 7, 8, 9, 10]
    # What the old blocks say is still there.
    assert [chain.block_at(height).height for height in range(11)] == list(range(11))
    assert len(chain.history(MINER.address)) == 10


def test_branches_that_have_lost_for_good_are_forgotten(chain, clock, shallow):
    mine(chain, 3)
    short = branch_from(chain, 1, 1, clock)
    long = branch_from(chain, 2, 3, clock, miner=RIVAL)[:1]
    # A branch that begins deep and reaches up to the tip, with a side branch of its own.
    deep = branch_from(chain, 0, 3, clock)
    recent = branch_from(chain, 3, 1, clock)
    assert give(chain, short + long + deep[:3] + recent) == [SIDE_BRANCH] * 5 + [EXTENDED]
    assert chain.height == 4

    mine(chain)
    assert chain.height == 5  # block 1 is final now, and so are its rivals
    assert chain.side_blocks() == short + long
    assert [chain.get_block(block.hash) for block in deep] == [None] * 3
    mine(chain)
    assert chain.side_blocks() == long
    mine(chain)
    assert chain.side_blocks() == []
    assert len(chain._nodes) == len(chain.chain) == 8


def test_a_hundred_blocks_are_enough_to_be_final(config, clock):
    chain = Blockchain(replace(config, leading_zeros=0), clock=clock)
    first = branch_from(chain, 0, 1, clock)[0]
    second = branch_from(chain, 0, 1, clock, miner=MINER)[0]
    chain.add_block(first)
    mine(chain, 99)
    assert chain.height == MAX_REORG_DEPTH == 100
    assert chain.add_block(second) is SIDE_BRANCH
    mine(chain)
    assert chain.get_block(second.hash) is None
    with pytest.raises(InvalidBlockError, match="cannot be changed 100 blocks back"):
        chain.add_block(second)


# -- synchronisation -------------------------------------------------------------------


def test_a_locator_describes_the_chain_with_few_hashes(config, clock):
    chain = Blockchain(replace(config, leading_zeros=0), clock=clock)
    assert chain.locator() == [chain.genesis.hash]
    mine(chain, 40)
    heights = [chain.get_block(block_hash).height for block_hash in chain.locator()]
    assert heights == [40, 39, 38, 37, 36, 35, 34, 33, 32, 31, 29, 25, 17, 1, 0]


def test_two_nodes_find_where_their_chains_split(chain, twin):
    give(twin, mine(chain, 3))
    mine(chain, 2)
    (theirs,) = mine(twin, miner=RIVAL)
    assert chain.common_height(twin.locator()) == 3
    assert twin.common_height(chain.locator()) == 3
    # Knowing a block is not enough, it has to be on the chain.
    assert chain.add_block(theirs) is SIDE_BRANCH
    assert chain.common_height(twin.locator()) == 3
    assert chain.common_height(chain.locator()) == 5
    assert chain.common_height([]) is None
    assert chain.common_height(["0" * 64]) is None


# -- persistence -----------------------------------------------------------------------


def test_a_stored_chain_comes_back_with_its_side_branches(
    tmp_path, config, clock, alice, bob, charlie
):
    path = tmp_path / "chain.jsonl"
    other = Blockchain(config, clock=clock)
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store, clock=clock)
        chain.add_transaction(alice.transfer(chain, bob.address, 5))
        ours = mine(chain, 2)
        other.add_transaction(alice.transfer(other, charlie.address, 7))
        theirs = mine(other, 3, miner=RIVAL)
        assert give(chain, theirs) == [SIDE_BRANCH, SIDE_BRANCH, REORGANISED]
        chain.mempool.discard(chain.pending_transactions())  # the pool is not stored
        expected = fingerprint(chain)
    size = path.stat().st_size

    # Years later, or on a computer whose clock is wrong: old blocks are not judged by it.
    clock.now = 0
    with BlockStore(path) as store:
        again = Blockchain(config, store=store, clock=clock)
        assert fingerprint(again) == expected
        assert again.receipts(ours[0].hash) == chain.receipts(ours[0].hash)
        assert path.stat().st_size == size  # loading does not store the blocks again
        # The abandoned branch can still win, and what happens now is stored as well.
        clock.now = ours[-1].timestamp + 1
        rival = Blockchain(config, clock=clock)
        give(rival, ours)
        assert give(again, mine(rival, 2)) == [SIDE_BRANCH, REORGANISED]
        again.mempool.discard(again.pending_transactions())
        expected = fingerprint(again)
    with BlockStore(path) as store:
        assert fingerprint(Blockchain(config, store=store, clock=clock)) == expected


def test_forgotten_branches_do_not_disturb_the_loading(tmp_path, config, clock, shallow):
    path = tmp_path / "chain.jsonl"
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store, clock=clock)
        mine(chain, 2)
        side = branch_from(chain, 1, 1, clock)
        assert give(chain, side) == [SIDE_BRANCH]
        mine(chain, 6)
        assert chain.side_blocks() == []
        expected = fingerprint(chain)
    with BlockStore(path) as store:
        assert fingerprint(Blockchain(config, store=store, clock=clock)) == expected


def test_a_stored_block_that_was_edited_is_noticed(tmp_path, config, clock, alice, bob):
    path = tmp_path / "chain.jsonl"
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store, clock=clock)
        mine(chain)
        chain.add_transaction(alice.transfer(chain, bob.address, 5))
        mine(chain, 2)
    text = path.read_text()
    assert text.count('"amount":5,') == 1
    path.write_text(text.replace('"amount":5,', '"amount":6,'))
    with BlockStore(path) as store, pytest.raises(StorageError) as error:
        Blockchain(config, store=store, clock=clock)
    assert str(error.value) == (
        f"{path} is damaged: block 2 is not valid"
        " (the transactions are not those the header commits to)"
    )
    # Without block 1, the block after it has nothing to build on.
    lines = text.splitlines(keepends=True)
    path.write_text(lines[0] + lines[2])
    with BlockStore(path) as store, pytest.raises(StorageError, match="is not known"):
        Blockchain(config, store=store, clock=clock)


def test_a_block_that_cannot_be_stored_is_not_accepted(tmp_path, config, clock, monkeypatch):
    """Otherwise the file would miss a block, and everything after it would be lost."""
    with BlockStore(tmp_path / "chain.jsonl") as store:
        chain = Blockchain(config, store=store, clock=clock)
        before = fingerprint(chain)

        def fail(_):
            raise StorageError("the disk is full")

        monkeypatch.setattr(store, "append", fail)
        with pytest.raises(StorageError, match="the disk is full"):
            mine(chain)
        assert fingerprint(chain) == before


def test_blocks_that_are_not_valid_are_not_stored(tmp_path, config, clock, chain):
    path = tmp_path / "chain.jsonl"
    (block,) = mine(chain)
    with BlockStore(path) as store:
        stored = Blockchain(config, store=store, clock=clock)
        size = path.stat().st_size
        with pytest.raises(InvalidBlockError):
            stored.add_block(replace(block, transactions=()))
        assert path.stat().st_size == size


# -- several threads -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["height", "tip", "total_work", "chain"])
def test_nobody_sees_a_reorganisation_half_done(chain, twin, monkeypatch, name):
    """While the branches are swapped the chain is cut short, and only we may know that."""
    mine(chain, 5)
    theirs = mine(twin, 6, miner=RIVAL)
    give(chain, theirs[:-1])
    seen, threads = [], []
    forget = chain.mempool.discard

    def look_from_outside(transactions):
        thread = threading.Thread(target=lambda: seen.append(getattr(chain, name)))
        threads.append(thread)
        thread.start()
        thread.join(0.01)  # long enough to read it, if nothing prevents that
        forget(transactions)

    monkeypatch.setattr(chain.mempool, "discard", look_from_outside)
    assert chain.add_block(theirs[-1]) is REORGANISED
    for thread in threads:
        thread.join(5)
    assert seen == [getattr(twin, name)] * 7


def test_many_threads_at_once(config, alice, bob, charlie):
    """Three people pay, two miners compete, and somebody audits, all at the same time."""
    chain = Blockchain(replace(config, max_block_transactions=7))
    people = [alice, bob, charlie]
    payments = {
        person.address: [
            person.transfer(chain, people[number % 3].address, 1, fee=number % 4, sequence=number)
            for number in range(20)
        ]
        for person in people
    }
    everything = {payment.hash for queue in payments.values() for payment in queue}
    errors, blocks, reports = [], [], []
    done = threading.Event()

    def guarded(work):
        def run():
            try:
                work()
            except Exception as error:
                errors.append(error)

        return threading.Thread(target=run)

    def submit(queue):
        for payment in queue:
            chain.add_transaction(payment)

    def compete(miner):
        while not done.is_set():
            blocks.append(chain.mine_block(miner.address))

    def look():
        while not done.is_set():
            reports.append(chain.validate().is_valid)
            for block in chain.blocks(0, 1_000):
                chain.receipts(block.hash)
            chain.history(alice.address)

    submitters = [guarded(lambda queue=queue: submit(queue)) for queue in payments.values()]
    others = [guarded(lambda: compete(MINER)), guarded(lambda: compete(RIVAL)), guarded(look)]
    for thread in submitters + others:
        thread.start()
    for thread in submitters:
        thread.join(30)
    deadline = threading.Event()
    for _ in range(3_000):
        if not chain.pending_transactions():
            break
        deadline.wait(0.005)
    done.set()
    for thread in others:
        thread.join(30)
        assert not thread.is_alive()

    assert errors == []
    assert reports
    assert all(reports)
    confirmed = [item.hash for block in chain.chain for item in block.transactions[1:]]
    assert len(confirmed) == len(everything)
    assert set(confirmed) == everything
    assert set(hashes(chain.chain[1:] + chain.side_blocks())) <= set(hashes(blocks))
    assert chain.state.total_supply == 3_000 + 50 * chain.height
    assert chain.is_chain_valid()


# -- long random histories -------------------------------------------------------------


PIGGY_BANK = assemble(
    """
    ARG 0
    PUSH "save"
    EQ
    JUMPI save
    CALLER
    ARG 1
    TRANSFER                ; reverts when there are not enough coins
    STOP
save:
    VALUE
    ASSERT "nothing to save"
    STOP
    """
)


def random_transaction(rng, chain, people, staking):
    who = rng.choice(people)
    amount, fee = rng.randrange(1, 400), rng.randrange(1, 4)
    contracts = chain.contracts()
    kinds = ["transfer", "transfer", "save", "take", "take"]
    if staking:
        kinds += ["stake", "unstake"]
    if len(contracts) < 2:
        kinds.append("deploy")
    match rng.choice(kinds):
        case "stake":
            return who.stake(chain, amount, fee=fee)
        case "unstake":
            return who.unstake(chain, amount // 10 + 1, fee=fee)
        case "deploy":
            return who.deploy(chain, "piggy bank", PIGGY_BANK, amount=amount)
        case ("save" | "take") as method if contracts:
            contract = rng.choice(contracts).address
            sent = rng.choice([0, amount]) if method == "save" else 0
            return who.call(chain, contract, method, amount, amount=sent, fee=fee)
        case _:
            return who.transfer(chain, rng.choice(people).address, amount, fee=fee)


@pytest.mark.parametrize("consensus", ["pow", "pos"])
def test_nodes_that_split_and_meet_again_agree_and_lose_no_coins(
    config, pos_config, clock, alice, bob, charlie, consensus
):
    """Three nodes work on their own for a while, exchange their blocks, and so on."""
    staking = consensus == "pos"
    rules = pos_config if staking else replace(config, retarget_interval=3)
    rules = replace(rules, halving_interval=5)
    supply = sum(rules.allocations.values()) + sum(rules.stakes.values())
    rng = random.Random(consensus)
    people = [alice, bob, charlie]
    nodes = [Blockchain(rules, clock=clock) for _ in range(3)]
    results = Counter()
    failed_calls = 0

    for _ in range(12):
        for node in nodes:
            for _ in range(rng.randrange(1, 4)):
                with suppress(InvalidTransactionError):
                    node.add_transaction(random_transaction(rng, node, people, staking))
            for _ in range(rng.randrange(3)):
                clock.advance(rng.randrange(1_000, 12_000))
                if staking:
                    node.forge_block(people)
                else:
                    node.mine_block(rng.choice(people).address)
            expected = supply + sum(rules.reward_at(height + 1) for height in range(node.height))
            assert node.state.total_supply == expected
            assert node.state.root() == node.tip.header.state_root
        if rng.random() < 0.7:  # the connection is not always there
            continue
        for node in nodes:
            for other in nodes:
                for block in other.side_blocks() + other.chain:
                    # The side branches may come before what they build on.
                    with suppress(UnknownParentError):
                        results[node.add_block(block)] += 1
            for block in node.side_blocks() + node.chain:
                receipts = node.receipts(block.hash)
                failed_calls += sum(not receipt.success for receipt in receipts)
        best = max(node.total_work for node in nodes)
        assert {node.total_work for node in nodes} == {best}

    assert results[REORGANISED] >= 2
    assert results[SIDE_BRANCH] >= 3
    assert failed_calls > 0
    for node in nodes:
        # Whatever is still pending can be put in a block, or is dropped on the way.
        before = node.state.total_supply
        if staking:
            forge(node, clock, people)
        else:
            mine(node)
        assert node.state.total_supply == before + rules.reward_at(node.height)
        assert node.is_chain_valid()


def test_errors_share_one_type(chain):
    """An application can catch everything that this package raises on purpose."""
    with pytest.raises(BlockchainError):
        chain.mine_block("nobody")
