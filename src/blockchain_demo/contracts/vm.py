"""The virtual machine that runs smart contracts.

Every node executes every contract call, and the nodes only stay in agreement if
they all compute exactly the same result. That single requirement explains the
whole design:

* **Deterministic.** There are no floats, no random numbers, no files and no
  network. The only clock is the height and the timestamp of the block.
* **Bounded.** Nobody can tell in advance whether a program ever stops (this is
  the halting problem), so each instruction costs *gas* and a call ends when its
  gas runs out. Stack, text, storage, events and code have fixed maximum sizes.
* **All or nothing.** When anything goes wrong the call *reverts*: storage changes,
  payouts and events disappear as if the call had never happened.
* **Checked arithmetic.** A result that does not fit reverts instead of wrapping
  around. Silent overflow has emptied real contracts.

The machine is a *stack machine*, like the one of Ethereum: instructions take
their inputs from the top of a stack and leave their result there. Computing
``7 - 2`` reads ``PUSH 7``, ``PUSH 2``, ``SUB``: the left operand is pushed first.

A program is a tuple of instructions such as ``("PUSH", 5)`` or ``("ADD",)``. In
JSON, instructions are lists; :func:`validate_code` turns one form into the other.

The machine never touches the ledger. It receives a storage and an
:class:`ExecutionContext`, and returns an :class:`ExecutionResult` that says what
*should* change. The caller of :func:`execute`, called the *host* below, applies it.
"""

import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeGuard

from blockchain_demo.crypto import is_contract_address, is_valid_address
from blockchain_demo.errors import ContractError
from blockchain_demo.utils import MAX_INT

Value = int | str
"""What the machine computes with: an integer in ``0 .. MAX_INT`` or a short text."""

Instruction = tuple[str] | tuple[str, Value]
Code = tuple[Instruction, ...]

GAS_PER_FEE = 100
"""One unit of transaction fee buys this much gas."""

MAX_GAS = 100_000
"""Most gas a single call may use, however high its fee is."""

MAX_CODE_LENGTH = 1024
MAX_STACK = 256
MAX_STRING = 256
MAX_STORAGE_KEYS = 1024
MAX_EVENTS = 64
MAX_ARGS = 16


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Everything a contract can know about the world during one call.

    Attributes:
        contract: Address of the contract that is running.
        creator: Address that deployed the contract.
        caller: Address that signed the transaction.
        value: Coins sent along with the call.
        args: Arguments of the call. By convention the first one is the method name.
        height: Height of the block that includes the call.
        timestamp: Timestamp of that block, in milliseconds.
        gas_limit: Gas bought by the fee. Anything above ``MAX_GAS`` is ignored.
        balance_of: Returns the balance of any valid address, 0 for unknown ones.
            The host moves ``value`` to the contract *before* it executes the call,
            so ``balance_of(contract)`` already includes it. Payouts of this call
            are not included: the machine keeps track of them itself.
    """

    contract: str
    creator: str
    caller: str
    value: int
    args: tuple[Value, ...]
    height: int
    timestamp: int
    gas_limit: int
    balance_of: Callable[[str], int]


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """The outcome of one call, for the host to apply.

    Attributes:
        success: ``False`` when the call reverted.
        gas_used: Gas consumed; all of it when the call ran out of gas.
        return_value: What ``RETURN`` gave back, if anything.
        storage: The complete storage after the call, unchanged when it reverted.
        transfers: Payouts from the contract as ``(address, amount)``, in order.
            Amounts are positive and their sum never exceeds the contract balance.
        events: Messages logged by the contract as ``(name, value)``, in order.
        error: Why the call reverted, or ``None``.
    """

    success: bool
    gas_used: int
    return_value: Value | None
    storage: dict[str, Value]
    transfers: tuple[tuple[str, int], ...]
    events: tuple[tuple[str, Value], ...]
    error: str | None


@dataclass(frozen=True, slots=True)
class TraceStep:
    """What the machine looks like just before an instruction is carried out.

    The effect of an instruction shows in the next step. The last step is the
    instruction that ended the call, with the values that it found on the stack. Only
    when the gas runs out there is no such step, because an instruction that cannot
    be paid for never starts: the last step is then the one before it.

    Attributes:
        position: Position of the instruction in the program.
        instruction: The instruction.
        gas_left: Gas that remains after paying for it.
        stack: The stack before it, with the top at the end.
    """

    position: int
    instruction: Instruction
    gas_left: int
    stack: tuple[Value, ...]


Trace = Callable[[TraceStep], None]


# --- The instruction set -------------------------------------------------------------


class Operand(StrEnum):
    """The kinds of operand an instruction can carry in the code itself."""

    VALUE = "value"  # any integer or text
    DEPTH = "depth"  # a position in the stack, counted from the top
    INDEX = "index"  # the number of a call argument
    TARGET = "target"  # the position of an instruction to jump to
    TEXT = "text"  # an event name or an error message


@dataclass(frozen=True, slots=True)
class Opcode:
    """Static description of one kind of instruction.

    Attributes:
        gas: Price of running it once. Reading the ledger costs more than adding
            two numbers, and writing costs the most, because every node has to
            keep what a contract stores.
        pops: How many values it takes from the stack.
        effect: The stack ``before -> after``, with the top on the right.
        summary: One line for humans.
        operand: The kind of operand it carries, if any.
    """

    gas: int
    pops: int
    effect: str
    summary: str
    operand: Operand | None = None


OPCODES: dict[str, Opcode] = {
    # Stack
    "PUSH": Opcode(1, 0, "-> v", "Put the operand on the stack.", Operand.VALUE),
    "POP": Opcode(1, 1, "a ->", "Discard the top."),
    "DUP": Opcode(1, 0, "-> v", "Copy the value n below the top (0: the top).", Operand.DEPTH),
    "SWAP": Opcode(1, 0, "a .. b -> b .. a", "Swap the top with the n-th below.", Operand.DEPTH),
    # Arithmetic. Results outside 0 .. MAX_INT revert.
    "ADD": Opcode(2, 2, "a b -> a+b", "Add."),
    "SUB": Opcode(2, 2, "a b -> a-b", "Subtract; reverts below zero."),
    "MUL": Opcode(2, 2, "a b -> a*b", "Multiply."),
    "DIV": Opcode(2, 2, "a b -> a/b", "Divide, rounding down; reverts when b is 0."),
    "MOD": Opcode(2, 2, "a b -> a%b", "Remainder of a division; reverts when b is 0."),
    # Comparison and logic. The result is 1 (true) or 0 (false).
    "EQ": Opcode(2, 2, "a b -> a==b", "Equal. An integer never equals a text."),
    "NE": Opcode(2, 2, "a b -> a!=b", "Different."),
    "LT": Opcode(2, 2, "a b -> a<b", "Less than; integers only."),
    "GT": Opcode(2, 2, "a b -> a>b", "Greater than; integers only."),
    "LE": Opcode(2, 2, "a b -> a<=b", "Less than or equal; integers only."),
    "GE": Opcode(2, 2, "a b -> a>=b", "Greater than or equal; integers only."),
    "NOT": Opcode(2, 1, "a -> a==0", "1 when a is 0, else 0."),
    "AND": Opcode(2, 2, "a b -> r", "1 when neither is 0."),
    "OR": Opcode(2, 2, "a b -> r", "1 when at least one is not 0."),
    # Text
    "CONCAT": Opcode(3, 2, "a b -> ab", "Join two values as text; integers become decimal."),
    # Control flow
    "JUMP": Opcode(2, 0, "->", "Continue at another instruction.", Operand.TARGET),
    "JUMPI": Opcode(3, 1, "c ->", "Jump when c is not 0.", Operand.TARGET),
    # The call and the block it runs in
    "CALLER": Opcode(1, 0, "-> address", "Who signed the transaction."),
    "CREATOR": Opcode(1, 0, "-> address", "Who deployed this contract."),
    "VALUE": Opcode(1, 0, "-> coins", "Coins sent with the call."),
    "SELF": Opcode(1, 0, "-> address", "Address of this contract."),
    "HEIGHT": Opcode(1, 0, "-> n", "Height of the current block."),
    "TIMESTAMP": Opcode(1, 0, "-> ms", "Timestamp of the current block."),
    "ARGC": Opcode(1, 0, "-> n", "Number of arguments."),
    "ARG": Opcode(1, 0, "-> v", "Argument n; reverts when it is missing.", Operand.INDEX),
    "BALANCE": Opcode(5, 1, "address -> coins", "Current balance of an address."),
    # Storage, payouts and events
    "SLOAD": Opcode(10, 1, "key -> v", "Read from storage; 0 when the key is missing."),
    "SSTORE": Opcode(50, 2, "v key ->", "Write to storage; writing 0 deletes the key."),
    "TRANSFER": Opcode(50, 2, "address coins ->", "Pay from the contract to an account."),
    "LOG": Opcode(10, 1, "v ->", "Record an event with this name.", Operand.TEXT),
    # Ending the call
    "ASSERT": Opcode(2, 1, "c ->", "Revert with the message when c is 0.", Operand.TEXT),
    "REVERT": Opcode(1, 0, "->", "Undo everything and report the message.", Operand.TEXT),
    "RETURN": Opcode(1, 1, "v ->", "Finish with a result."),
    "STOP": Opcode(1, 0, "->", "Finish without a result."),
}

_ARITHMETIC: dict[str, Callable[[int, int], int]] = {
    "ADD": operator.add,
    "SUB": operator.sub,
    "MUL": operator.mul,
    "DIV": operator.floordiv,
    "MOD": operator.mod,
}
_COMPARISONS: dict[str, Callable[[int, int], bool]] = {
    "LT": operator.lt,
    "GT": operator.gt,
    "LE": operator.le,
    "GE": operator.ge,
    "AND": lambda left, right: left != 0 and right != 0,
    "OR": lambda left, right: left != 0 or right != 0,
}


# --- Checking values and code --------------------------------------------------------


def is_value(value: object) -> TypeGuard[Value]:
    """Tell whether the machine can hold ``value``.

    ``bool`` is not an integer here, as everywhere in the protocol. Text must not
    contain *surrogates* (halves of a character): two different Python strings
    would share one JSON form, and a contract that told them apart would behave
    differently on a node that had just read its state back from disk.
    """
    if type(value) is int:
        return 0 <= value <= MAX_INT
    if type(value) is not str or len(value) > MAX_STRING:
        return False
    try:
        value.encode("utf-8")  # the quickest test: UTF-8 has no form for a surrogate
    except UnicodeEncodeError:
        return False
    return True


def validate_code(raw: object) -> Code:
    """Check a program received from outside and return it in its internal form.

    Checking once at deployment means that a contract stored on the chain is known
    to be well formed: unknown instructions or jumps into the void cannot happen.

    Args:
        raw: A list of ``[mnemonic]`` or ``[mnemonic, operand]`` lists, as read
            from JSON. Tuples are accepted too. Mnemonics must be in upper case,
            so that a program has only one representation, hence one hash.

    Raises:
        ContractError: If the program is malformed. The message names the
            position of the faulty instruction, counted from 0.
    """
    if not isinstance(raw, list | tuple):
        raise ContractError("contract code must be a list of instructions")
    if not raw:
        raise ContractError("contract code is empty")
    if len(raw) > MAX_CODE_LENGTH:
        raise ContractError(f"contract code has more than {MAX_CODE_LENGTH} instructions")
    code: list[Instruction] = []
    for position, item in enumerate(raw):
        try:
            code.append(validate_instruction(item, len(raw)))
        except ContractError as error:
            raise ContractError(f"instruction {position}: {error}") from None
    return tuple(code)


def validate_instruction(raw: object, code_length: int) -> Instruction:
    """Check one instruction of a program that has ``code_length`` of them.

    Raises:
        ContractError: If the mnemonic is unknown or the operand does not suit it.
    """
    if not isinstance(raw, list | tuple) or len(raw) not in (1, 2) or type(raw[0]) is not str:
        raise ContractError("expected [mnemonic] or [mnemonic, operand]")
    name = raw[0]
    if name not in OPCODES:
        raise ContractError(f"unknown instruction {name[:20]!r}")
    kind = OPCODES[name].operand
    if kind is None:
        if len(raw) == 2:
            raise ContractError(f"{name} takes no operand")
        return (name,)
    if len(raw) == 1:
        raise ContractError(f"{name} needs an operand")

    operand = raw[1]
    if not is_value(operand):
        raise ContractError(
            f"the operand of {name} must be an integer from 0 to {MAX_INT} "
            f"or a text of at most {MAX_STRING} characters"
        )
    if kind is Operand.VALUE:
        return (name, operand)
    if kind is Operand.TEXT:
        if type(operand) is not str:
            raise ContractError(f"the operand of {name} must be a text")
        return (name, operand)

    lowest = 1 if name == "SWAP" else 0  # swapping the top with itself is meaningless
    highest = {
        Operand.DEPTH: MAX_STACK - 1,
        Operand.INDEX: MAX_ARGS - 1,
        Operand.TARGET: code_length - 1,
    }[kind]
    if type(operand) is not int or not lowest <= operand <= highest:
        raise ContractError(f"the {kind} of {name} must be an integer from {lowest} to {highest}")
    return (name, operand)


def code_to_json(code: Code) -> list[list[Value]]:
    """Return a program as nested lists, the form it has inside a transaction."""
    return [list(instruction) for instruction in code]


# --- Running code --------------------------------------------------------------------


class _RevertError(Exception):
    """The contract gave up on purpose, or ran out of gas."""


class _FaultError(Exception):
    """An instruction could not be carried out."""


class _Machine:
    """The state of the machine during one call.

    Everything that a call changes lives here and nowhere else. A call is undone
    by simply forgetting its machine.
    """

    def __init__(
        self,
        code: Code,
        storage: Mapping[str, Value],
        context: ExecutionContext,
        trace: Trace | None,
    ) -> None:
        self.code = code
        self.context = context
        self.trace = trace
        self.position = 0  # of the instruction being executed
        self.gas_limit = max(0, min(context.gas_limit, MAX_GAS))
        self.gas_used = 0
        self.stack: list[Value] = []
        self.storage = dict(storage)  # a copy: the original must survive a revert
        self.transfers: list[tuple[str, int]] = []
        self.received: dict[str, int] = {}  # the same payouts, added up per address
        self.paid = 0  # and in total
        self.events: list[tuple[str, Value]] = []

    def run(self) -> Value | None:
        """Execute instructions until the program ends, and return its result."""
        next_position = 0
        while next_position < len(self.code):
            self.position = next_position
            next_position += 1

            # 1. Fetch the instruction, for example ("PUSH", 5) or ("ADD",). The code
            #    has been validated, so the operand is there and of the right kind.
            instruction = self.code[self.position]
            name = instruction[0]
            operand = instruction[1] if len(instruction) == 2 else 0
            opcode = OPCODES[name]

            # 2. Pay for it. This is what guarantees that the loop ends: every
            #    instruction costs at least 1, and there is a finite amount of gas.
            self.charge(opcode.gas)
            if self.trace is not None:
                gas_left = self.gas_limit - self.gas_used
                self.trace(TraceStep(self.position, instruction, gas_left, tuple(self.stack)))

            # 3. Make sure that its inputs are there.
            self.need(opcode.pops)

            # 4. Carry it out. The top of the stack is the *right* operand.
            match name:
                case "PUSH":
                    self.push(operand)
                case "POP":
                    self.stack.pop()
                case "DUP":
                    depth = _integer(operand)
                    self.need(depth + 1)
                    self.push(self.stack[-1 - depth])
                case "SWAP":
                    depth = _integer(operand)
                    self.need(depth + 1)
                    stack = self.stack
                    stack[-1], stack[-1 - depth] = stack[-1 - depth], stack[-1]

                case "ADD" | "SUB" | "MUL" | "DIV" | "MOD":
                    right, left = self.pop_integer(), self.pop_integer()
                    if right == 0 and name in ("DIV", "MOD"):
                        raise _FaultError("division by zero")
                    self.push(_ARITHMETIC[name](left, right))
                case "LT" | "GT" | "LE" | "GE" | "AND" | "OR":
                    right, left = self.pop_integer(), self.pop_integer()
                    self.push(int(_COMPARISONS[name](left, right)))
                case "NOT":
                    self.push(int(self.pop_integer() == 0))
                case "EQ":
                    self.push(int(self.stack.pop() == self.stack.pop()))
                case "NE":
                    self.push(int(self.stack.pop() != self.stack.pop()))
                case "CONCAT":
                    right_value, left_value = self.stack.pop(), self.stack.pop()
                    self.push(f"{left_value}{right_value}")

                case "JUMP":
                    next_position = _integer(operand)
                case "JUMPI":
                    if self.pop_integer() != 0:
                        next_position = _integer(operand)

                case "CALLER":
                    self.push(self.context.caller)
                case "CREATOR":
                    self.push(self.context.creator)
                case "VALUE":
                    self.push(self.context.value)
                case "SELF":
                    self.push(self.context.contract)
                case "HEIGHT":
                    self.push(self.context.height)
                case "TIMESTAMP":
                    self.push(self.context.timestamp)
                case "ARGC":
                    self.push(len(self.context.args))
                case "ARG":
                    index = _integer(operand)
                    if index >= len(self.context.args):
                        raise _FaultError(f"argument {index} is missing")
                    self.push(self.context.args[index])
                case "BALANCE":
                    self.push(self.balance(self.pop_address()))

                case "SLOAD":
                    self.push(self.storage.get(self.pop_text(), 0))
                case "SSTORE":
                    key = self.pop_text()
                    self.store(key, self.stack.pop())
                case "TRANSFER":
                    amount = self.pop_integer()
                    self.pay(self.pop_address(), amount)
                case "LOG":
                    if len(self.events) == MAX_EVENTS:
                        raise _FaultError(f"more than {MAX_EVENTS} events")
                    self.events.append((_text(operand), self.stack.pop()))

                case "ASSERT":
                    if self.pop_integer() == 0:
                        raise _RevertError(operand)
                case "REVERT":
                    raise _RevertError(operand)
                case "RETURN":
                    return self.stack.pop()
                case _:  # STOP
                    return None
        return None  # running off the end is a STOP

    def charge(self, gas: int) -> None:
        """Pay for an instruction before it runs."""
        self.gas_used += gas
        if self.gas_used > self.gas_limit:
            self.gas_used = self.gas_limit
            raise _RevertError("out of gas")

    def need(self, count: int) -> None:
        """Check that the stack holds at least ``count`` values."""
        if len(self.stack) < count:
            raise _FaultError("the stack does not hold enough values")

    def push(self, value: Value) -> None:
        """Put a value on the stack.

        This is the only way in, so checking the value here is enough to be sure
        that every value in the machine respects the limits, wherever it came from.
        """
        if not is_value(value):
            if type(value) is int:
                raise _FaultError("the result is below zero" if value < 0 else "integer overflow")
            raise _FaultError(f"not an integer or a text of at most {MAX_STRING} characters")
        if len(self.stack) == MAX_STACK:
            raise _FaultError("stack overflow")
        self.stack.append(value)

    def pop_integer(self) -> int:
        return _integer(self.stack.pop())

    def pop_text(self) -> str:
        return _text(self.stack.pop())

    def pop_address(self) -> str:
        address = self.pop_text()
        if not is_valid_address(address):
            raise _FaultError("not a valid address")
        return address

    def store(self, key: str, value: Value) -> None:
        """Write to storage. A missing key reads as 0, so 0 need not be kept."""
        if value == 0:
            self.storage.pop(key, None)
            return
        if key not in self.storage and len(self.storage) >= MAX_STORAGE_KEYS:
            raise _FaultError(f"more than {MAX_STORAGE_KEYS} keys in storage")
        self.storage[key] = value

    def balance(self, address: str) -> int:
        """Return a balance as if the payouts made so far had already happened."""
        balance = self.context.balance_of(address) + self.received.get(address, 0)
        return balance - self.paid if address == self.context.contract else balance

    def pay(self, recipient: str, amount: int) -> None:
        """Schedule a payout from the contract to an account.

        A contract cannot pay another contract: no code would run there, so the
        coins could be trapped. Paying 0 makes the same checks and moves nothing,
        which gives contracts a way to ask "could this address be paid?".
        """
        if is_contract_address(recipient):
            raise _FaultError("a contract cannot be paid")
        if amount > self.balance(self.context.contract):
            raise _FaultError("the contract cannot afford the payment")
        if amount > 0:
            self.transfers.append((recipient, amount))
            self.received[recipient] = self.received.get(recipient, 0) + amount
            self.paid += amount


def _integer(value: Value) -> int:
    if not isinstance(value, int):
        raise _FaultError("expected an integer, found a text")
    return value


def _text(value: Value) -> str:
    if not isinstance(value, str):
        raise _FaultError("expected a text, found an integer")
    return value


def execute(
    code: Code,
    storage: Mapping[str, Value],
    context: ExecutionContext,
    trace: Trace | None = None,
) -> ExecutionResult:
    """Run a contract call and report what it wants to change.

    Nothing is modified: the host decides what to do with the result. A faulty
    contract, or a hostile one, produces a failed result and never an exception.

    Args:
        code: The program. It is checked again here, cheaply, so that not even
            code that skipped :func:`validate_code` can upset the machine.
        storage: What the contract stored in earlier calls.
        context: The call and the block it belongs to.
        trace: Called before every instruction that has been paid for, for programs
            that show how a contract works. It cannot influence the result.
    """
    machine = _Machine(code, storage, context, trace)
    error: str
    try:
        machine.code = validate_code(code)
        return_value = machine.run()
        return ExecutionResult(
            success=True,
            gas_used=machine.gas_used,
            return_value=return_value,
            storage=machine.storage,
            transfers=tuple(machine.transfers),
            events=tuple(machine.events),
            error=None,
        )
    except (_RevertError, ContractError) as reason:
        error = str(reason) or "the contract gave no reason"
    except _FaultError as fault:
        name = machine.code[machine.position][0]
        error = f"{name} at instruction {machine.position}: {fault}"
    return ExecutionResult(
        success=False,
        gas_used=machine.gas_used,
        return_value=None,
        storage=dict(storage),
        transfers=(),
        events=(),
        error=error,
    )
