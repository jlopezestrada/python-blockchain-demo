from dataclasses import replace

import pytest

from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import InvalidTransactionError
from blockchain_demo.mempool import Mempool
from blockchain_demo.state import BlockContext, State
from blockchain_demo.transaction import Transaction, TransactionType
from blockchain_demo.wallet import Wallet

ALICE = Wallet.from_demo_name("alice")
BOB = Wallet.from_demo_name("bob")
CHARLIE = Wallet.from_demo_name("charlie")
CONTRACT = contract_address("a" * 64)


class Here:
    """Stands for the chain when a wallet prepares a transaction."""

    chain_id = "here"


def pay(sender, sequence, fee=0, amount=1, memo=""):
    return sender.transfer(
        Here, CHARLIE.address, amount, fee=fee, memo=memo, sequence=sequence, timestamp=0
    )


@pytest.fixture
def pool():
    return Mempool("here")


@pytest.fixture
def state():
    """Everybody has 100 coins and has not done anything yet."""
    return State.genesis({wallet.address: 100 for wallet in (ALICE, BOB, CHARLIE)}, {})


def confirm(state, *transactions):
    """Execute transactions, as if they were in a new block."""
    for transaction in transactions:
        state.apply(transaction, BlockContext(height=1, timestamp=0))


def refusal(pool, transaction, state):
    """Return why a transaction is refused, and make sure that nothing changes."""
    before = list(pool)
    order = list(pool.select(state))
    with pytest.raises(InvalidTransactionError) as caught:
        pool.add(transaction, state)
    assert list(pool) == before
    assert list(pool.select(state)) == order
    return str(caught.value)


# --- Coming in ------------------------------------------------------------------------


def test_transactions_wait_in_order_of_arrival(pool, state):
    first, second, third = pay(BOB, 0, fee=1), pay(ALICE, 0, fee=9), pay(BOB, 1)
    assert [pool.add(item, state) for item in (first, second, third)] == [True, True, True]
    assert list(pool) == [first, second, third]
    assert len(pool) == 3
    assert first.hash in pool
    assert pay(CHARLIE, 0).hash not in pool
    assert pool.get(second.hash) is second
    assert pool.get("0" * 64) is None


def test_the_same_transaction_only_counts_once(pool, state):
    assert pool.add(pay(ALICE, 0), state) is True
    assert pool.add(pay(ALICE, 0), state) is False
    assert len(pool) == 1


def test_the_pool_can_change_while_somebody_iterates(pool, state):
    pool.add(pay(ALICE, 0), state)
    pool.add(pay(BOB, 0), state)
    for transaction in pool:
        pool.discard([transaction])
    assert len(pool) == 0


def test_nobody_can_send_a_block_reward(pool, state):
    message = "only the producer of a block can create coins"
    coinbase = Transaction.coinbase(
        chain_id="here", recipient=ALICE.address, amount=50, height=1, timestamp=0
    )
    assert refusal(pool, coinbase, state) == message
    assert refusal(pool, replace(coinbase, type=TransactionType.TRANSFER), state) == message
    assert refusal(pool, replace(coinbase, sender=ALICE.address), state) == message


@pytest.mark.parametrize(
    "changes",
    [{"fee": "5"}, {"sequence": None}, {"amount": 1.0}, {"amount": 0}, {"type": "transfer"}],
)
def test_mistakes_of_a_program_are_refused_like_any_other(pool, state, changes):
    with pytest.raises(InvalidTransactionError):
        pool.check(replace(pay(ALICE, 0), **changes), state)


def test_transactions_of_other_chains_are_refused(pool, state):
    payment = pay(ALICE, 0)
    pool.chain_id = "there"
    assert refusal(pool, payment, state) == "the transaction is for chain 'here', not 'there'"


def test_some_types_have_a_minimum_fee(pool, state):
    call = ALICE.call(Here, CONTRACT, fee=0, sequence=0, timestamp=0)
    assert refusal(pool, call, state) == "this call needs a fee of at least 1"
    good = ALICE.deploy(Here, "stop", (("STOP",),), sequence=0, timestamp=0)
    cheap = ALICE.deploy(Here, "stop", (("STOP",),), fee=good.fee - 1, sequence=0, timestamp=0)
    assert refusal(pool, cheap, state) == f"this deploy needs a fee of at least {good.fee}"
    assert pool.add(good, state)


def test_the_signature_is_checked_last(pool, state):
    payment = pay(ALICE, 0, amount=5)
    forged = replace(payment, amount=50)
    pool.check(forged, state)  # the cheap rules cannot tell
    assert refusal(pool, forged, state) == "the signature does not match the transaction"
    assert refusal(pool, replace(forged, amount=101), state).startswith("the sender has 100 coins")
    assert refusal(pool, replace(payment, signature=""), state) == "the transaction is not signed"


def test_a_forged_replacement_does_not_push_out_the_original(pool, state):
    original = pay(ALICE, 0, fee=1)
    pool.add(original, state)
    refusal(pool, replace(original, fee=50), state)
    assert list(pool) == [original]


# --- Sequence numbers -----------------------------------------------------------------


def test_used_sequence_numbers_are_refused(pool, state):
    payment = pay(ALICE, 0)
    confirm(state, payment, pay(ALICE, 1))
    # Exactly this stops somebody from cashing the same payment twice.
    assert refusal(pool, payment, state) == "sequence number 0 was already used, the next one is 2"
    assert refusal(pool, pay(ALICE, 1), state).startswith("sequence number 1 was already used")
    assert pool.add(pay(ALICE, 2), state)


def test_there_is_a_limit_for_the_transactions_of_one_sender(pool, state):
    confirm(state, pay(ALICE, 0), pay(ALICE, 1))
    assert refusal(pool, pay(ALICE, 52), state) == "sequence number 52 is too far ahead of 2"
    assert pool.add(pay(ALICE, 51), state)
    for sequence in range(2, 51):
        assert pool.add(pay(ALICE, sequence), state)
    assert len(pool) == 50
    assert pool.next_sequence(ALICE.address, state) == 52
    assert refusal(pool, pay(ALICE, 52), state) == "sequence number 52 is too far ahead of 2"
    assert pool.add(pay(BOB, 0), state)


def test_next_sequence_fills_the_first_gap(pool, state):
    assert pool.next_sequence(ALICE.address, state) == 0
    for sequence, following in ((0, 1), (1, 2), (3, 2), (2, 4)):
        pool.add(pay(ALICE, sequence), state)
        assert pool.next_sequence(ALICE.address, state) == following
    assert pool.next_sequence(BOB.address, state) == 0


def test_next_sequence_starts_from_the_chain(pool, state):
    confirm(state, pay(ALICE, 0), pay(ALICE, 1))
    assert pool.next_sequence(ALICE.address, state) == 2
    pool.add(pay(ALICE, 2), state)
    assert pool.next_sequence(ALICE.address, state) == 3


# --- Replacement ----------------------------------------------------------------------


def test_a_higher_fee_replaces_a_pending_transaction(pool, state):
    slow, fast = pay(ALICE, 0, fee=2), pay(ALICE, 0, fee=3, memo="hurry")
    pool.add(slow, state)
    pool.add(pay(ALICE, 1), state)
    taken = "sequence number 0 is taken by a pending transaction; offer a fee above 2 to replace it"
    assert refusal(pool, pay(ALICE, 0, fee=1), state) == taken
    assert refusal(pool, pay(ALICE, 0, fee=2, memo="same fee"), state) == taken
    assert pool.add(fast, state)
    assert slow.hash not in pool
    assert list(pool.select(state)) == [fast, pay(ALICE, 1)]
    assert len(pool) == 2


def test_the_replaced_transaction_does_not_count_against_the_balance(pool, state):
    pool.add(pay(ALICE, 0, fee=1, amount=60), state)
    pool.add(pay(ALICE, 1, amount=30), state)
    assert refusal(pool, pay(ALICE, 0, fee=2, amount=69), state) == (
        "the sender has 100 coins, 30 of them committed to pending transactions, and needs 71"
    )
    assert pool.add(pay(ALICE, 0, fee=2, amount=68), state)


# --- Affordability --------------------------------------------------------------------


def test_nobody_can_promise_more_than_they_have(pool, state):
    assert refusal(pool, pay(ALICE, 0, fee=1, amount=100), state) == (
        "the sender has 100 coins, 0 of them committed to pending transactions, and needs 101"
    )
    assert pool.add(pay(ALICE, 0, fee=1, amount=59), state)
    assert refusal(pool, pay(ALICE, 1, fee=1, amount=40), state) == (
        "the sender has 100 coins, 60 of them committed to pending transactions, and needs 41"
    )
    assert pool.add(pay(ALICE, 1, fee=1, amount=39), state)
    assert pool.add(pay(BOB, 0, amount=100), state)


def test_unstaking_only_commits_the_fee(pool):
    state = State.genesis({ALICE.address: 100}, {ALICE.address: 5_000})
    assert pool.add(ALICE.unstake(Here, 5_000, fee=100, sequence=0, timestamp=0), state)
    assert refusal(pool, pay(ALICE, 1), state) == (
        "the sender has 100 coins, 100 of them committed to pending transactions, and needs 1"
    )


def test_an_empty_account_cannot_fill_the_pool(pool):
    assert refusal(pool, pay(ALICE, 0), State()).startswith("the sender has 0 coins")
    for sequence in (0, 1):
        withdrawal = ALICE.unstake(Here, 1, fee=0, sequence=sequence, timestamp=0)
        assert refusal(pool, withdrawal, State()) == "the sender has 0 coins staked, not 1"


def test_coins_can_be_withdrawn_right_after_staking_them(pool, state):
    pool.add(ALICE.stake(Here, 30, sequence=0, timestamp=0), state)
    too_much = ALICE.unstake(Here, 31, sequence=1, timestamp=0)
    assert refusal(pool, too_much, state) == "the sender has 30 coins staked, not 31"
    assert pool.add(ALICE.unstake(Here, 30, sequence=1, timestamp=0), state)


# --- A full pool ----------------------------------------------------------------------


@pytest.fixture
def small_pool():
    return Mempool("here", max_size=3)


def test_the_lowest_fee_makes_room_for_a_better_one(small_pool, state):
    low, middle, high = pay(ALICE, 0, fee=1), pay(BOB, 0, fee=2), pay(BOB, 1, fee=5)
    for transaction in (low, middle, high):
        small_pool.add(transaction, state)
    full = "the pool is full and the fee is too low to get in"
    assert refusal(small_pool, pay(CHARLIE, 0, fee=0), state) == full
    assert refusal(small_pool, pay(CHARLIE, 0, fee=1), state) == full
    better = pay(CHARLIE, 0, fee=2)
    assert small_pool.add(better, state)
    assert list(small_pool) == [middle, high, better]


def test_only_the_last_transaction_of_a_sender_can_be_dropped(small_pool, state):
    # Without the first one of Bob, the second one would be stuck.
    first, second, other = pay(BOB, 0, fee=1), pay(BOB, 1, fee=8), pay(ALICE, 0, fee=4)
    for transaction in (first, second, other):
        small_pool.add(transaction, state)
    assert small_pool.add(pay(CHARLIE, 0, fee=5), state)
    assert list(small_pool) == [first, second, pay(CHARLIE, 0, fee=5)]
    assert small_pool.add(pay(ALICE, 0, fee=9), state)
    assert list(small_pool) == [first, second, pay(ALICE, 0, fee=9)]


def test_among_equal_fees_the_newest_one_is_dropped(state):
    small_pool = Mempool("here", max_size=2)
    old, new = pay(BOB, 0, fee=1), pay(ALICE, 0, fee=1)
    small_pool.add(old, state)
    small_pool.add(new, state)
    small_pool.add(pay(CHARLIE, 0, fee=2), state)
    assert list(small_pool) == [old, pay(CHARLIE, 0, fee=2)]


def test_a_sender_does_not_push_out_their_own_transactions(small_pool, state):
    # Dropping number 1 to let number 2 in would leave a gap in front of it.
    waiting = [pay(BOB, 0, fee=2), pay(ALICE, 0, fee=3), pay(ALICE, 1, fee=1)]
    for transaction in waiting:
        small_pool.add(transaction, state)
    third, fourth = pay(ALICE, 2, fee=9), pay(ALICE, 3, fee=9)
    assert small_pool.add(third, state)
    assert list(small_pool) == [*waiting[1:], third]
    refusal(small_pool, fourth, state)  # now everything belongs to Alice


def test_replacing_needs_no_room(small_pool, state):
    for transaction in (pay(ALICE, 0, fee=1), pay(BOB, 0, fee=1), pay(CHARLIE, 0, fee=1)):
        small_pool.add(transaction, state)
    assert small_pool.add(pay(BOB, 0, fee=2), state)
    assert list(small_pool) == [
        pay(ALICE, 0, fee=1),
        pay(CHARLIE, 0, fee=1),
        pay(BOB, 0, fee=2),
    ]


def test_forged_transactions_do_not_push_out_good_ones(small_pool, state):
    waiting = [pay(ALICE, 0, fee=1), pay(ALICE, 1, fee=1), pay(ALICE, 2, fee=1)]
    for transaction in waiting:
        small_pool.add(transaction, state)
    refusal(small_pool, replace(pay(BOB, 0, fee=1), fee=50), state)
    assert list(small_pool) == waiting


# --- Order for the miner --------------------------------------------------------------


def test_the_highest_fee_goes_first_but_never_before_earlier_ones_of_the_sender(pool, state):
    transactions = {
        "a0": pay(ALICE, 0, fee=1),
        "a1": pay(ALICE, 1, fee=9),
        "b0": pay(BOB, 0, fee=5),
        "b1": pay(BOB, 1, fee=2),
        "c0": pay(CHARLIE, 0, fee=3),
    }
    for name in ("c0", "b1", "a1", "b0", "a0"):
        pool.add(transactions[name], state)
    names = {transaction.hash: name for name, transaction in transactions.items()}
    assert [names[item.hash] for item in pool.select(state)] == ["b0", "c0", "b1", "a0", "a1"]
    assert len(pool) == 5


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 2, 0)])
def test_equal_fees_go_in_order_of_arrival(order, pool, state):
    people = [ALICE, BOB, CHARLIE]
    transactions = [pay(people[index], 0, fee=4) for index in order]
    for transaction in transactions:
        pool.add(transaction, state)
    assert list(pool.select(state)) == transactions


def test_transactions_after_a_gap_have_to_wait(pool, state):
    first, third = pay(ALICE, 0), pay(ALICE, 2, fee=50)
    pool.add(first, state)
    pool.add(third, state)
    pool.add(pay(BOB, 1, fee=50), state)
    assert list(pool.select(state)) == [first]
    pool.add(pay(ALICE, 1), state)
    assert list(pool.select(state)) == [first, pay(ALICE, 1), third]


def test_the_selection_starts_where_the_chain_ends(pool, state):
    payments = [pay(ALICE, 0), pay(ALICE, 1), pay(ALICE, 2)]
    for payment in payments:
        pool.add(payment, state)
    confirm(state, *payments[:2])
    assert list(pool.select(state)) == payments[2:]


# --- Going out ------------------------------------------------------------------------


def test_discard_forgets_exactly_those_transactions(pool, state):
    mined, waiting = pay(ALICE, 0), pay(ALICE, 1)
    pool.add(mined, state)
    pool.add(waiting, state)
    pool.discard([mined, pay(BOB, 0), pay(ALICE, 1, memo="another one with that number")])
    assert list(pool) == [waiting]
    assert mined.hash not in pool
    pool.discard([waiting])
    assert len(pool) == 0
    assert list(pool.select(state)) == []
    assert pool.add(mined, state)


def test_refresh_drops_used_sequence_numbers(pool, state):
    for transaction in (pay(ALICE, 0), pay(ALICE, 1), pay(BOB, 0)):
        pool.add(transaction, state)
    # The block had another transaction with that number, sent through another node.
    confirm(state, pay(ALICE, 0, memo="other"))
    pool.refresh(state)
    assert list(pool) == [pay(ALICE, 1), pay(BOB, 0)]


def test_refresh_drops_what_cannot_be_paid_any_more(pool, state):
    small, large, last = (
        pay(ALICE, 1, fee=1, amount=19),
        pay(ALICE, 2, amount=30),
        pay(ALICE, 3, amount=29),
    )
    for transaction in (small, large, last, pay(BOB, 0, amount=100)):
        pool.add(transaction, state)
    confirm(state, pay(ALICE, 0, amount=51))
    pool.refresh(state)
    # Of the 49 coins left, 20 are for the first one. The second one does not fit in the
    # other 29, but the third one does.
    assert list(pool) == [small, last, pay(BOB, 0, amount=100)]
    assert pool.next_sequence(ALICE.address, state) == 2


def test_refresh_prefers_the_earlier_transactions_of_a_sender(pool, state):
    first, second = pay(ALICE, 1, amount=40), pay(ALICE, 2, amount=40)
    pool.add(second, state)
    pool.add(first, state)
    confirm(state, pay(ALICE, 0, amount=50))
    pool.refresh(state)
    assert list(pool) == [first]


def test_refresh_keeps_everything_if_nothing_changed(pool, state):
    waiting = [pay(ALICE, 0, fee=1, amount=49), pay(ALICE, 1, amount=50), pay(BOB, 5)]
    for transaction in waiting:
        pool.add(transaction, state)
    pool.refresh(state)
    assert list(pool) == waiting


def test_a_sender_can_start_again_after_losing_everything(pool, state):
    pool.add(pay(ALICE, 0, amount=100), state)
    confirm(state, pay(ALICE, 0, amount=99, memo="other"))
    pool.refresh(state)
    assert len(pool) == 0
    assert pool.next_sequence(ALICE.address, state) == 1
    assert pool.add(pay(ALICE, 1), state)


def test_the_default_size():
    assert Mempool("here").max_size == 5_000
