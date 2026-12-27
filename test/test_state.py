"""The ledger: what each transaction does, and that a refused one does nothing at all.

The state does not look at signatures, so the transactions here are not signed. That
keeps the tests fast enough to run thousands of them.
"""

import random
from collections import Counter
from dataclasses import replace

import pytest

from blockchain_demo.contracts.assembler import assemble
from blockchain_demo.contracts.vm import MAX_GAS, code_to_json
from blockchain_demo.crypto import base58check_encode, contract_address
from blockchain_demo.errors import ContractError, InvalidTransactionError
from blockchain_demo.merkle import merkle_root
from blockchain_demo.state import Account, BlockContext, Receipt, State
from blockchain_demo.transaction import Transaction, TransactionType
from blockchain_demo.utils import MAX_INT, hash_object

ALICE, BOB, CAROL = (base58check_encode(0x19, bytes([number]) * 20) for number in (1, 2, 3))
NOWHERE = contract_address("a" * 64)

POW = BlockContext(height=7, timestamp=1_234)
POS = BlockContext(height=7, timestamp=1_234, staking=True)

BOX = assemble(
    """
    ARG 0
    PUSH "keep"
    EQ
    JUMPI keep
    ARG 0
    PUSH "pay"
    EQ
    JUMPI pay
    ARG 0
    PUSH "spoil"
    EQ
    JUMPI spoil
    ARG 0
    PUSH "when"
    EQ
    JUMPI when
    REVERT "unknown method"

keep:                       ; keep(note): keep the coins and write down a note
    ARG 1
    PUSH "note"
    SSTORE
    VALUE
    LOG "kept"
    SELF
    BALANCE
    RETURN

pay:                        ; pay(address, coins, address, coins): two payouts
    ARG 1
    ARG 2
    TRANSFER
    ARG 3
    ARG 4
    TRANSFER
    STOP

spoil:                      ; change everything that can be changed, and then give up
    PUSH "spoiled"
    PUSH "note"
    SSTORE
    CALLER
    PUSH 1
    TRANSFER
    PUSH 1
    LOG "spoiled"
    REVERT "on purpose"

when:
    TIMESTAMP
    PUSH " "
    HEIGHT
    CONCAT
    CONCAT
    RETURN
    """
)


def build(kind, sender, amount=0, *, to=None, fee=0, sequence=0, **data):
    return Transaction(
        type=kind,
        chain_id="test",
        sender=sender,
        recipient=to,
        amount=amount,
        fee=fee,
        sequence=sequence,
        timestamp=0,
        data=data,
    )


def transfer(sender, to, amount, **fields):
    return build(TransactionType.TRANSFER, sender, amount, to=to, **fields)


def deploy(sender, amount=0, code=BOX, **fields):
    transaction = build(
        TransactionType.DEPLOY, sender, amount, name="box", code=code_to_json(code), **fields
    )
    if "fee" not in fields:
        # Two rounds, because writing the fee makes the transaction longer.
        for _ in range(2):
            transaction = replace(transaction, fee=transaction.minimum_fee)
    return transaction


def call(sender, contract, *args, amount=0, fee=10, sequence=0):
    return build(
        TransactionType.CALL,
        sender,
        amount,
        to=contract,
        fee=fee,
        sequence=sequence,
        args=list(args),
    )


def recomputed_root(state):
    """The state root according to its definition, without anything remembered."""
    leaves = {
        f"account:{address}": hash_object(
            ["account", address, account.balance, account.sequence, account.stake]
        )
        for address, account in state.accounts()
    }
    for contract in state.contracts():
        leaves[f"contract:{contract.address}"] = hash_object(
            [
                "contract",
                contract.address,
                contract.creator,
                contract.name,
                code_to_json(contract.code),
                dict(contract.storage),
            ]
        )
    return merkle_root([leaves[key] for key in sorted(leaves)])


def snapshot(state):
    return dict(state.accounts()), {item.address: item for item in state.contracts()}, state.root()


@pytest.fixture
def state():
    return State.genesis({ALICE: 1_000, BOB: 500}, {})


@pytest.fixture
def box(state):
    """The address of a contract of Alice that holds 100 coins, in ``state``."""
    return state.apply(deploy(ALICE, 100), POW).contract


# -- the records -----------------------------------------------------------------------


def test_the_genesis_state_has_the_allocated_and_the_staked_coins():
    state = State.genesis({ALICE: 10, BOB: 20}, {BOB: 5, CAROL: 7})
    assert dict(state.accounts()) == {
        ALICE: Account(balance=10),
        BOB: Account(balance=20, stake=5),
        CAROL: Account(stake=7),
    }
    assert state.total_supply == 42
    assert state.validators() == sorted([(BOB, 5), (CAROL, 7)])


def test_an_unknown_address_is_an_empty_account(state):
    assert state.account(CAROL) == Account(balance=0, sequence=0, stake=0)
    assert CAROL not in dict(state.accounts())


def test_the_root_follows_its_definition_and_not_the_order_of_the_changes():
    one = State.genesis({ALICE: 10, BOB: 20}, {CAROL: 3})
    other = State.genesis({}, {CAROL: 3})
    other.credit(BOB, 20)
    other.credit(ALICE, 10)
    assert one.root() == other.root() == recomputed_root(one)


@pytest.mark.parametrize(
    "different",
    [
        State.genesis({ALICE: 11, BOB: 20}, {}),
        State.genesis({ALICE: 10}, {BOB: 20}),
        State.genesis({ALICE: 20, BOB: 10}, {}),
        State.genesis({ALICE: 10, BOB: 20, CAROL: 1}, {}),
        State.genesis({ALICE: 10}, {}),
    ],
)
def test_any_other_balance_gives_another_root(different):
    assert different.root() != State.genesis({ALICE: 10, BOB: 20}, {}).root()


def test_the_root_commits_to_the_sequence_and_to_the_contracts(state):
    before = state.root()
    twin = state.copy()
    twin.apply(transfer(ALICE, ALICE, 1), POW)  # nothing changes but the sequence number
    assert twin.account(ALICE) == Account(balance=1_000, sequence=1)
    assert twin.root() != before

    address = state.apply(deploy(ALICE), POW).contract
    deployed = state.root()
    twin = state.copy()
    twin.apply(call(BOB, address, "keep", "hello"), POW)
    state.apply(call(BOB, address, "keep", "world"), POW)  # only the storage differs
    assert dict(twin.accounts()) == dict(state.accounts())
    assert len({before, deployed, twin.root(), state.root()}) == 4


def test_an_empty_account_is_the_same_as_none():
    state = State.genesis({ALICE: 10}, {})
    root = state.root()
    state.credit(BOB, 0)
    assert state.root() == root
    assert dict(state.accounts()) == {ALICE: Account(balance=10)}


def test_a_contract_that_paid_everything_out_leaves_no_empty_account(state, box):
    state.apply(call(BOB, box, "pay", CAROL, 60, CAROL, 40), POW)
    assert box not in dict(state.accounts())
    assert state.root() == recomputed_root(state)


def test_a_copy_is_independent(state, box):
    untouched = snapshot(state)
    copy = state.copy()
    assert snapshot(copy) == untouched
    copy.credit(CAROL, 5)
    copy.apply(call(BOB, box, "keep", "copy", amount=3), POW)
    copy.apply(deploy(BOB, sequence=1), POW)
    assert snapshot(state) == untouched
    assert snapshot(copy) != untouched


def test_a_state_can_take_over_the_content_of_another(state):
    other = State.genesis({CAROL: 100}, {})
    other.apply(deploy(CAROL), POW)
    expected = snapshot(other)
    state.replace_with(other)
    assert snapshot(state) == expected


# -- payments --------------------------------------------------------------------------


def test_a_transfer_moves_the_amount_and_takes_the_fee(state):
    payment = transfer(ALICE, CAROL, 30, fee=2)
    assert state.apply(payment, POW) == Receipt(transaction=payment.hash)
    assert state.account(ALICE) == Account(balance=968, sequence=1)
    assert state.account(CAROL) == Account(balance=30)
    # The fee is in nobody's account until the reward of the block pays it out.
    assert state.total_supply == 1_498
    assert state.root() == recomputed_root(state)


def test_everything_can_be_spent_to_the_last_coin(state):
    state.apply(transfer(ALICE, BOB, 990, fee=10), POW)
    assert state.account(ALICE) == Account(balance=0, sequence=1)
    assert state.account(BOB) == Account(balance=1_490)


def test_paying_yourself_only_costs_the_fee(state):
    state.apply(transfer(ALICE, ALICE, 600, fee=5), POW)
    assert state.account(ALICE) == Account(balance=995, sequence=1)


def test_a_transfer_does_not_touch_the_stake_of_either_side():
    state = State.genesis({ALICE: 10}, {ALICE: 5, BOB: 6})
    state.apply(transfer(ALICE, BOB, 4), POS)
    assert state.account(ALICE) == Account(balance=6, sequence=1, stake=5)
    assert state.account(BOB) == Account(balance=4, stake=6)


def test_credit_stops_at_the_largest_balance():
    state = State.genesis({ALICE: MAX_INT - 1}, {})
    state.credit(ALICE, 1)
    assert state.account(ALICE).balance == MAX_INT
    with pytest.raises(InvalidTransactionError, match=f"the balance of {ALICE} would overflow"):
        state.credit(ALICE, 1)
    assert state.account(ALICE).balance == MAX_INT


# -- transactions that cannot be in a block ---------------------------------------------


@pytest.mark.parametrize(
    ("transaction", "context", "message"),
    [
        (
            transfer(ALICE, BOB, 1, sequence=1),
            POW,
            "expected sequence 0 for this sender, got 1",
        ),
        (transfer(ALICE, BOB, 1_001), POW, "the sender has 1000 coins but needs 1001"),
        (transfer(ALICE, BOB, 1_000, fee=1), POW, "the sender has 1000 coins but needs 1001"),
        (transfer(CAROL, BOB, 1), POW, "the sender has 0 coins but needs 1"),
        (call(ALICE, NOWHERE, "keep", fee=0), POW, "this call needs a fee of at least 1"),
        (call(ALICE, NOWHERE, "keep"), POW, f"there is no contract at {NOWHERE}"),
        (deploy(ALICE, fee=1), POW, "this deploy needs a fee of at least 8"),
        (build(TransactionType.STAKE, ALICE, 5), POW, "staking needs a Proof of Stake chain"),
        (build(TransactionType.UNSTAKE, ALICE, 5), POW, "staking needs a Proof of Stake chain"),
        (
            build(TransactionType.UNSTAKE, ALICE, 5),
            POS,
            "the sender has 0 coins staked, not 5",
        ),
        (
            build(TransactionType.STAKE, ALICE, 1_000, fee=1),
            POS,
            "the sender has 1000 coins but needs 1001",
        ),
        (
            Transaction.coinbase(chain_id="test", recipient=ALICE, amount=1, height=7, timestamp=1),
            POW,
            "a block reward cannot be sent as a transaction",
        ),
    ],
)
def test_a_refused_transaction_changes_nothing(state, transaction, context, message):
    before = snapshot(state)
    with pytest.raises(InvalidTransactionError) as refusal:
        state.apply(transaction, context)
    assert str(refusal.value) == message
    assert snapshot(state) == before


def test_a_transaction_cannot_be_executed_twice(state):
    payment = transfer(ALICE, BOB, 10)
    state.apply(payment, POW)
    before = snapshot(state)
    with pytest.raises(InvalidTransactionError, match="expected sequence 1 for this sender, got 0"):
        state.apply(payment, POW)
    assert snapshot(state) == before


def test_a_payment_to_an_overflowing_account_changes_nothing():
    state = State.genesis({ALICE: 10, BOB: MAX_INT}, {})
    before = snapshot(state)
    with pytest.raises(InvalidTransactionError, match="would overflow"):
        state.apply(transfer(ALICE, BOB, 1, fee=1), POW)
    assert snapshot(state) == before


def test_a_deployment_pays_for_every_byte(state):
    transaction = deploy(ALICE)
    assert transaction.fee == -(-transaction.size // 100)
    state.copy().apply(transaction, POW)
    cheaper = replace(transaction, fee=transaction.fee - 1)
    with pytest.raises(InvalidTransactionError, match=f"at least {transaction.fee}"):
        state.apply(cheaper, POW)


# -- stakes ----------------------------------------------------------------------------


def test_staking_locks_coins_and_unstaking_releases_them():
    state = State.genesis({ALICE: 100}, {BOB: 1})
    stake = build(TransactionType.STAKE, ALICE, 60, fee=1)
    assert state.apply(stake, POS) == Receipt(transaction=stake.hash)
    assert state.account(ALICE) == Account(balance=39, sequence=1, stake=60)
    assert state.validators() == sorted([(ALICE, 60), (BOB, 1)])

    state.apply(build(TransactionType.UNSTAKE, ALICE, 15, fee=2, sequence=1), POS)
    assert state.account(ALICE) == Account(balance=52, sequence=2, stake=45)
    state.apply(build(TransactionType.UNSTAKE, ALICE, 45, sequence=2), POS)
    assert state.account(ALICE) == Account(balance=97, sequence=3, stake=0)
    assert state.validators() == [(BOB, 1)]
    assert state.root() == recomputed_root(state)


def test_staked_coins_cannot_pay_a_fee():
    state = State.genesis({ALICE: 1}, {ALICE: 50, BOB: 1})
    with pytest.raises(InvalidTransactionError, match="has 1 coins but needs 2"):
        state.apply(build(TransactionType.UNSTAKE, ALICE, 10, fee=2), POS)


def test_the_last_validator_cannot_leave_but_can_reduce_the_stake():
    state = State.genesis({}, {ALICE: 50, BOB: 1})
    state.apply(build(TransactionType.UNSTAKE, BOB, 1), POS)
    before = snapshot(state)
    with pytest.raises(InvalidTransactionError) as refusal:
        state.apply(build(TransactionType.UNSTAKE, ALICE, 50), POS)
    assert str(refusal.value) == "the last validator cannot leave, the chain would stop"
    assert snapshot(state) == before
    state.apply(build(TransactionType.UNSTAKE, ALICE, 49), POS)
    assert state.validators() == [(ALICE, 1)]


# -- contracts -------------------------------------------------------------------------


def test_a_deployment_creates_the_contract_with_its_coins(state):
    transaction = deploy(ALICE, 100)
    receipt = state.apply(transaction, POW)
    address = contract_address(transaction.hash)
    assert receipt == Receipt(
        transaction=transaction.hash, gas_used=transaction.size, contract=address
    )
    contract = state.contract(address)
    assert (contract.creator, contract.name, contract.code) == (ALICE, "box", BOX)
    assert contract.storage == {}
    assert list(state.contracts()) == [contract]
    assert state.account(address) == Account(balance=100)
    assert state.account(ALICE) == Account(balance=900 - transaction.fee, sequence=1)


def test_a_call_moves_coins_runs_the_code_and_keeps_its_results(state, box):
    supply = state.total_supply
    transaction = call(BOB, box, "keep", "for later", amount=25, fee=3)
    receipt = state.apply(transaction, POW)
    assert receipt == Receipt(
        transaction=transaction.hash,
        success=True,
        gas_used=77,
        return_value=125,  # the contract already has the coins while it runs
        events=(("kept", 25),),
        contract=box,
    )
    assert state.contract(box).storage == {"note": "for later"}
    assert state.account(box) == Account(balance=125)
    assert state.account(BOB) == Account(balance=472, sequence=1)
    assert state.total_supply == supply - 3


def test_a_contract_pays_in_order_and_can_pay_its_caller(state, box):
    state.apply(call(BOB, box, "pay", BOB, 30, CAROL, 45, amount=5, fee=2), POW)
    assert state.account(BOB) == Account(balance=500 - 2 - 5 + 30, sequence=1)
    assert state.account(CAROL) == Account(balance=45)
    assert state.account(box) == Account(balance=100 + 5 - 30 - 45)
    assert state.root() == recomputed_root(state)


@pytest.mark.parametrize(
    ("args", "fee", "error", "gas_used"),
    [
        (("spoil",), 10, "on purpose", 137),
        (("nonsense",), 10, "unknown method", 29),
        (("spoil",), 1, "out of gas", 100),
        (("pay", CAROL, 60, CAROL, 90), 10, "the contract cannot afford the payment", 118),
    ],
)
def test_a_call_that_fails_only_costs_the_fee(state, box, args, fee, error, gas_used):
    contract, others = state.contract(box), dict(state.accounts())
    transaction = call(BOB, box, *args, amount=20, fee=fee)
    receipt = state.apply(transaction, POW)
    assert receipt.success is False
    assert receipt.error.endswith(error)
    assert (receipt.gas_used, receipt.return_value, receipt.events) == (gas_used, None, ())
    assert receipt.contract == box
    assert state.contract(box) == contract
    assert dict(state.accounts()) == {**others, BOB: Account(balance=500 - fee, sequence=1)}
    assert state.root() == recomputed_root(state)


def test_a_contract_sees_the_block_that_contains_the_call(state, box):
    context = BlockContext(height=99, timestamp=5_678)
    assert state.apply(call(BOB, box, "when"), context).return_value == "5678 99"


def test_asking_for_a_contract_that_does_not_exist(state):
    with pytest.raises(ContractError) as error:
        state.contract(NOWHERE)
    assert str(error.value) == f"there is no contract at {NOWHERE}"


def test_a_dry_run_shows_the_result_and_changes_nothing(state, box):
    before = snapshot(state)
    steps = []
    result = state.dry_run(
        box, ("keep", "x"), caller=BOB, amount=40, context=POW, trace=steps.append
    )
    assert (result.success, result.return_value) == (True, 140)
    assert result.storage == {"note": "x"}
    assert result.events == (("kept", 40),)
    assert steps[0].instruction == ("ARG", 0)
    assert steps[0].gas_left == MAX_GAS - 1  # nobody pays, so it gets as much as possible
    assert steps[-1].instruction == ("RETURN",)
    failed = state.dry_run(box, ("spoil",), caller=BOB, context=POW)
    assert (failed.success, failed.error) == (False, "on purpose")
    assert snapshot(state) == before


def test_a_dry_run_needs_a_contract_and_the_coins(state, box):
    before = snapshot(state)
    with pytest.raises(ContractError, match="there is no contract at"):
        state.dry_run(NOWHERE, (), caller=BOB, context=POW)
    with pytest.raises(InvalidTransactionError, match="the caller only has 500 coins"):
        state.dry_run(box, ("keep", 1), caller=BOB, amount=501, context=POW)
    assert snapshot(state) == before


def test_a_receipt_has_a_json_form():
    receipt = Receipt(
        transaction="ab" * 32,
        success=False,
        gas_used=12,
        return_value="x",
        events=(("paid", 5), ("said", "hi")),
        error="no",
        contract=NOWHERE,
    )
    assert receipt.to_dict() == {
        "transaction": "ab" * 32,
        "success": False,
        "gas_used": 12,
        "return_value": "x",
        "events": [{"name": "paid", "value": 5}, {"name": "said", "value": "hi"}],
        "error": "no",
        "contract": NOWHERE,
    }


# -- long random histories -------------------------------------------------------------


@pytest.mark.parametrize("seed", range(4))
def test_coins_are_neither_created_nor_lost_in_a_random_history(seed):
    """Thousands of transactions, many of them impossible, and not one coin too many."""
    rng = random.Random(seed)
    people = [ALICE, BOB, CAROL]
    state = State.genesis(dict.fromkeys(people, 1_000), {ALICE: 10, BOB: 10})
    burnt = 0
    outcomes = Counter()
    for _ in range(1_500):
        who, other = rng.choice(people), rng.choice(people)
        sequence = state.account(who).sequence + (rng.random() < 0.05)
        amount, fee = rng.randrange(1, 300), rng.randrange(4)
        contracts = [contract.address for contract in state.contracts()] or [NOWHERE]
        box = rng.choice(contracts)
        kind = rng.choice(["transfer", "stake", "unstake", "deploy", "keep", "pay", "spoil"])
        match kind:
            case "transfer":
                transaction = transfer(who, other, amount, fee=fee, sequence=sequence)
            case "stake" | "unstake":
                transaction = build(TransactionType(kind), who, amount, fee=fee, sequence=sequence)
            case "deploy":
                if rng.random() < 0.8:
                    continue
                transaction = deploy(who, amount, sequence=sequence)
            case _:
                args = {
                    "keep": ("keep", rng.randrange(3)),
                    "pay": ("pay", other, rng.randrange(200), who, rng.randrange(200)),
                    "spoil": ("spoil",),
                }[kind]
                sent = rng.choice([0, amount])
                transaction = call(who, box, *args, amount=sent, fee=fee, sequence=sequence)
        before = snapshot(state)
        try:
            receipt = state.apply(transaction, POS)
        except InvalidTransactionError:
            outcomes[f"{kind} refused"] += 1
            assert snapshot(state) == before
        else:
            outcomes[f"{kind} {'done' if receipt.success else 'failed'}"] += 1
            burnt += transaction.fee
            assert state.account(who).sequence == sequence + 1
        assert state.total_supply + burnt == 3_020
        if burnt > 100:  # as if a miner had collected the fees
            state.credit(rng.choice(people), burnt)
            burnt = 0
    assert state.root() == recomputed_root(state)
    assert all(account.balance >= 0 and account.stake >= 0 for _, account in state.accounts())
    # The history is only worth something if everything in it did happen.
    for expected in ("transfer done", "transfer refused", "stake done", "unstake done"):
        assert outcomes[expected] > 20, outcomes
    for expected in ("keep done", "pay done", "pay failed", "spoil failed", "deploy done"):
        assert outcomes[expected] > 5, outcomes
