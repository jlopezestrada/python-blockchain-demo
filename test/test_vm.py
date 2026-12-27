"""The virtual machine: every instruction, every limit, and hostile programs."""

import json
import random
from collections.abc import Mapping
from typing import Any

import pytest

from blockchain_demo.contracts import vm
from blockchain_demo.contracts.vm import (
    MAX_CODE_LENGTH,
    MAX_EVENTS,
    MAX_GAS,
    MAX_STACK,
    MAX_STORAGE_KEYS,
    MAX_STRING,
    OPCODES,
    Code,
    ExecutionContext,
    ExecutionResult,
    Trace,
    TraceStep,
    Value,
    code_to_json,
    execute,
    is_value,
    validate_code,
)
from blockchain_demo.crypto import base58check_encode, contract_address
from blockchain_demo.errors import ContractError
from blockchain_demo.utils import MAX_INT

ALICE = base58check_encode(0x19, bytes([1]) * 20)
BOB = base58check_encode(0x19, bytes([2]) * 20)
CAROL = base58check_encode(0x19, bytes([3]) * 20)
CONTRACT = contract_address(ALICE, 0)
OTHER_CONTRACT = contract_address(ALICE, 1)


def run(
    *code: Any,
    storage: Mapping[str, Value] | None = None,
    balances: Mapping[str, int] | None = None,
    args: tuple[Any, ...] = (),
    value: int = 0,
    gas_limit: int = MAX_GAS,
    trace: Trace | None = None,
) -> ExecutionResult:
    known = balances or {}
    context = ExecutionContext(
        contract=CONTRACT,
        creator=CAROL,
        caller=ALICE,
        value=value,
        args=args,
        height=12,
        timestamp=1_700_000_000_000,
        gas_limit=gas_limit,
        balance_of=lambda address: known.get(address, 0),
    )
    return execute(code, storage or {}, context, trace)


def returned(*code: Any, **world: Any) -> Value | None:
    result = run(*code, ("RETURN",), **world)
    assert result.success, result.error
    return result.return_value


def error(*code: Any, **world: Any) -> str:
    result = run(*code, **world)
    assert not result.success
    assert result.return_value is None
    assert result.transfers == ()
    assert result.events == ()
    assert result.storage == dict(world.get("storage") or {})
    assert result.error
    return result.error


def push(*values: Value) -> tuple[tuple[str, Value], ...]:
    return tuple(("PUSH", value) for value in values)


# --- Instructions ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("left", "name", "right", "expected"),
    [
        (7, "ADD", 2, 9),
        (MAX_INT - 1, "ADD", 1, MAX_INT),
        (7, "SUB", 2, 5),
        (7, "SUB", 7, 0),
        (7, "MUL", 2, 14),
        (7, "DIV", 2, 3),
        (7, "MOD", 2, 1),
        (2, "LT", 7, 1),
        (7, "LT", 7, 0),
        (7, "GT", 2, 1),
        (7, "GT", 7, 0),
        (7, "LE", 7, 1),
        (8, "LE", 7, 0),
        (7, "GE", 7, 1),
        (6, "GE", 7, 0),
        (3, "AND", 5, 1),
        (3, "AND", 0, 0),
        (0, "OR", 5, 1),
        (0, "OR", 0, 0),
        (5, "EQ", 5, 1),
        ("a", "EQ", "a", 1),
        ("5", "EQ", 5, 0),
        (0, "EQ", "", 0),
        (5, "NE", 5, 0),
        ("5", "NE", 5, 1),
        ("a", "CONCAT", "b", "ab"),
        ("n:", "CONCAT", 12, "n:12"),
        (1, "CONCAT", 2, "12"),
        ("", "CONCAT", MAX_INT, "9007199254740991"),
    ],
)
def test_binary_instructions(left: Value, name: str, right: Value, expected: Value) -> None:
    result = returned(*push(left, right), (name,))
    assert result == expected
    assert type(result) is type(expected)  # comparisons give 1 and 0, not True and False


@pytest.mark.parametrize("name", ["ADD", "SUB", "MUL", "DIV", "MOD", "LT", "GT", "LE", "GE"])
@pytest.mark.parametrize("operands", [("a", 1), (1, "a"), ("a", "b")])
def test_numbers_and_texts_do_not_mix(name: str, operands: tuple[Value, Value]) -> None:
    assert error(*push(*operands), (name,)) == (
        f"{name} at instruction 2: expected an integer, found a text"
    )


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ((*push(MAX_INT, 1), ("ADD",)), "integer overflow"),
        ((*push(MAX_INT, MAX_INT), ("MUL",)), "integer overflow"),
        ((*push(2, 3), ("SUB",)), "the result is below zero"),
        ((*push(2, 0), ("DIV",)), "division by zero"),
        ((*push(2, 0), ("MOD",)), "division by zero"),
        ((*push("a" * 200, "b" * 57), ("CONCAT",)), "not an integer or a text of at most 256"),
        ((*push("a"), ("NOT",)), "expected an integer"),
        ((*push("a", 1), ("AND",)), "expected an integer"),
        ((*push("a", 1), ("OR",)), "expected an integer"),
        ((*push("a"), ("ASSERT", "no")), "expected an integer"),
        ((*push("a"), ("JUMPI", 0)), "expected an integer"),
        ((*push(1), ("SLOAD",)), "expected a text"),
        ((*push(1, 1), ("SSTORE",)), "expected a text"),
        ((*push(1), ("BALANCE",)), "expected a text"),
        ((*push("nobody"), ("BALANCE",)), "not a valid address"),
        ((("ARG", 0),), "argument 0 is missing"),
    ],
)
def test_faults(code: Code, reason: str) -> None:
    message = error(*code)
    assert reason in message
    assert message.startswith(f"{code[-1][0]} at instruction {len(code) - 1}: ")


def test_not() -> None:
    assert returned(("PUSH", 0), ("NOT",)) == 1
    assert returned(("PUSH", 5), ("NOT",)) == 0


def test_concat_up_to_the_limit() -> None:
    assert returned(*push("a" * 200, "b" * 56), ("CONCAT",)) == "a" * 200 + "b" * 56


def test_dup_and_swap() -> None:
    assert returned(*push("a", "b", "c"), ("DUP", 0)) == "c"
    assert returned(*push("a", "b", "c"), ("DUP", 2)) == "a"
    assert returned(*push("a", "b", "c"), ("SWAP", 2)) == "a"
    assert returned(*push("a", "b", "c"), ("SWAP", 2), ("POP",), ("POP",)) == "c"
    assert returned(*push("a", "b", "c"), ("SWAP", 1)) == "b"
    assert "enough values" in error(*push("a"), ("DUP", 1))
    assert "enough values" in error(*push("a"), ("SWAP", 1))


@pytest.mark.parametrize("name", [name for name, opcode in OPCODES.items() if opcode.pops])
def test_missing_inputs(name: str) -> None:
    operand: dict[vm.Operand | None, tuple[Value, ...]] = {
        None: (),
        vm.Operand.TARGET: (0,),
        vm.Operand.TEXT: ("text",),
    }
    code = (*push(*[1] * (OPCODES[name].pops - 1)), (name, *operand[OPCODES[name].operand]))
    assert "the stack does not hold enough values" in error(*code)


def test_jumps() -> None:
    assert returned(("JUMP", 2), ("REVERT", "skipped"), ("PUSH", 1)) == 1
    choose = (("ARG", 0), ("JUMPI", 4), ("PUSH", "no"), ("RETURN",), ("PUSH", "yes"))
    assert returned(*choose, args=(1,)) == "yes"
    assert returned(*choose, args=(7,)) == "yes"
    assert returned(*choose, args=(0,)) == "no"


def test_a_loop() -> None:
    """10 + 9 + ... + 1, with the sum below the counter."""
    code = (
        *push(0, 10),
        ("DUP", 0),  # 2: sum n n
        ("NOT",),
        ("JUMPI", 13),
        ("DUP", 0),
        ("SWAP", 2),  # n n sum
        ("ADD",),  # n sum
        ("SWAP", 1),  # sum n
        ("PUSH", 1),
        ("SUB",),
        ("JUMP", 2),
        ("STOP",),
        ("POP",),  # 13
    )
    assert returned(*code) == 55


def test_the_world_of_a_call() -> None:
    assert returned(("CALLER",)) == ALICE
    assert returned(("CREATOR",)) == CAROL
    assert returned(("SELF",)) == CONTRACT
    assert returned(("VALUE",), value=9) == 9
    assert returned(("HEIGHT",)) == 12
    assert returned(("TIMESTAMP",)) == 1_700_000_000_000
    assert returned(("ARGC",), args=("a", 1, "b")) == 3
    assert returned(("ARG", 1), args=("a", 1, "b")) == 1
    assert "argument 3 is missing" in error(("ARG", 3), args=("a", 1, "b"))


def test_ways_to_end() -> None:
    assert run(("STOP",), ("REVERT", "never")).success
    assert run(("PUSH", 1), ("STOP",)).return_value is None
    assert run(("PUSH", 1)).success  # running off the end
    assert run(("PUSH", 1)).return_value is None
    assert error(("REVERT", "I refuse")) == "I refuse"
    assert error(("PUSH", 0), ("ASSERT", "must hold")) == "must hold"
    assert run(("PUSH", 3), ("ASSERT", "must hold")).success
    # A failure always has a reason, so nobody can take it for a success.
    assert error(("REVERT", "")) == "the contract gave no reason"


# --- Storage, events and coins -----------------------------------------------------------


def test_storage_is_read_and_written() -> None:
    before: dict[str, Value] = {"old": 1, "text": "abc"}
    result = run(
        *push("new", "key"),
        ("SSTORE",),
        *push(0, "old"),
        ("SSTORE",),
        *push(0, "missing"),
        ("SSTORE",),
        *push("", "empty"),
        ("SSTORE",),
        storage=before,
    )
    assert result.storage == {"text": "abc", "key": "new", "empty": ""}
    assert before == {"old": 1, "text": "abc"}  # the host decides, nothing changes here
    assert returned(("PUSH", "text"), ("SLOAD",), storage=before) == "abc"
    assert returned(("PUSH", "missing"), ("SLOAD",), storage=before) == 0


def test_a_revert_undoes_everything() -> None:
    code = (
        *push(1, "key"),
        ("SSTORE",),
        *push(ALICE, 5),
        ("TRANSFER",),
        ("PUSH", 1),
        ("LOG", "event"),
        ("REVERT", "changed my mind"),
    )
    assert run(*code[:-1], balances={CONTRACT: 5}, storage={"key": 7}).success
    # `error` checks that the storage is back and that transfers and events are gone.
    assert error(*code, balances={CONTRACT: 5}, storage={"key": 7}) == "changed my mind"


def test_storage_has_a_maximum_number_of_keys() -> None:
    full: dict[str, Value] = {str(number): 1 for number in range(MAX_STORAGE_KEYS)}
    store = (*push(2, "new"), ("SSTORE",))
    assert "more than 1024 keys" in error(*store, storage=full)
    assert run(*push(2, "5"), ("SSTORE",), storage=full).storage["5"] == 2
    assert run(*push(0, "5"), ("SSTORE",), *store, storage=full).storage["new"] == 2


def test_events() -> None:
    result = run(("PUSH", 5), ("LOG", "five"), ("PUSH", "x"), ("LOG", "text"))
    assert result.events == (("five", 5), ("text", "x"))
    log = (("PUSH", 1), ("LOG", "e"))
    assert len(run(*log * MAX_EVENTS).events) == MAX_EVENTS
    assert "more than 64 events" in error(*log * (MAX_EVENTS + 1))


def test_payouts() -> None:
    def pay(recipient: str, amount: int) -> tuple[Any, ...]:
        return (*push(recipient, amount), ("TRANSFER",))

    balances = {CONTRACT: 10}
    result = run(*pay(ALICE, 4), *pay(BOB, 5), *pay(ALICE, 1), balances=balances)
    assert result.transfers == ((ALICE, 4), (BOB, 5), (ALICE, 1))
    assert "cannot afford" in error(*pay(ALICE, 4), *pay(BOB, 7), balances=balances)
    assert "a contract cannot be paid" in error(*pay(CONTRACT, 1), balances=balances)
    assert "a contract cannot be paid" in error(*pay(OTHER_CONTRACT, 1), balances=balances)
    assert "not a valid address" in error(*pay(ALICE[:-1], 1), balances=balances)
    assert "expected a text" in error(*push(1, 1), ("TRANSFER",), balances=balances)
    assert "expected an integer" in error(*push(ALICE, "1"), ("TRANSFER",), balances=balances)


def test_paying_nothing_only_checks_the_address() -> None:
    assert run(*push(ALICE, 0), ("TRANSFER",)).transfers == ()
    assert "not a valid address" in error(*push("bob", 0), ("TRANSFER",))
    assert "a contract cannot be paid" in error(*push(OTHER_CONTRACT, 0), ("TRANSFER",))


def test_balance_takes_the_payouts_of_the_call_into_account() -> None:
    balances = {CONTRACT: 10, ALICE: 100}

    def balance_after_payouts(address: str) -> Value | None:
        return returned(
            *push(ALICE, 3),
            ("TRANSFER",),
            *push(ALICE, 2),
            ("TRANSFER",),
            ("PUSH", address),
            ("BALANCE",),
            balances=balances,
        )

    assert balance_after_payouts(ALICE) == 105
    assert balance_after_payouts(CONTRACT) == 5
    assert balance_after_payouts(BOB) == 0
    assert balance_after_payouts(OTHER_CONTRACT) == 0


# --- Gas and other limits ----------------------------------------------------------------

GAS = {
    **dict.fromkeys(("PUSH", "POP", "DUP", "SWAP", "REVERT", "RETURN", "STOP"), 1),
    **dict.fromkeys(("CALLER", "CREATOR", "SELF", "VALUE", "HEIGHT", "TIMESTAMP"), 1),
    **dict.fromkeys(("ARGC", "ARG"), 1),
    **dict.fromkeys(("ADD", "SUB", "MUL", "DIV", "MOD", "NOT", "AND", "OR"), 2),
    **dict.fromkeys(("EQ", "NE", "LT", "GT", "LE", "GE", "JUMP", "ASSERT"), 2),
    **dict.fromkeys(("CONCAT", "JUMPI"), 3),
    **{"BALANCE": 5, "SLOAD": 10, "LOG": 10, "SSTORE": 50, "TRANSFER": 50},
}


def test_the_price_list() -> None:
    """Prices are part of the protocol: changing one splits the network."""
    assert {name: opcode.gas for name, opcode in OPCODES.items()} == GAS


def test_gas_is_paid_before_the_instruction_runs() -> None:
    code = (*push(1, "key"), ("SSTORE",))
    assert run(*code, gas_limit=52).gas_used == 52
    assert run(*code, gas_limit=52).success
    result = run(*code, gas_limit=51)
    assert not result.success
    assert result.error == "out of gas"
    assert result.gas_used == 51


@pytest.mark.parametrize("gas_limit", [0, -5])
def test_nothing_runs_without_gas(gas_limit: int) -> None:
    result = run(("STOP",), gas_limit=gas_limit)
    assert (result.success, result.error, result.gas_used) == (False, "out of gas", 0)


def test_an_endless_loop_ends() -> None:
    result = run(("JUMP", 0), gas_limit=1000)
    assert (result.error, result.gas_used) == ("out of gas", 1000)
    # However much was paid, one call cannot stop the network.
    assert run(("JUMP", 0), gas_limit=MAX_INT).gas_used == MAX_GAS


def test_the_stack_has_a_maximum_size() -> None:
    assert run(*push(*[1] * MAX_STACK)).success
    assert "stack overflow" in error(*push(*[1] * (MAX_STACK + 1)))


@pytest.mark.parametrize("bad", [True, 1.5, None, -1, MAX_INT + 1, "x" * 257, "\ud800", [1]])
def test_values_from_outside_are_checked_when_they_are_used(bad: Any) -> None:
    assert not is_value(bad)
    assert "ARG at instruction 0" in error(("ARG", 0), args=(bad,))
    result = run(("PUSH", "key"), ("SLOAD",), storage={"key": bad})
    assert not result.success


@pytest.mark.parametrize("good", [0, 1, MAX_INT, "", "x" * 256, "ñandú", "\U0001f600" * 256])
def test_values(good: Value) -> None:
    assert is_value(good)
    assert returned(("ARG", 0), args=(good,)) == good
    assert returned(("PUSH", good)) == good


# --- Watching the machine ----------------------------------------------------------------


def traced(*code: Any, **world: Any) -> tuple[ExecutionResult, list[TraceStep]]:
    """Run a program with and without a trace, and check that it makes no difference."""
    steps: list[TraceStep] = []
    result = run(*code, trace=steps.append, **world)
    assert result == run(*code, **world)
    return result, steps


def test_the_trace_shows_the_stack_before_each_instruction() -> None:
    result, steps = traced(*push(7, 2), ("SUB",), ("RETURN",), gas_limit=20)
    assert steps == [
        TraceStep(0, ("PUSH", 7), 19, ()),
        TraceStep(1, ("PUSH", 2), 18, (7,)),
        TraceStep(2, ("SUB",), 16, (7, 2)),
        TraceStep(3, ("RETURN",), 15, (5,)),
    ]
    assert result.return_value == 5
    assert steps[-1].gas_left == 20 - result.gas_used


def test_the_trace_follows_jumps() -> None:
    _, steps = traced(("PUSH", 1), ("JUMPI", 3), ("STOP",), ("JUMP", 2))
    assert [step.position for step in steps] == [0, 1, 3, 2]


def test_the_trace_ends_with_the_instruction_that_failed() -> None:
    result, steps = traced(*push(2, 3), ("SUB",), ("STOP",))
    assert result.error == "SUB at instruction 2: the result is below zero"
    assert steps[-1] == TraceStep(2, ("SUB",), MAX_GAS - 4, (2, 3))
    result, steps = traced(("PUSH", 1), ("REVERT", "no"), ("STOP",))
    assert steps[-1] == TraceStep(1, ("REVERT", "no"), MAX_GAS - 2, (1,))


def test_the_trace_does_not_show_what_was_not_paid_for() -> None:
    result, steps = traced(*push(1, "key"), ("SSTORE",), gas_limit=51)
    assert result.error == "out of gas"
    assert steps == [
        TraceStep(0, ("PUSH", 1), 50, ()),
        TraceStep(1, ("PUSH", "key"), 49, (1,)),
    ]
    assert traced(("STOP",), gas_limit=0)[1] == []
    assert traced(("FLY",))[1] == []  # nothing runs when the code is malformed


# --- Checking code -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (None, "must be a list"),
        ("STOP", "must be a list"),
        ({"0": ["STOP"]}, "must be a list"),
        ([], "empty"),
        ([["STOP"]] * (MAX_CODE_LENGTH + 1), "more than 1024 instructions"),
        ([["STOP"], "STOP"], r"instruction 1: expected \[mnemonic\]"),
        ([[]], "instruction 0: expected"),
        ([["PUSH", 1, 2]], "expected"),
        ([[1]], "expected"),
        ([[["PUSH"], 1]], "expected"),
        ([["JUMPER", 1]], "unknown instruction 'JUMPER'"),
        ([["push", 1]], "unknown instruction 'push'"),
        ([["X" * 10_000]], r"unknown instruction 'X{20}'$"),
        ([["ADD", 1]], "ADD takes no operand"),
        ([["PUSH"]], "PUSH needs an operand"),
        ([["PUSH", None]], "operand of PUSH must be"),
        ([["PUSH", True]], "operand of PUSH must be"),
        ([["PUSH", 1.0]], "operand of PUSH must be"),
        ([["PUSH", -1]], "operand of PUSH must be"),
        ([["PUSH", MAX_INT + 1]], "operand of PUSH must be"),
        ([["PUSH", 10**5000]], "operand of PUSH must be"),
        ([["PUSH", "x" * (MAX_STRING + 1)]], "operand of PUSH must be"),
        ([["PUSH", "\udc00"]], "operand of PUSH must be"),
        ([["PUSH", [1]]], "operand of PUSH must be"),
        ([["LOG", 1]], "operand of LOG must be a text"),
        ([["ASSERT", 1]], "operand of ASSERT must be a text"),
        ([["REVERT", 1]], "operand of REVERT must be a text"),
        ([["DUP", "0"]], "depth of DUP must be an integer from 0 to 255"),
        ([["DUP", MAX_STACK]], "depth of DUP must be"),
        ([["SWAP", 0]], "depth of SWAP must be an integer from 1 to 255"),
        ([["ARG", 16]], "index of ARG must be an integer from 0 to 15"),
        ([["JUMP", "end"]], "target of JUMP must be an integer"),
        ([["JUMP", 1]], "target of JUMP must be an integer from 0 to 0"),
        ([["JUMPI", 2], ["STOP"]], "target of JUMPI must be an integer from 0 to 1"),
    ],
)
def test_malformed_code(raw: object, reason: str) -> None:
    with pytest.raises(ContractError, match=reason):
        validate_code(raw)


def test_code_survives_json() -> None:
    code = validate_code(
        [["PUSH", "ñ\n\"'"], ["PUSH", MAX_INT], ["SWAP", 1], ["ARG", 15], ["JUMP", 5], ["STOP"]]
    )
    assert code[0] == ("PUSH", "ñ\n\"'")
    assert code[-1] == ("STOP",)
    assert validate_code(json.loads(json.dumps(code_to_json(code)))) == code
    assert validate_code(code) == code
    assert len(validate_code([["STOP"]] * MAX_CODE_LENGTH)) == MAX_CODE_LENGTH


def test_execute_does_not_trust_its_caller_to_have_checked_the_code() -> None:
    assert error(("FLY",)) == "instruction 0: unknown instruction 'FLY'"
    assert error() == "contract code is empty"
    assert "target of JUMP" in error(("JUMP", 1))


def test_every_instruction_has_a_description() -> None:
    for opcode in OPCODES.values():
        assert opcode.gas >= 1  # a free instruction could loop for ever
        assert "->" in opcode.effect
        assert opcode.summary.endswith(".")


# --- Hostile programs --------------------------------------------------------------------


def random_program(rng: random.Random) -> Code:
    """A program with valid operands that makes no sense whatsoever."""
    length = rng.randint(1, 60)
    values: list[Value] = [0, 1, 2, MAX_INT, "", "key", "x" * 200, ALICE, BOB, CONTRACT, "\u20ac"]
    code: list[Any] = [("PUSH", rng.choice(values)) for _ in range(rng.randint(0, 12))]
    for _ in range(length):
        name = rng.choice(list(OPCODES))
        kind = OPCODES[name].operand
        if kind is None:
            code.append((name,))
        elif kind is vm.Operand.VALUE:
            code.append((name, rng.choice(values)))
        elif kind is vm.Operand.TEXT:
            code.append((name, "message"))
        elif kind is vm.Operand.TARGET:
            code.append((name, rng.randrange(length)))
        else:
            code.append((name, rng.randint(1, 4)))
    return validate_code(code)


def test_random_programs_respect_every_limit() -> None:
    rng = random.Random(2009)
    outcomes = {True: 0, False: 0}
    for _ in range(1000):
        code = random_program(rng)
        world: dict[str, Any] = {
            "storage": {"key": 5, "text": "abc"},
            "balances": {CONTRACT: 50, ALICE: 7},
            "args": ("a", 1, 2, 3, 4),
            "value": 3,
            "gas_limit": 2000,
        }
        result = run(*code, **world)
        assert run(*code, **world) == result  # the same input always gives the same result
        outcomes[result.success] += 1
        assert 0 <= result.gas_used <= 2000
        assert (result.error is None) == result.success
        assert sum(amount for _, amount in result.transfers) <= 50
        assert all(amount > 0 for _, amount in result.transfers)
        assert all(is_value(value) and value != 0 for value in result.storage.values())
        if not result.success:
            assert result.storage == world["storage"]
            assert not result.transfers
            assert not result.events
    assert min(outcomes.values()) > 50  # both paths were really exercised


def test_random_garbage_is_refused_politely() -> None:
    rng = random.Random(1789)
    atoms: list[Any] = [None, True, 0, -1, 1.5, "PUSH", "ADD", "JUMP", "\ud800", 10**30, [], {}]

    def garbage(depth: int) -> Any:
        if depth == 0 or rng.random() < 0.3:
            return rng.choice(atoms)
        return [garbage(depth - 1) for _ in range(rng.randint(0, 3))]

    for _ in range(3000):
        raw = garbage(3)
        try:
            code = validate_code(raw)
        except ContractError:
            continue
        run(*code)
