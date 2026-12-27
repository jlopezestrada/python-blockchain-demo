"""The example contracts, used from beginning to end the way people would use them."""

import random
import re
from pathlib import Path
from typing import Any

import pytest

from blockchain_demo.block import MAX_BLOCK_GAS
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.contracts.assembler import MAX_NAME, assemble, disassemble, parse
from blockchain_demo.contracts.library import EXAMPLES, ContractExample, ParameterType
from blockchain_demo.contracts.vm import (
    GAS_PER_FEE,
    MAX_ARGS,
    MAX_CODE_LENGTH,
    MAX_EVENTS,
    MAX_GAS,
    MAX_STACK,
    MAX_STORAGE_KEYS,
    MAX_STRING,
    OPCODES,
    ExecutionContext,
    ExecutionResult,
    Value,
    execute,
)
from blockchain_demo.crypto import base58check_encode, contract_address
from blockchain_demo.errors import InvalidTransactionError
from blockchain_demo.transaction import GAS_PER_BYTE, MAX_TRANSACTION_SIZE, Transaction
from blockchain_demo.utils import MAX_INT
from blockchain_demo.wallet import DEFAULT_CALL_FEE, Wallet


def person(number: int) -> str:
    return base58check_encode(0x19, number.to_bytes(20, "big"))


ALICE, BOB, CAROL, MALLORY = (person(number) for number in range(1, 5))
SOME_CONTRACT = contract_address(ALICE, 99)


class RevertedError(Exception):
    """A call failed. Only its fee would be lost, and fees are left out here."""


class Host:
    """Plays the part of the ledger: keeps balances and storage from call to call.

    Alice has deployed the contract.
    """

    def __init__(self, name: str) -> None:
        self.example: ContractExample = EXAMPLES[name]
        self.address = contract_address(ALICE, 0)
        self.storage: dict[str, Value] = {}
        self.balances = {**dict.fromkeys((ALICE, BOB, CAROL, MALLORY), 1000), self.address: 0}
        self.height = 1
        self.events: list[tuple[str, Value]] = []
        self.most_gas = 0

    @property
    def held(self) -> int:
        """Coins in the contract."""
        return self.balances[self.address]

    def execute(self, caller: str, value: int, args: tuple[Any, ...]) -> ExecutionResult:
        # As on the real ledger, the coins arrive before the code runs.
        balances = dict(self.balances)
        balances[caller] = balances.get(caller, 0) - value
        balances[self.address] += value
        assert balances[caller] >= 0, "a mistake in the test: the caller is too poor"
        result = execute(
            self.example.code,
            self.storage,
            ExecutionContext(
                contract=self.address,
                creator=ALICE,
                caller=caller,
                value=value,
                args=args,
                height=self.height,
                timestamp=self.height * 10_000,
                gas_limit=MAX_GAS,
                balance_of=lambda address: balances.get(address, 0),
            ),
        )
        self.most_gas = max(self.most_gas, result.gas_used)
        if not result.success:
            assert result.storage == self.storage
            raise RevertedError(result.error)
        for recipient, amount in result.transfers:
            balances[self.address] -= amount
            balances[recipient] = balances.get(recipient, 0) + amount
        assert balances[self.address] >= 0
        assert sum(balances.values()) == sum(self.balances.values())
        self.balances = balances
        return result

    def call(self, caller: str, *args: Any, value: int = 0) -> Value | None:
        """Send a transaction. Everything it does is kept, unless it reverts."""
        result = self.execute(caller, value, args)
        self.storage = result.storage
        self.events += result.events
        return result.return_value

    def view(self, *args: Any) -> Value | None:
        """Ask a node, and check that reading really changes nothing."""
        before = dict(self.balances)
        result = self.execute(MALLORY, 0, args)
        assert (result.storage, self.balances) == (self.storage, before)
        assert result.events == ()
        return result.return_value


def refuses(host: Host, reason: str, caller: str, *args: Any, value: int = 0) -> None:
    """Check that a call reverts for this reason (``execute`` checks that nothing changed)."""
    with pytest.raises(RevertedError, match=reason):
        host.call(caller, *args, value=value)


def fill_storage(host: Host) -> None:
    """Use up the keys of a contract, as somebody with many addresses could do."""
    host.storage |= {f"filler:{n}": 1 for n in range(MAX_STORAGE_KEYS - len(host.storage))}


# --- What all the examples have in common ------------------------------------------------


def test_the_examples_are_ordered_from_simple_to_elaborate() -> None:
    assert list(EXAMPLES) == [
        "counter",
        "token",
        "crowdfund",
        "escrow",
        "name_registry",
        "voting",
    ]


@pytest.mark.parametrize("example", EXAMPLES.values(), ids=EXAMPLES)
def test_descriptions_match_the_code(example: ContractExample) -> None:
    assert EXAMPLES[example.name] is example
    assert parse(example.source) == parse(f'.name "{example.name}"\n{disassemble(example.code)}')
    assert assemble(example.source) == example.code
    assert len(example.code) < MAX_CODE_LENGTH / 4
    assert example.title
    assert example.description.endswith(".")

    # Every method that is described is dispatched, and the other way round.
    dispatched = [
        example.code[position + 1][-1]
        for position, instruction in enumerate(example.code[:-3])
        if instruction == ("ARG", 0) and example.code[position + 2] == ("EQ",)
    ]
    assert sorted(dispatched, key=str) == sorted(method.name for method in example.methods)
    for method in example.methods:
        assert method.description.endswith(".")
        assert not (method.payable and method.view)
        assert f";   {method.name}(" in example.source or f" {method.name}()" in example.source


@pytest.mark.parametrize("example", EXAMPLES.values(), ids=EXAMPLES)
def test_methods_that_are_not_payable_refuse_coins(example: ContractExample) -> None:
    """Coins that nobody expects would stay in the contract for ever."""
    arguments: dict[ParameterType, Value] = {
        ParameterType.INTEGER: 5,
        ParameterType.TEXT: "text",
        ParameterType.ADDRESS: BOB,
    }
    for method in example.methods:
        args = [arguments[param.type] for param in method.params]
        if not method.payable:
            refuses(Host(example.name), "does not accept coins", ALICE, method.name, *args, value=1)


@pytest.mark.parametrize("example", EXAMPLES.values(), ids=EXAMPLES)
def test_calls_that_make_no_sense(example: ContractExample) -> None:
    host = Host(example.name)
    refuses(host, "argument 0 is missing", ALICE)
    refuses(host, "unknown method", ALICE, "steal")
    refuses(host, "unknown method", ALICE, 0)
    refuses(host, "unknown method|does not accept coins", ALICE, "steal", value=1)
    for method in example.methods:
        if method.params:
            with pytest.raises(RevertedError):  # arguments that are missing
                host.call(ALICE, method.name, value=1000 if method.payable else 0)
    assert host.storage == {}
    assert host.held == 0


@pytest.mark.parametrize("example", EXAMPLES.values(), ids=EXAMPLES)
def test_views_work_before_anything_has_happened(example: ContractExample) -> None:
    host = Host(example.name)
    for method in example.methods:
        if method.view:
            known = ALICE if method.name in ("owner", "operator") else 0
            assert host.view(method.name, *["x"] * len(method.params)) == known


@pytest.mark.parametrize(
    ("name", "terms"),
    [("crowdfund", (100, 10)), ("name_registry", (25,)), ("voting", ("Lunch?", 2, 10))],
)
def test_only_the_creator_decides_the_terms_and_only_once(
    name: str, terms: tuple[Value, ...]
) -> None:
    """Being faster than the author, or calling again, must not change anything."""
    host = Host(name)
    refuses(host, "^only the .* can (start|open) the ", MALLORY, "init", *terms)
    assert host.storage == {}
    host.call(ALICE, "init", *terms)
    settings = dict(host.storage)
    assert ALICE not in settings.values()  # the chain knows it already
    refuses(host, "^only the .* can (start|open) the ", MALLORY, "init", *terms)
    refuses(host, "already", ALICE, "init", *terms)
    assert host.storage == settings


# --- counter -------------------------------------------------------------------------------


def test_counter() -> None:
    host = Host("counter")
    assert host.view("get") == 0
    assert host.call(ALICE, "increment") == 1
    assert host.call(BOB, "increment") == 2
    assert host.view("get") == 2
    assert host.events == [("incremented", 1), ("incremented", 2)]


def test_counter_stops_at_the_largest_integer() -> None:
    host = Host("counter")
    host.storage = {"count": MAX_INT}
    refuses(host, "integer overflow", ALICE, "increment")
    assert host.view("get") == MAX_INT


# --- token ---------------------------------------------------------------------------------


def test_token() -> None:
    host = Host("token")
    host.call(ALICE, "mint", ALICE, 100)
    host.call(ALICE, "mint", BOB, 50)
    host.call(ALICE, "transfer", CAROL, 30)
    host.call(CAROL, "transfer", BOB, 5)
    balances = [host.view("balance_of", who) for who in (ALICE, BOB, CAROL, MALLORY)]
    assert balances == [70, 55, 25, 0]
    assert host.view("total_supply") == 150
    assert host.view("owner") == ALICE
    assert host.events == [
        ("mint", 100),
        ("mint", 50),
        ("transfer", f"{ALICE} -> {CAROL}: 30"),
        ("transfer", f"{CAROL} -> {BOB}: 5"),
    ]


def test_token_only_the_creator_can_mint() -> None:
    host = Host("token")
    refuses(host, "only the owner can mint", MALLORY, "mint", MALLORY, 1)
    refuses(host, "the amount must be positive", ALICE, "mint", ALICE, 0)
    host.call(ALICE, "mint", ALICE, 100)
    host.call(ALICE, "transfer", BOB, 100)  # tokens do not make an owner
    refuses(host, "only the owner can mint", BOB, "mint", BOB, 1)
    assert host.view("owner") == ALICE
    assert host.view("total_supply") == 100


def test_token_nobody_can_spend_what_they_do_not_have() -> None:
    host = Host("token")
    host.call(ALICE, "mint", ALICE, 100)
    refuses(host, "insufficient token balance", MALLORY, "transfer", BOB, 1)
    refuses(host, "insufficient token balance", ALICE, "transfer", BOB, 101)
    refuses(host, "the amount must be positive", ALICE, "transfer", BOB, 0)
    refuses(host, "expected an integer", ALICE, "transfer", BOB, "5")
    host.call(ALICE, "transfer", BOB, 100)
    refuses(host, "insufficient token balance", ALICE, "transfer", BOB, 100)
    assert f"balance:{ALICE}" not in host.storage  # an empty account takes no space


def test_token_sending_to_oneself_creates_nothing() -> None:
    host = Host("token")
    host.call(ALICE, "mint", ALICE, 100)
    for amount in (1, 40, 100):
        host.call(ALICE, "transfer", ALICE, amount)
        assert host.view("balance_of", ALICE) == 100


@pytest.mark.parametrize("recipient", ["", "bob", person(2)[:-1], SOME_CONTRACT, 7])
def test_token_cannot_be_sent_where_nobody_could_use_it(recipient: Value) -> None:
    host = Host("token")
    host.call(ALICE, "mint", ALICE, 100)
    refuses(host, "TRANSFER at instruction", ALICE, "transfer", recipient, 1)
    refuses(host, "TRANSFER at instruction", ALICE, "mint", recipient, 1)


def test_token_supply_cannot_overflow() -> None:
    host = Host("token")
    host.call(ALICE, "mint", ALICE, MAX_INT)
    refuses(host, "integer overflow", ALICE, "mint", BOB, 1)
    host.call(ALICE, "transfer", BOB, MAX_INT)
    assert host.view("balance_of", BOB) == MAX_INT


def test_token_with_a_full_storage_still_works_for_its_holders() -> None:
    host = Host("token")
    host.call(ALICE, "mint", ALICE, 100)
    host.call(ALICE, "mint", BOB, 100)
    fill_storage(host)
    refuses(host, "more than 1024 keys", ALICE, "transfer", CAROL, 1)
    host.call(ALICE, "transfer", BOB, 1)
    host.call(ALICE, "transfer", CAROL, 99)  # Alice's own key becomes free


# --- crowdfund -----------------------------------------------------------------------------


def campaign(goal: int = 100, deadline: int = 10) -> Host:
    host = Host("crowdfund")
    host.call(ALICE, "init", goal, deadline)
    return host


def test_crowdfund_that_succeeds() -> None:
    host = campaign()
    assert host.view("status") == "open"
    assert [host.view(name) for name in ("owner", "goal", "deadline")] == [ALICE, 100, 10]
    host.call(BOB, "contribute", value=60)
    refuses(host, "the goal has not been reached", ALICE, "claim")
    host.call(CAROL, "contribute", value=30)
    host.call(BOB, "contribute", value=20)
    assert host.view("raised") == host.held == 110
    assert host.view("contribution_of", BOB) == 80
    refuses(host, "only the owner can claim", MALLORY, "claim")
    host.call(ALICE, "claim")
    assert host.held == 0
    assert host.balances[ALICE] == 1110
    assert host.view("status") == "claimed"
    assert host.events == [
        *[("contributed", amount) for amount in (60, 30, 20)],
        ("claimed", 110),
    ]

    refuses(host, "already been claimed", ALICE, "claim")
    refuses(host, "the campaign is not open", CAROL, "contribute", value=5)
    host.height = 10
    refuses(host, "the goal was reached", BOB, "refund")


def test_crowdfund_that_fails() -> None:
    host = campaign()
    host.call(BOB, "contribute", value=60)
    host.call(CAROL, "contribute", value=39)
    host.height = 9
    refuses(host, "not over yet", BOB, "refund")
    host.height = 10
    refuses(host, "the campaign is over", CAROL, "contribute", value=1)
    refuses(host, "the goal has not been reached", ALICE, "claim")
    refuses(host, "nothing to refund", MALLORY, "refund")
    host.call(BOB, "refund")
    refuses(host, "nothing to refund", BOB, "refund")
    assert host.view("contribution_of", BOB) == 0
    refuses(host, "the goal has not been reached", ALICE, "claim")
    host.height = 10_000  # there is no hurry
    host.call(CAROL, "refund")
    assert host.held == 0
    assert set(host.balances.values()) == {0, 1000}
    assert host.events[-2:] == [("refunded", 60), ("refunded", 39)]


def test_crowdfund_the_last_block_and_the_first_one_too_late() -> None:
    host = campaign(goal=1)
    host.height = 9
    host.call(BOB, "contribute", value=1)
    host.height = 10
    refuses(host, "the campaign is over", BOB, "contribute", value=1)
    refuses(host, "the goal was reached", BOB, "refund")
    host.height = 500
    host.call(ALICE, "claim")  # a success does not expire
    assert host.held == 0


def test_crowdfund_terms_are_set_once() -> None:
    host = Host("crowdfund")
    host.height = 5
    refuses(host, "the goal must be positive", ALICE, "init", 0, 10)
    refuses(host, "expected an integer", ALICE, "init", "100", 10)
    refuses(host, "the deadline must be a later block", ALICE, "init", 100, 5)
    refuses(host, "the campaign is not open", BOB, "contribute", value=5)
    refuses(host, "has not started", BOB, "refund")
    refuses(host, "has not started", ALICE, "claim")
    refuses(host, "only the owner can claim", MALLORY, "claim")
    host.call(ALICE, "init", 100, 6)
    refuses(host, "already started", ALICE, "init", 1, 100)
    refuses(host, "send some coins", BOB, "contribute")
    host.call(ALICE, "contribute", value=100)
    host.call(ALICE, "claim")
    refuses(host, "already started", ALICE, "init", 1, 100)


@pytest.mark.parametrize("goal", [50, 51])
def test_crowdfund_coins_can_leave_even_when_the_storage_is_full(goal: int) -> None:
    host = campaign(goal)
    host.call(BOB, "contribute", value=50)
    fill_storage(host)
    refuses(host, "more than 1024 keys", CAROL, "contribute", value=1)
    host.height = 10
    if goal == 50:
        host.call(ALICE, "claim")
    else:
        host.call(BOB, "refund")
    assert host.held == 0


def test_crowdfund_contributions_cannot_overflow() -> None:
    host = campaign(goal=MAX_INT)
    host.balances = {BOB: MAX_INT, CAROL: 1, host.address: 0}
    host.call(BOB, "contribute", value=MAX_INT - 5)
    host.storage["raised"] = MAX_INT  # impossible with real coins
    refuses(host, "integer overflow", CAROL, "contribute", value=1)


def test_crowdfund_coins_of_the_deployment_are_nobodys() -> None:
    """The documentation says that they are locked; at least nobody else can take them."""
    host = campaign(goal=10)
    host.balances[host.address] = 500
    host.call(MALLORY, "contribute", value=10)
    host.call(ALICE, "claim")
    assert host.balances[ALICE] == 1010
    assert host.held == 500


# --- escrow --------------------------------------------------------------------------------


def deal() -> Host:
    """Alice buys from Bob for 70, Carol is the arbiter, and block 10 is the deadline."""
    host = Host("escrow")
    host.call(ALICE, "deposit", BOB, CAROL, 10, value=70)
    return host


def test_escrow_shows_its_terms() -> None:
    host = deal()
    names = ("status", "buyer", "seller", "arbiter", "deadline", "amount")
    assert [host.view(name) for name in names] == ["funded", ALICE, BOB, CAROL, 10, 70]
    assert host.held == 70


@pytest.mark.parametrize("judge", [ALICE, CAROL])
@pytest.mark.parametrize("height", [1, 9, 10, 99])
def test_escrow_release_pays_the_seller(judge: str, height: int) -> None:
    host = deal()
    host.height = height
    host.call(judge, "release")
    assert (host.balances[ALICE], host.balances[BOB], host.held) == (930, 1070, 0)
    assert host.view("status") == "released"
    assert host.events == [("deposited", 70), ("released", 70)]


@pytest.mark.parametrize(("judge", "height"), [(BOB, 1), (CAROL, 1), (ALICE, 10), (BOB, 10)])
def test_escrow_refund_pays_the_buyer(judge: str, height: int) -> None:
    host = deal()
    host.height = height
    host.call(judge, "refund")
    assert set(host.balances.values()) == {1000, 0}
    assert host.view("status") == "refunded"
    assert host.events == [("deposited", 70), ("refunded", 70)]


def test_escrow_nobody_can_decide_in_their_own_favour() -> None:
    host = deal()
    host.height = 9
    refuses(host, "only the buyer or the arbiter", BOB, "release")
    refuses(host, "only the seller or the arbiter", ALICE, "refund")
    refuses(host, "only the buyer or the arbiter", MALLORY, "release")
    refuses(host, "only the seller or the arbiter", MALLORY, "refund")
    host.height = 10
    refuses(host, "only the buyer or the arbiter", BOB, "release")
    refuses(host, "only the seller or the arbiter", MALLORY, "refund")


@pytest.mark.parametrize("ending", ["release", "refund"])
def test_escrow_is_settled_only_once(ending: str) -> None:
    host = deal()
    host.balances[host.address] += 500  # even if there were coins left
    host.call(CAROL, ending)
    host.height = 50
    for caller in (ALICE, BOB, CAROL):
        refuses(host, "nothing to release", caller, "release")
        refuses(host, "nothing to refund", caller, "refund")
        refuses(host, "a deal already", caller, "deposit", BOB, CAROL, 90, value=1)
    assert host.held == 500


def test_escrow_checks_the_deal() -> None:
    host = Host("escrow")
    host.height = 5
    refuses(host, "nothing to release", ALICE, "release")
    refuses(host, "nothing to refund", ALICE, "refund")
    refuses(host, "send the price", ALICE, "deposit", BOB, CAROL, 10)
    refuses(host, "a later block", ALICE, "deposit", BOB, CAROL, 5, value=1)
    refuses(host, "expected an integer", ALICE, "deposit", BOB, CAROL, "10", value=1)
    refuses(host, "not a valid address", ALICE, "deposit", "bob", CAROL, 10, value=1)
    refuses(host, "not a valid address", ALICE, "deposit", BOB, "carol", 10, value=1)
    refuses(host, "cannot be paid", ALICE, "deposit", SOME_CONTRACT, CAROL, 10, value=1)
    refuses(host, "cannot be paid", ALICE, "deposit", BOB, host.address, 10, value=1)
    # As an arbiter, Bob could release the coins to himself, and Alice could refund them.
    refuses(host, "neither the buyer nor the seller", ALICE, "deposit", BOB, BOB, 10, value=1)
    refuses(host, "neither the buyer nor the seller", ALICE, "deposit", BOB, ALICE, 10, value=1)
    assert host.storage == {}
    host.call(ALICE, "deposit", BOB, CAROL, 6, value=1)
    refuses(host, "a deal already", MALLORY, "deposit", MALLORY, MALLORY, 10, value=1)


# --- name_registry ---------------------------------------------------------------------------


def registry() -> Host:
    host = Host("name_registry")
    host.call(ALICE, "init", 25)
    return host


def test_registry() -> None:
    host = registry()
    assert (host.view("operator"), host.view("price")) == (ALICE, 25)
    assert host.view("lookup", "bob") == 0
    host.call(BOB, "register", "bob", value=25)
    assert host.view("lookup", "bob") == BOB
    assert (host.balances[ALICE], host.balances[BOB]) == (1025, 975)
    refuses(host, "the name is taken", MALLORY, "register", "bob", value=25)
    refuses(host, "the name is taken", BOB, "register", "bob", value=25)

    host.call(BOB, "transfer_name", "bob", CAROL)
    assert host.view("lookup", "bob") == CAROL
    refuses(host, "only the owner of a name", BOB, "transfer_name", "bob", BOB)
    host.call(CAROL, "transfer_name", "bob", CAROL)
    assert host.view("lookup", "bob") == CAROL
    assert [name for name, _ in host.events] == ["registered", "transferred", "transferred"]
    assert host.held == 0


def test_registry_gives_the_change_back() -> None:
    host = registry()
    host.call(BOB, "register", "bob", value=500)
    host.call(ALICE, "register", "alice", value=30)  # the operator pays herself
    assert (host.balances[ALICE], host.balances[BOB], host.held) == (1025, 975, 0)


def test_registry_refusals() -> None:
    host = Host("name_registry")
    refuses(host, "the registry is not open yet", BOB, "register", "bob", value=25)
    refuses(host, "the price must be positive", ALICE, "init", 0)
    refuses(host, "expected an integer", ALICE, "init", "25")
    host.call(ALICE, "init", 1)
    refuses(host, "already open", ALICE, "init", 25)
    host = registry()
    refuses(host, "send at least the price", BOB, "register", "bob", value=24)
    refuses(host, "send at least the price", BOB, "register", "bob")
    refuses(host, "the name is empty", BOB, "register", "", value=25)
    refuses(host, "only the owner of a name", BOB, "transfer_name", "free", BOB)
    host.call(BOB, "register", "bob", value=25)
    refuses(host, "only the owner of a name", ALICE, "transfer_name", "bob", ALICE)
    refuses(host, "not a valid address", BOB, "transfer_name", "bob", "carol")
    refuses(host, "cannot be paid", BOB, "transfer_name", "bob", SOME_CONTRACT)
    fill_storage(host)
    refuses(host, "more than 1024 keys", CAROL, "register", "carol", value=25)


def test_registry_names_cannot_touch_the_settings() -> None:
    host = registry()
    for name in ("operator", "price", "name:", "name:bob", "init"):
        assert host.view("lookup", name) == 0
        host.call(MALLORY, "register", name, value=25)
        assert host.view("lookup", name) == MALLORY
    assert (host.view("operator"), host.view("price")) == (ALICE, 25)
    assert host.view("lookup", "bob") == 0


def test_registry_long_and_numeric_names() -> None:
    host = registry()
    host.call(BOB, "register", "x" * 251, value=25)
    refuses(host, "CONCAT", BOB, "register", "x" * 252, value=25)
    host.call(BOB, "register", 7, value=25)
    assert host.view("lookup", "7") == BOB
    refuses(host, "the name is taken", CAROL, "register", "7", value=25)


# --- voting ----------------------------------------------------------------------------------


def ballot(options: int = 3) -> Host:
    host = Host("voting")
    host.call(ALICE, "init", "Lunch? 1 pizza, 2 sushi, 3 salad", options, 10)
    return host


def test_voting() -> None:
    host = ballot()
    assert host.view("question") == "Lunch? 1 pizza, 2 sushi, 3 salad"
    assert (host.view("options"), host.view("deadline")) == (3, 10)
    assert host.view("leader") == 0
    host.call(ALICE, "vote", 1)
    host.call(BOB, "vote", 2)
    assert host.view("leader") == 1  # a tie
    host.call(CAROL, "vote", 2)
    assert [host.view("tally", option) for option in (1, 2, 3, 4)] == [1, 2, 0, 0]
    assert host.view("leader") == 2
    assert host.view("vote_of", CAROL) == 2
    assert host.view("vote_of", MALLORY) == 0
    assert host.events == [("voted", 1), ("voted", 2), ("voted", 2)]


def test_voting_happens_once_per_address_and_in_time() -> None:
    host = ballot()
    host.call(ALICE, "vote", 1)
    refuses(host, "you have already voted", ALICE, "vote", 1)
    refuses(host, "you have already voted", ALICE, "vote", 2)
    host.height = 9
    host.call(BOB, "vote", 3)
    host.height = 10
    refuses(host, "the ballot is closed", CAROL, "vote", 1)
    assert [host.view("tally", option) for option in (1, 2, 3)] == [1, 0, 1]


def test_voting_refusals() -> None:
    host = Host("voting")
    host.height = 5
    refuses(host, "not open yet", ALICE, "vote", 1)
    refuses(host, "2 to 10 options", ALICE, "init", "?", 1, 10)
    refuses(host, "2 to 10 options", ALICE, "init", "?", 11, 10)
    refuses(host, "expected an integer", ALICE, "init", "?", "2", 10)
    refuses(host, "a later block", ALICE, "init", "?", 2, 5)
    host.call(ALICE, "init", "?", 2, 6)
    refuses(host, "already open", ALICE, "init", "!", 3, 100)
    refuses(host, "no such option", ALICE, "vote", 0)
    refuses(host, "no such option", ALICE, "vote", 3)
    refuses(host, "expected an integer", ALICE, "vote", "1")
    fill_storage(host)
    refuses(host, "more than 1024 keys", ALICE, "vote", 1)


def test_voting_leader_of_a_large_ballot() -> None:
    host = ballot(options=10)
    votes = [4, 10, 7, 10, 4, 10, 7]
    for number, option in enumerate(votes):
        host.call(person(100 + number), "vote", option)
    assert host.view("leader") == 10
    host.call(person(200), "vote", 4)
    assert host.view("leader") == 4  # 3 votes each: the lowest option


# --- Whatever people do ------------------------------------------------------------------------


def play(host: Host, rng: random.Random, moves: list[tuple[Any, ...]]) -> set[str]:
    """Let everybody call random methods, and return the ones that worked."""
    payable = {method.name for method in host.example.methods if method.payable}
    worked = set()
    for _ in range(60):
        host.height += rng.choice((0, 0, 0, 1))
        caller = rng.choice((ALICE, BOB, CAROL, MALLORY))
        method, *args = rng.choice(moves)
        value = rng.choice((1, 20, 45)) if method in payable or rng.random() < 0.1 else 0
        try:
            host.call(caller, method, *args, value=min(value, host.balances[caller]))
            worked.add(method)
        except RevertedError:
            pass
        assert sum(host.balances.values()) == 4000
    return worked


def test_token_balances_always_add_up_to_the_supply() -> None:
    rng = random.Random(1)
    people = (ALICE, BOB, CAROL, MALLORY)
    moves: list[tuple[Any, ...]] = [("mint", who, 50) for who in people]
    moves += [("transfer", who, amount) for who in people for amount in (1, 30, 80)]
    for _ in range(10):
        host = Host("token")
        assert play(host, rng, moves) == {"mint", "transfer"}
        balances = [host.view("balance_of", who) for who in people]
        assert sum(int(balance or 0) for balance in balances) == host.view("total_supply")


def test_crowdfund_only_pays_what_it_owes() -> None:
    rng = random.Random(2)
    endings = set()
    for _ in range(30):
        host = campaign(goal=rng.choice((100, 400)), deadline=12)
        moves = [("contribute",)] * 4 + [("claim",), ("refund",), ("init", 1, 99)]
        worked = play(host, rng, moves)
        assert not {"claim", "refund"} <= worked
        endings |= worked
        owed = sum(int(host.view("contribution_of", who) or 0) for who in host.balances)
        if host.view("status") == "open":
            assert host.held == owed
        else:
            assert host.held == 0
            assert host.balances[ALICE] >= 1000
        for contributor in (BOB, CAROL, MALLORY):
            given = int(host.view("contribution_of", contributor) or 0)
            assert host.balances[contributor] == 1000 - given
    assert endings == {"contribute", "claim", "refund"}


def test_escrow_only_pays_the_two_parties() -> None:
    rng = random.Random(3)
    endings = set()
    for _ in range(30):
        host = deal()
        moves = [("deposit", MALLORY, MALLORY, 99), ("release",), ("refund",), ("status",)]
        endings |= play(host, rng, moves)
        assert host.balances[CAROL] == host.balances[MALLORY] == 1000
        assert host.balances[ALICE] in (930, 1000)
        assert host.held == 0
    assert endings == {"release", "refund", "status"}


def test_registry_never_keeps_coins() -> None:
    rng = random.Random(4)
    for _ in range(10):
        host = registry()
        moves: list[tuple[Any, ...]] = [("register", name) for name in "abcdefgh"]
        moves += [("transfer_name", name, who) for name in "abc" for who in (BOB, CAROL)]
        assert "register" in play(host, rng, [*moves, ("init", 1)])
        assert host.held == 0
        assert all(host.balances[who] <= 1000 for who in (BOB, CAROL, MALLORY))


def test_the_comments_say_how_many_people_fit() -> None:
    token, fund, names, votes = Host("token"), campaign(), registry(), ballot(options=10)
    people = [person(number) for number in range(100, 110)]
    for option, who in enumerate(people, start=1):
        fund.balances[who] = names.balances[who] = 25
        token.call(ALICE, "mint", who, 1)
        fund.call(who, "contribute", value=25)
        names.call(who, "register", who, value=25)
        votes.call(who, "vote", option)
    for host, comment in (
        (token, "hence {} holders"),
        (fund, "hence {} contributors"),
        (names, "hence {} names"),
        (votes, "hence at least {} voters"),
    ):
        room = MAX_STORAGE_KEYS - (len(host.storage) - len(people))
        assert comment.format(room) in host.example.source


def test_a_small_fee_pays_for_any_call() -> None:
    """A fee of 5 buys 500 gas. This keeps the examples affordable in the demo."""
    hosts = [campaign(goal=1), deal(), registry(), ballot(options=10), Host("token")]
    hosts[0].call(BOB, "contribute", value=1)
    hosts[0].call(ALICE, "claim")
    hosts[1].call(CAROL, "refund")
    hosts[2].call(BOB, "register", "bob", value=30)
    hosts[2].call(BOB, "transfer_name", "bob", CAROL)
    hosts[3].call(ALICE, "vote", 1)
    hosts[4].call(ALICE, "mint", BOB, 5)
    hosts[4].call(BOB, "transfer", CAROL, 5)
    assert max(host.most_gas for host in hosts) <= 500
    # The most expensive method only reads. The default fee would pay for it as well.
    for option in range(1, 11):
        for number in range(option):
            hosts[3].call(person(100 * option + number), "vote", option)
    assert hosts[3].view("leader") == 10
    assert 500 < hosts[3].most_gas <= DEFAULT_CALL_FEE * GAS_PER_FEE


# --- On a real chain ---------------------------------------------------------------------------


def test_crowdfund_attacked_with_signed_transactions() -> None:
    alice, bob, mallory, miner = (
        Wallet.from_demo_name(name) for name in ("alice", "bob", "mallory", "miner")
    )
    chain = Blockchain(
        ChainConfig(
            leading_zeros=0,
            allocations={wallet.address: 1000 for wallet in (alice, bob, mallory)},
        )
    )

    def mine(*transactions: Transaction) -> list[str | None]:
        """Mine a block with the transactions, by fee, and tell why each one failed."""
        for transaction in transactions:
            assert chain.add_transaction(transaction)
        block = chain.mine_block(miner.address)
        assert block is not None
        assert len(block.transactions) == len(transactions) + 1
        return [receipt.error for receipt in chain.receipts(block.hash)[1:]]

    mine(alice.deploy(chain, "crowdfund", EXAMPLES["crowdfund"].code, fee=32))
    (contract,) = chain.contracts()
    fund = contract.address

    # Mallory sees Alice's `init` and offers a higher fee to be the first.
    assert mine(
        mallory.call(chain, fund, "init", 1, MAX_INT, fee=20),
        alice.call(chain, fund, "init", 100, 50),
    ) == ["only the owner can start the campaign", None]
    assert chain.dry_run(fund, "goal").return_value == 100

    # A fee that is too low loses the fee and not the contribution.
    payment = bob.call(chain, fund, "contribute", amount=100)
    assert mine(payment) == [None]
    assert mine(mallory.call(chain, fund, "contribute", amount=100, fee=1)) == ["out of gas"]
    assert chain.balance_of(mallory.address) == 1000 - 20 - 1
    with pytest.raises(InvalidTransactionError, match="already used"):
        chain.add_transaction(payment)

    # Alice tries to claim twice in the same block.
    sequence = chain.next_sequence(alice.address)
    assert mine(
        alice.call(chain, fund, "claim", sequence=sequence),
        alice.call(chain, fund, "claim", sequence=sequence + 1),
    ) == [None, "the coins have already been claimed"]
    assert chain.balance_of(alice.address) == 1000 - 32 - 3 * 10 + 100
    assert chain.balance_of(bob.address) == 1000 - 10 - 100
    assert chain.balance_of(fund) == 0
    assert chain.is_chain_valid()


# --- docs/contracts.md -------------------------------------------------------------------------

GUIDE = (Path(__file__).parent.parent / "docs" / "contracts.md").read_text(encoding="utf-8")


def test_the_table_of_instructions_is_up_to_date() -> None:
    lines = ["| Instruction | Gas | Stack | What it does |", "| --- | ---: | --- | --- |"]
    for name, opcode in OPCODES.items():
        written = f"{name} {opcode.operand}" if opcode.operand else name
        lines.append(f"| `{written}` | {opcode.gas} | `{opcode.effect}` | {opcode.summary} |")
    table = "\n".join(lines)
    assert f"\n\n{table}\n\n" in GUIDE, f"the table in docs/contracts.md must be\n{table}"


def test_the_numbers_of_the_guide_are_those_of_the_code() -> None:
    for name, number in {
        "A fee of 1 coin buys": f"{GAS_PER_FEE} gas",
        "Fee of `wallet.call` unless you choose another": f"{DEFAULT_CALL_FEE} coins,",
        "Most gas for one call, whatever the fee": f"{MAX_GAS:,}",
        "Most gas for all the calls of a block": f"{MAX_BLOCK_GAS:,}",
        "Fee of a deployment": f"1 coin per {GAS_PER_FEE // GAS_PER_BYTE} bytes",
        "Instructions in a contract": f"{MAX_CODE_LENGTH:,}",
        "Bytes in the deployment transaction": f"{MAX_TRANSACTION_SIZE:,}",
        "Values on the stack": f"{MAX_STACK}",
        "Characters in a text": f"{MAX_STRING}",
        "Keys in the storage": f"{MAX_STORAGE_KEYS:,}",
        "Events in a call": f"{MAX_EVENTS}",
        "Arguments of a call": f"{MAX_ARGS}",
        "Characters in the name of a contract": f"{MAX_NAME}",
    }.items():
        assert f"\n| {name} | {number} " in GUIDE
    assert f"from 0 to {MAX_INT:,} " in GUIDE
    assert re.findall(r"^\| `(\w+)` \|.*\|$", GUIDE.split("## The examples")[1], re.M) == list(
        EXAMPLES
    )


def test_the_programs_of_the_guide_do_what_it_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    blocks = re.findall(r"^```(\w+)\n(.*?)^```$", GUIDE, re.M | re.S)
    names: dict[str, Any] = {}
    for language, text in blocks:
        if language == "asm":
            program = parse(text)
            Path(f"{program.name or 'fragment'}.asm").write_text(text, encoding="utf-8")
        elif language == "python":
            exec(compile(text, "docs/contracts.md", "exec"), names)
        else:
            assert capsys.readouterr().out == text
    assert [language for language, _ in blocks] == [
        "asm",
        "python",
        "text",
        "python",
        "text",
        "asm",
    ]
    assert capsys.readouterr().out == ""
