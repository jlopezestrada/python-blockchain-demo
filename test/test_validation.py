"""Validation: for every rule, a block that breaks that rule and no other.

A test that only shows that a bad block is refused proves little, because it may be
refused for another reason. The original version of this project had such a test: a
block with a wrong link was refused, but only because nobody had mined it. So the
blocks here are mined, signed and consistent in everything except for one detail, and
an audit, which does not stop at the first problem, has to find exactly that one.
"""

from dataclasses import replace

import pytest

from blockchain_demo import validation
from blockchain_demo.block import Block, BlockHeader, transactions_root
from blockchain_demo.config import DEFAULT_GENESIS_TIMESTAMP, ChainConfig
from blockchain_demo.consensus import meets_difficulty
from blockchain_demo.contracts.assembler import assemble
from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import InvalidBlockError, InvalidTransactionError
from blockchain_demo.mining import search
from blockchain_demo.state import Account, BlockContext
from blockchain_demo.transaction import Transaction, TransactionType
from blockchain_demo.utils import ZERO_HASH, hash_object
from blockchain_demo.validation import Issue, ValidationReport, Validator, create_genesis
from blockchain_demo.wallet import Wallet

MINER = Wallet.from_demo_name("miner")
REWARD = 50


def mined(block):
    return block.with_seal(nonce=search(block.header.seal_hash, block.difficulty).nonce)


def reward_for(rules, header, payments=(), **changes):
    """The block reward, written down without the help of the code that is tested."""
    fields = {
        "type": TransactionType.COINBASE,
        "chain_id": rules.config.chain_id,
        "sender": None,
        "recipient": header.proposer,
        "amount": REWARD + sum(payment.fee for payment in payments),
        "fee": 0,
        "sequence": header.height,
        "timestamp": header.timestamp,
    }
    return Transaction(**{**fields, **changes})


def draft(rules, parent, *payments, body=None, reward=None, **fields):
    """A block after ``parent`` that lacks its seal.

    Everything in it is consistent, except for what the test asks for: ``fields``
    replaces fields of the header, ``reward`` fields of the reward, and ``body`` the
    whole list of transactions.
    """
    header = BlockHeader(
        **{
            "height": parent.height + 1,
            "previous_hash": parent.block.hash,
            "timestamp": parent.block.timestamp + 1_000,
            "merkle_root": ZERO_HASH,
            "state_root": ZERO_HASH,
            "difficulty": parent.block.difficulty,
            "proposer": MINER.address,
            **fields,
        }
    )
    if body is None:
        body = (reward_for(rules, header, payments, **(reward or {})), *payments)
    state = parent.state.copy()
    context = BlockContext(
        height=header.height,
        timestamp=header.timestamp,
        staking=rules.config.is_proof_of_stake,
    )
    try:
        for transaction in body:
            if transaction.sender is not None:
                state.apply(transaction, context)
    except InvalidTransactionError:
        pass  # no state root can be right
    for transaction in body:
        if transaction.sender is None:
            state.credit(transaction.recipient, transaction.amount)
    roots = {"merkle_root": transactions_root(body), "state_root": state.root()}
    return Block(replace(header, **{**roots, **fields}), tuple(body))


def forge(rules, parent, *payments, **changes):
    return mined(draft(rules, parent, *payments, **changes))


@pytest.fixture(scope="module")
def rules(config):
    return Validator(config)


@pytest.fixture(scope="module")
def pay(rules, alice, bob):
    """Alice's second payment, after the one of the first block."""

    def build(amount=10, **fields):
        return alice.transfer(
            FixedLedger(rules.config.chain_id), bob.address, amount, **{"timestamp": 5, **fields}
        )

    return build


class FixedLedger:
    """What a wallet asks a ledger, for an account that has made one payment."""

    def __init__(self, chain_id, sequence=1):
        self.chain_id = chain_id
        self.sequence = sequence

    def next_sequence(self, address):
        return self.sequence


@pytest.fixture
def parent(rules, pay):
    """A valid block at height 1, so that the blocks of the tests are at height 2."""
    genesis = create_genesis(rules.config)
    return rules.connect(forge(rules, genesis, pay(50, sequence=0, fee=3)), genesis, None)


def assert_only_problem(rules, block, parent, code, message, *, now=None):
    with pytest.raises(InvalidBlockError) as refusal:
        rules.connect(block, parent, now)
    assert (refusal.value.code, str(refusal.value)) == (code, message)
    chain = [node.block for node in parent.ancestors()][::-1]
    report = rules.audit([*chain, block])
    assert [item.issues for item in report.blocks[:-1]] == [()] * len(chain)
    assert report.blocks[-1].issues == (Issue(code, message),)
    if not rules.config.is_proof_of_stake and code != "bad_proof":
        assert meets_difficulty(block.hash, block.difficulty)


# -- the genesis block and a good block -------------------------------------------------


def test_the_genesis_block_follows_from_the_configuration(config, alice):
    node = create_genesis(config)
    header = node.block.header
    assert (header.height, header.previous_hash, header.proposer) == (0, "0" * 64, "")
    assert header.timestamp == DEFAULT_GENESIS_TIMESTAMP
    assert header.difficulty == 16
    assert header.message == f"Genesis Block {config.hash}"
    assert header.state_root == node.state.root()
    assert node.block.transactions == ()
    assert node.state.account(alice.address) == Account(balance=1_000)
    assert (node.height, node.total_work, node.parent) == (0, 0, None)
    # Another rule, or another balance, is another network.
    for changed in ({"block_reward": 51}, {"allocations": {}}, {"name": "other"}):
        assert create_genesis(replace(config, **changed)).block.hash != node.block.hash


def test_a_good_block_becomes_a_node_with_its_results(rules, parent, pay, alice, bob):
    block = forge(rules, parent, pay(10, fee=2), message="hello")
    node = rules.connect(block, parent, None)
    assert node.block is block
    assert node.parent is parent
    assert (node.height, node.total_work) == (2, 32)
    assert [receipt.transaction for receipt in node.receipts] == [
        transaction.hash for transaction in block.transactions
    ]
    balances = {who.address: node.state.account(who.address) for who in (alice, bob, MINER)}
    assert balances == {
        alice.address: Account(balance=1_000 - 53 - 12, sequence=2),
        bob.address: Account(balance=1_060),
        MINER.address: Account(balance=REWARD + 3 + REWARD + 2),
    }
    assert node.validators == ()  # nobody has a stake in Proof of Work
    # Connecting a block does not touch the state that it builds on.
    assert parent.state.account(alice.address) == Account(balance=947, sequence=1)


# -- the header -------------------------------------------------------------------------


def test_a_link_to_another_block(rules, parent, pay):
    """This block has a perfect proof of work. Its only fault is where it points to."""
    block = forge(rules, parent, pay(), previous_hash="ab" * 32)
    message = "previous_hash is not the hash of the block before"
    assert_only_problem(rules, block, parent, "broken_link", message)


@pytest.mark.parametrize("height", [0, 1, 3, 1_000])
def test_a_wrong_height(rules, parent, height):
    block = forge(rules, parent, height=height)
    assert_only_problem(rules, block, parent, "bad_height", f"the height is {height}, expected 2")


@pytest.mark.parametrize("delay", [0, -1, -10_000])
def test_a_block_that_is_not_later_than_its_parent(rules, parent, delay):
    block = forge(rules, parent, timestamp=parent.block.timestamp + delay)
    message = "the block is not later than the block before"
    assert_only_problem(rules, block, parent, "bad_timestamp", message)


def test_a_block_can_be_one_millisecond_later(rules, parent):
    rules.connect(forge(rules, parent, timestamp=parent.block.timestamp + 1), parent, None)


def test_a_block_from_the_future(rules, parent):
    block = forge(rules, parent)
    # The target is 10 s per block, so clocks may differ by 5 s.
    now = block.timestamp - 5_000
    assert rules.connect(block, parent, now).block is block
    with pytest.raises(InvalidBlockError) as refusal:
        rules.connect(block, parent, now - 1)
    assert refusal.value.code == "too_early"
    assert str(refusal.value) == "the block comes from the future"
    # There was nothing else wrong with it, and an audit does not look at the clock.
    chain = [node.block for node in parent.ancestors()][::-1]
    assert rules.audit([*chain, block]).is_valid


@pytest.mark.parametrize("difficulty", [1, 15, 17, 32])
def test_a_miner_cannot_choose_the_difficulty(rules, parent, difficulty):
    block = forge(rules, parent, difficulty=difficulty)
    message = f"the difficulty is {difficulty}, expected 16"
    assert_only_problem(rules, block, parent, "bad_difficulty", message)


def test_a_block_that_nobody_mined(rules, parent, pay):
    block = draft(rules, parent, pay())
    nonce = 0
    while meets_difficulty(block.hash, 16):
        nonce += 1
        block = block.with_seal(nonce=nonce)
    message = "the block hash does not meet the difficulty"
    assert_only_problem(rules, block, parent, "bad_proof", message)


def test_a_proof_of_work_block_with_a_signature(rules, parent):
    block = draft(rules, parent)
    nonce = 0
    while not meets_difficulty(block.hash, 16) or not block.header.signature:
        block = block.with_seal(nonce=nonce, signature="ab" * 64)
        nonce += 1
    message = "Proof of Work blocks are not signed"
    assert_only_problem(rules, block, parent, "bad_seal", message)
    keyed = forge(rules, parent, public_key=MINER.public_key)
    assert_only_problem(rules, keyed, parent, "bad_seal", message)


@pytest.mark.parametrize(
    "proposer",
    ["", "nobody", MINER.address[:-1] + "?", contract_address(MINER.address, 0)],
)
def test_the_reward_needs_somebody_to_go_to(rules, parent, proposer):
    block = forge(rules, parent, proposer=proposer)
    message = "the proposer is not a valid address"
    assert_only_problem(rules, block, parent, "bad_proposer", message)


def test_a_header_that_other_nodes_could_not_read(rules, parent):
    """Such a block could be mined and stored, and would then make the file unreadable."""
    assert rules.connect(forge(rules, parent, message="x" * 100), parent, None)
    block = forge(rules, parent, message="x" * 101)
    message = "message must have at most 100 characters"
    assert_only_problem(rules, block, parent, "malformed", message)


# -- the transactions -------------------------------------------------------------------


def test_transactions_that_are_not_those_of_the_header(rules, parent, pay, bob, alice):
    ledger = FixedLedger(rules.config.chain_id, sequence=0)
    one, two = pay(1), bob.transfer(ledger, alice.address, 2, timestamp=5)
    message = "the transactions are not those the header commits to"
    honest = forge(rules, parent, one, two)
    rules.connect(honest, parent, None)
    # The order counts, although here it makes no difference to the balances.
    swapped = replace(honest, transactions=tuple(honest.transactions[i] for i in (0, 2, 1)))
    assert_only_problem(rules, swapped, parent, "bad_merkle_root", message)
    # A miner who commits to one list and publishes another one.
    for lie in (ZERO_HASH, honest.header.merkle_root):
        block = forge(rules, parent, one, merkle_root=lie)
        assert_only_problem(rules, block, parent, "bad_merkle_root", message)


def test_too_many_transactions(config, pay, alice, bob):
    rules = Validator(replace(config, max_block_transactions=2))
    genesis = create_genesis(rules.config)
    payments = [
        alice.transfer(FixedLedger(rules.config.chain_id, number), bob.address, 1, timestamp=5)
        for number in range(3)
    ]
    rules.connect(forge(rules, genesis, *payments[:2]), genesis, None)
    message = "the block has too many transactions"
    assert_only_problem(rules, forge(rules, genesis, *payments), genesis, "too_large", message)


def test_a_block_with_too_many_bytes(rules, parent, pay, monkeypatch):
    block = forge(rules, parent, pay(), pay(sequence=2))
    size = sum(transaction.size for transaction in block.transactions)
    monkeypatch.setattr(validation, "MAX_BLOCK_SIZE", size)
    rules.connect(block, parent, None)
    monkeypatch.setattr(validation, "MAX_BLOCK_SIZE", size - 1)
    message = f"the transactions take more than {size - 1} bytes"
    # The block before is smaller, so it does not get in the way of the audit.
    assert parent.block.size < size - 1
    assert_only_problem(rules, block, parent, "too_large", message)


def test_a_block_with_too_much_gas(rules, alice, monkeypatch):
    """The limit is on what the calls may use, not on what they end up using."""
    genesis = create_genesis(rules.config)
    ledger = FixedLedger(rules.config.chain_id, 0)
    deployment = alice.deploy(ledger, "stop", assemble("STOP"), timestamp=5)
    parent = rules.connect(forge(rules, genesis, deployment), genesis, None)
    contract = contract_address(alice.address, 0)
    calls = [
        alice.call(FixedLedger(rules.config.chain_id, number), contract, fee=fee, timestamp=5)
        for number, fee in ((1, 10), (2, 25))
    ]
    block = forge(rules, parent, *calls)
    monkeypatch.setattr(validation, "MAX_BLOCK_GAS", 3_500)
    assert [receipt.gas_used for receipt in rules.connect(block, parent, None).receipts] == [
        0,
        1,
        1,
    ]
    monkeypatch.setattr(validation, "MAX_BLOCK_GAS", 3_499)
    message = "the contract calls may use more than 3499 gas"
    assert_only_problem(rules, block, parent, "too_large", message)


@pytest.mark.parametrize(
    "change",
    [
        {"amount": REWARD + 2 + 1},  # greedy
        {"amount": REWARD},  # the fee has vanished
        {"amount": 0},
        {"recipient": Wallet.from_demo_name("alice").address},
        {"sequence": 1},
        {"timestamp": 5},
        {"chain_id": "another chain"},
        {"data": {"memo": "mine!"}},
    ],
)
def test_the_reward_has_to_be_exactly_what_the_rules_say(rules, parent, pay, change):
    block = forge(rules, parent, pay(fee=2), reward=change)
    message = "the first transaction is not the reward of this block"
    assert_only_problem(rules, block, parent, "bad_coinbase", message)


def test_a_block_without_reward_or_with_the_reward_at_the_end(rules, parent, pay):
    message = "the first transaction is not the reward of this block"
    assert_only_problem(rules, forge(rules, parent, body=()), parent, "bad_coinbase", message)
    honest = forge(rules, parent, pay())
    alone = forge(rules, parent, body=honest.transactions[1:])
    assert_only_problem(rules, alone, parent, "bad_coinbase", message)

    backwards = forge(rules, parent, body=honest.transactions[::-1])
    with pytest.raises(InvalidBlockError, match=message):
        rules.connect(backwards, parent, None)


def test_a_second_reward(rules, parent):
    honest = forge(rules, parent)
    block = forge(rules, parent, body=honest.transactions * 2)
    message = "there can only be one block reward"
    assert_only_problem(rules, block, parent, "bad_coinbase", message)


def test_the_reward_halves(config):
    rules = Validator(replace(config, halving_interval=1))
    node = create_genesis(rules.config)
    for amount in (50, 25, 12):
        greedy = forge(rules, node, reward={"amount": amount + 1})
        message = "the first transaction is not the reward of this block"
        assert_only_problem(rules, greedy, node, "bad_coinbase", message)
        node = rules.connect(forge(rules, node, reward={"amount": amount}), node, None)
    assert node.state.account(MINER.address).balance == 87


def test_a_payment_for_another_network(rules, parent, alice, bob):
    """The signature is good and so is the sequence number, but it was not meant for us."""
    elsewhere = alice.transfer(FixedLedger("another chain"), bob.address, 5, timestamp=5)
    elsewhere.check()
    block = forge(rules, parent, elsewhere)
    message = "transaction 1 is for another chain"
    assert_only_problem(rules, block, parent, "bad_transaction", message)


def test_payments_that_their_sender_did_not_sign(rules, parent, pay, alice, bob):
    good = pay()
    signature = "the signature does not match the transaction"
    long_memo = replace(pay(), data={"memo": "x" * 141})
    cases = [
        (replace(good, amount=11), signature),
        (replace(good, recipient=MINER.address), signature),
        (replace(good, fee=1), signature),
        (replace(good, data={"memo": "x"}), signature),
        (replace(good, signature=pay(11).signature), signature),
        (replace(good, signature=""), "the transaction is not signed"),
        (
            replace(good, sender=bob.address, sequence=0),
            "the public key does not belong to the sender",
        ),
        (alice.sign(long_memo), "memo must have at most 140 characters"),
        (alice.sign(replace(good, amount=0)), "a transfer must move at least 1 coin"),
    ]
    for payment, problem in cases:
        block = forge(rules, parent, payment)
        message = f"transaction 1: {problem}"
        assert_only_problem(rules, block, parent, "bad_transaction", message)


def test_the_position_of_the_culprit_is_named(rules, parent, pay):
    forged = replace(pay(sequence=2), amount=999)
    block = forge(rules, parent, pay(), forged, pay(sequence=3))
    message = "transaction 2: the signature does not match the transaction"
    assert_only_problem(rules, block, parent, "bad_transaction", message)


def test_payments_that_are_signed_but_impossible(rules, parent, pay, alice):
    """Alice has 947 coins and has sent one transaction. All of these carry her signature."""
    ledger = FixedLedger(rules.config.chain_id)
    nowhere = contract_address(alice.address, 9)
    cases = [
        (pay(948), "the sender has 947 coins but needs 948"),
        (pay(947, fee=1), "the sender has 947 coins but needs 948"),
        (pay(sequence=2), "expected sequence 1 for this sender, got 2"),
        (alice.call(ledger, nowhere, timestamp=5), f"there is no contract at {nowhere}"),
        (alice.stake(ledger, 5, timestamp=5), "staking needs a Proof of Stake chain"),
    ]
    for payment, problem in cases:
        payment.check()
        block = forge(rules, parent, payment)
        assert_only_problem(rules, block, parent, "bad_state", f"transaction 1: {problem}")


def test_a_payment_cannot_be_replayed(rules, parent, pay):
    again = parent.block.transactions[1]
    message = "transaction 1: expected sequence 1 for this sender, got 0"
    assert_only_problem(rules, forge(rules, parent, again), parent, "bad_state", message)
    twice = forge(rules, parent, pay(), pay())
    message = "transaction 2: expected sequence 2 for this sender, got 1"
    assert_only_problem(rules, twice, parent, "bad_state", message)


def test_a_double_spend_within_a_block(rules, parent, pay):
    block = forge(rules, parent, pay(900), pay(900, sequence=2))
    message = "transaction 2: the sender has 47 coins but needs 900"
    assert_only_problem(rules, block, parent, "bad_state", message)


def test_the_reward_can_only_be_spent_from_the_next_block_on(rules, bob):
    genesis = create_genesis(rules.config)
    spend = MINER.transfer(FixedLedger(rules.config.chain_id, 0), bob.address, 50, timestamp=5)
    message = "transaction 1: the sender has 0 coins but needs 50"
    block = forge(rules, genesis, spend)
    assert_only_problem(rules, block, genesis, "bad_state", message)
    first = rules.connect(forge(rules, genesis), genesis, None)
    second = rules.connect(forge(rules, first, spend), first, None)
    assert second.state.account(MINER.address) == Account(balance=50, sequence=1)


def test_a_header_that_lies_about_the_balances(rules, parent, pay):
    message = "executing the block gives different balances"
    for lie in (ZERO_HASH, parent.block.header.state_root):
        block = forge(rules, parent, pay(), state_root=lie)
        assert_only_problem(rules, block, parent, "bad_state_root", message)


def test_a_forged_block_is_refused_before_any_expensive_check(rules, parent, pay, monkeypatch):
    """Checking a proof takes one hash. Otherwise junk would cost the node more than its sender."""
    block = draft(rules, parent, replace(pay(), amount=999))
    nonce = 0
    while meets_difficulty(block.hash, 16):
        nonce += 1
        block = block.with_seal(nonce=nonce)

    def refuse(*_):
        raise AssertionError("this is expensive")

    monkeypatch.setattr(Transaction, "check", refuse)
    monkeypatch.setattr(type(parent.state), "copy", refuse)
    with pytest.raises(InvalidBlockError) as refusal:
        rules.connect(block, parent, None)
    assert refusal.value.code == "bad_proof"


# -- Proof of Stake ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def stake_rules(pos_config):
    return Validator(pos_config)


def forge_stake(rules, parent, wallet, *payments, slot=1, signer=None, **changes):
    timestamp = parent.block.timestamp + 5_000 * slot
    fields = {"timestamp": timestamp, "proposer": wallet.address, "public_key": wallet.public_key}
    block = draft(rules, parent, *payments, **{**fields, **changes})
    return rules.consensus.sign_block(block, (signer or wallet).private_key)


@pytest.fixture
def turns(stake_rules, alice, bob, charlie):
    """The genesis node and, for slot 1, who may produce a block and who may not."""
    genesis = create_genesis(stake_rules.config)
    people = {person.address: person for person in (alice, bob, charlie)}
    winner = people.pop(stake_rules.consensus.proposer(genesis, 1))
    return genesis, winner, *people.values()


def test_a_good_proof_of_stake_block(stake_rules, turns, alice, bob, charlie):
    genesis, winner, other, _ = turns
    stake = other.stake(FixedLedger(stake_rules.config.chain_id, 0), 7, timestamp=5)
    node = stake_rules.connect(forge_stake(stake_rules, genesis, winner, stake), genesis, None)
    assert node.total_work == 1
    expected = {alice.address: 60, bob.address: 30, charlie.address: 10}
    expected[other.address] += 7
    assert dict(node.validators) == expected
    assert genesis.validators == tuple(sorted(stake_rules.config.stakes.items()))


def test_a_validator_out_of_turn(stake_rules, turns):
    genesis, _, *losers = turns
    for loser in losers:
        block = forge_stake(stake_rules, genesis, loser)
        message = f"it was not the turn of {loser.address} in slot 1"
        assert_only_problem(stake_rules, block, genesis, "bad_proposer", message)


def test_somebody_without_a_stake(stake_rules, turns):
    genesis, *_ = turns
    message = f"it was not the turn of {MINER.address} in slot 1"
    block = forge_stake(stake_rules, genesis, MINER)
    assert_only_problem(stake_rules, block, genesis, "bad_proposer", message)


def test_a_block_before_the_first_slot(stake_rules, turns):
    genesis, winner, *_ = turns
    block = forge_stake(stake_rules, genesis, winner, timestamp=genesis.block.timestamp + 4_999)
    message = "the block is earlier than the first slot after its parent"
    assert_only_problem(stake_rules, block, genesis, "bad_proposer", message)


def test_a_block_in_the_name_of_the_right_validator(stake_rules, turns):
    genesis, winner, thief, _ = turns
    forged = forge_stake(stake_rules, genesis, winner, signer=thief)
    message = "the signature of the proposer does not match the block"
    assert_only_problem(stake_rules, forged, genesis, "bad_seal", message)
    forged = forge_stake(stake_rules, genesis, winner, public_key=thief.public_key, signer=thief)
    message = "the block is signed by somebody other than its proposer"
    assert_only_problem(stake_rules, forged, genesis, "bad_seal", message)
    unsigned = forge_stake(stake_rules, genesis, winner).with_seal()
    message = "the block is not signed"
    assert_only_problem(stake_rules, unsigned, genesis, "bad_seal", message)


def test_a_proof_of_stake_block_cannot_pretend_to_weigh_more(stake_rules, turns):
    genesis, winner, *_ = turns
    block = forge_stake(stake_rules, genesis, winner, difficulty=1_000)
    message = "the difficulty is 1000, expected 1"
    assert_only_problem(stake_rules, block, genesis, "bad_difficulty", message)


def test_the_margin_for_clocks_is_shorter_than_a_slot(stake_rules, turns):
    genesis, winner, *_ = turns
    block = forge_stake(stake_rules, genesis, winner)
    assert stake_rules.connect(block, genesis, block.timestamp - 2_500)
    with pytest.raises(InvalidBlockError) as refusal:
        stake_rules.connect(block, genesis, block.timestamp - 2_501)
    assert refusal.value.code == "too_early"


# -- auditing a whole chain -------------------------------------------------------------


def grow(rules, length, make=forge):
    nodes = [create_genesis(rules.config)]
    while len(nodes) < length + 1:
        nodes.append(rules.connect(make(rules, nodes[-1]), nodes[-1], None))
    return [node.block for node in nodes]


def codes(report):
    return [[issue.code for issue in block.issues] for block in report.blocks]


def with_header(blocks, position, **fields):
    changed = list(blocks)
    block = changed[position]
    changed[position] = replace(block, header=replace(block.header, **fields))
    return changed


def test_the_report_of_a_good_chain(rules):
    blocks = grow(rules, 2)
    report = rules.audit(blocks)
    assert report.is_valid
    assert report.issue_count == 0
    assert report.to_dict() == {
        "valid": True,
        "issue_count": 0,
        "blocks": [{"height": i, "hash": blocks[i].hash, "issues": []} for i in range(3)],
    }


def test_nothing_is_not_a_valid_chain(rules):
    assert not rules.audit([]).is_valid
    assert not ValidationReport(()).is_valid


def test_the_report_of_a_chain_with_several_problems(rules, pay):
    """Three separate manipulations, and the consequences of each of them."""
    genesis = create_genesis(rules.config)
    first = rules.connect(forge(rules, genesis, pay(50, sequence=0)), genesis, None)
    second = rules.connect(forge(rules, first, pay(10)), first, None)
    third = rules.connect(forge(rules, second), second, None)
    # Block 4 lies about the balances, but it can be executed, so the audit goes on.
    liar = forge(rules, third, state_root=ZERO_HASH)
    fourth = replace(rules.connect(forge(rules, third), third, None), block=liar)
    fifth = forge(rules, fourth, pay(20, sequence=2))
    sixth = forge(rules, rules.connect(fifth, fourth, None))
    blocks = [genesis.block, first.block, second.block, third.block, liar, fifth, sixth]
    assert codes(rules.audit(blocks)) == [[], [], [], [], ["bad_state_root"], [], []]

    # Then somebody edits the payment in block 5, and the message of block 6.
    payment = replace(fifth.transactions[1], amount=21)
    blocks[5] = replace(fifth, transactions=(fifth.transactions[0], payment))
    nonce, edited = 0, replace(sixth, header=replace(sixth.header, message="edited"))
    while meets_difficulty(edited.hash, 16):
        nonce += 1
        edited = edited.with_seal(nonce=nonce)
    blocks[6] = edited
    report = rules.audit(blocks)
    assert codes(report) == [
        *([], [], [], []),
        ["bad_state_root"],
        ["bad_merkle_root", "bad_transaction"],
        ["bad_proof", "unknown_state"],
    ]
    assert not report.is_valid
    assert report.issue_count == 5
    assert report.to_dict()["issue_count"] == 5
    assert report.to_dict()["blocks"][4]["issues"] == [
        {"code": "bad_state_root", "message": "executing the block gives different balances"}
    ]
    assert report.blocks[6].issues[-1] == Issue(
        "unknown_state", "balances cannot be verified after an invalid block"
    )


def test_the_block_after_an_impossible_one_cannot_be_verified(rules, parent, pay):
    impossible = forge(rules, parent, pay(5_000))
    node = replace(parent, block=impossible, parent=parent)
    good = forge(rules, node)
    chain = [item.block for item in parent.ancestors()][::-1]
    report = rules.audit([*chain, impossible, good])
    assert codes(report) == [[], [], ["bad_state"], ["unknown_state"]]


def test_a_removed_block_leaves_a_broken_link(rules):
    blocks = grow(rules, 3)
    del blocks[2]
    assert codes(rules.audit(blocks)) == [[], [], ["broken_link", "bad_height", "bad_state_root"]]


def test_the_chain_of_another_network(rules, config):
    other = Validator(replace(config, block_reward=60))
    genesis = create_genesis(other.config)
    blocks = [genesis.block, forge(other, genesis, reward={"amount": 60})]
    assert other.audit(blocks).is_valid
    report = rules.audit(blocks)
    assert codes(report) == [["bad_genesis"], ["bad_coinbase", "unknown_state"]]
    assert report.blocks[0].issues == (
        Issue("bad_genesis", "the first block is not the one of this network"),
    )


def test_an_audit_does_not_trust_remembered_hashes(rules, parent, pay):
    """Objects cache their hash. Whoever can edit the memory can leave the old one there."""
    block = parent.block
    edited = replace(block.transactions[1], amount=5)
    edited.__dict__["hash"] = block.transactions[1].hash
    forged = replace(block, transactions=(block.transactions[0], edited))
    assert forged.compute_merkle_root() == block.header.merkle_root  # the trick works
    report = rules.audit([rules.genesis.block, forged])
    assert codes(report) == [[], ["bad_merkle_root", "bad_transaction"]]

    header = replace(block.header, timestamp=block.timestamp + 1)
    header.__dict__["hash"] = block.hash
    report = rules.audit([rules.genesis.block, replace(block, header=header)])
    assert report.blocks[1].hash != block.hash
    assert "bad_coinbase" in codes(report)[1]


def test_an_audit_can_be_repeated_and_changes_nothing(rules):
    blocks = grow(rules, 2)
    before = [block.to_dict() for block in blocks]
    bad = with_header(blocks, 1, state_root=ZERO_HASH)
    assert rules.audit(bad) == rules.audit(bad)
    assert rules.audit(blocks).is_valid
    assert [block.to_dict() for block in blocks] == before
    assert rules.genesis.state is not None


def test_a_block_with_impossible_values_is_malformed(rules, parent):
    chain = [node.block for node in parent.ancestors()][::-1]
    report = rules.audit(with_header(chain, 1, timestamp=-1))
    assert report.blocks[1].issues[0].code == "malformed"
    assert report.blocks[1].issues[0].message.startswith("timestamp must be between 0 and")


@pytest.mark.parametrize("height", [0, 3, 10_000])
def test_a_lie_about_the_height_does_not_confuse_the_other_checks(config, stake_rules, height):
    """These rules look back a number of blocks, which must not depend on a forged header."""
    rules = Validator(replace(config, retarget_interval=2))
    blocks = with_header(grow(rules, 2), 1, height=height)
    first, second = codes(rules.audit(blocks))[1:]
    assert "bad_height" in first
    assert second == ["broken_link", "unknown_state"]  # its own height is right

    blocks = grow(stake_rules, 12, make=forge_by_turn)
    report = codes(stake_rules.audit(with_header(blocks, 1, height=height)))
    assert report[1] == ["bad_height", "bad_seal", "bad_coinbase"]
    assert report[2] == ["broken_link", "unknown_state"]
    # From block 11 on, the draw needs the stakes after block 1, which nobody knows.
    assert report[3:] == [["unknown_state"]] * 10


def forge_by_turn(rules, parent):
    people = [Wallet.from_demo_name(name) for name in ("alice", "bob", "charlie")]
    turn = {person.address: person for person in people}
    return forge_stake(rules, parent, turn[rules.consensus.proposer(parent, 1)])


def test_a_configuration_without_people_still_works():
    """Nobody has coins at first, so the reward is the only way to get some."""
    rules = Validator(ChainConfig(name="empty", leading_zeros=0))
    blocks = grow(rules, 2)
    assert rules.audit(blocks).is_valid
    assert blocks[0].header.message == f"Genesis Block {rules.config.hash}"
    assert rules.config.hash == hash_object({"protocol": 1, **rules.config.to_dict()})
