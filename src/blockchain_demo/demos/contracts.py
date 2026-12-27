"""A crowdfunding contract: rules that nobody can bend, not even its author."""

from __future__ import annotations

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.contracts.library import EXAMPLES
from blockchain_demo.contracts.vm import GAS_PER_FEE, MAX_GAS, OPCODES, TraceStep, Value
from blockchain_demo.demos.console import (
    heading,
    paragraph,
    plural,
    printable,
    short_address,
    table,
    title,
    try_next,
)
from blockchain_demo.demos.mining import mine
from blockchain_demo.demos.story import People, SimulatedClock
from blockchain_demo.state import Receipt
from blockchain_demo.transaction import Transaction

GOAL = 60
DEADLINE = 20
"""Height of the first block that is too late to contribute."""

EXCERPT_AFTER = 'ASSERT "send some coins"'
EXCERPT_LENGTH = 6
"""Instructions that are shown in the source, and followed later in the trace."""


def contract_demo(leading_zeros: int = 4) -> None:
    """Follow a small campaign from the deployment of the contract to the payout."""
    title("A SMART CONTRACT")
    paragraph(f"""
        A smart contract is a program that lives on the chain and can hold coins. Every node runs
        it and must get the same result. Charlie wants to raise {GOAL} coins with one. He can only
        have them if the goal is reached. If it is not, everybody can take their own coins back.
    """)
    people = People("Alice", "Bob", "Charlie", "Miner")
    alice, bob, charlie, miner = (people[name] for name in people.names)
    clock = SimulatedClock()
    config = ChainConfig(
        leading_zeros=leading_zeros,
        allocations={wallet.address: 100 for wallet in (alice, bob, charlie)},
    )
    chain = Blockchain(config, clock=clock)
    contract = EXAMPLES["crowdfund"]

    def confirm(transaction: Transaction) -> Receipt:
        """Mine a block with the transaction, and return its outcome."""
        chain.add_transaction(transaction)
        clock.advance(10)
        mine(chain, miner.address)
        confirmed = chain.find_transaction(transaction.hash)
        assert confirmed is not None
        return confirmed.receipt

    heading("The source")
    paragraph(
        """
        Contracts are written for a small machine that keeps its values on a stack, like a pile of
        plates. These lines add a contribution to the sum in the storage of the contract:
        """,
        gap=False,
    )
    print()
    table([], _excerpt(contract.source))

    heading("Block 1: Charlie deploys the contract")
    deployment = charlie.deploy(chain, contract.name, contract.code, timestamp=clock())
    address = str(confirm(deployment).contract)
    print(
        f"  Its address is {short_address(address)}. The fee was {deployment.fee}, because the"
        f" contract takes {plural(deployment.size, 'byte')}."
    )
    _show_balances(chain, people, address)

    heading("Block 2: Charlie starts the campaign")
    confirm(charlie.call(chain, address, "init", GOAL, DEADLINE, timestamp=clock()))
    # Reading needs no transaction. Any node answers from its own copy of the storage.
    goal = chain.dry_run(address, "goal").return_value
    deadline = chain.dry_run(address, "deadline").return_value
    owner = people.name(str(chain.dry_run(address, "owner").return_value))
    print(f"  Alice reads the terms: goal {goal}, deadline block {deadline}, owner {owner}.")
    print("  Reading is free, and nobody can change the terms any more, Charlie included.")
    _show_balances(chain, people, address)

    heading("Block 3: Alice contributes 40 coins")
    steps: list[TraceStep] = []
    chain.dry_run(address, "contribute", caller=alice.address, amount=40, trace=steps.append)
    contribution = alice.call(chain, address, "contribute", amount=40, timestamp=clock())
    print(
        f"  Every instruction costs gas. Her fee of {contribution.fee} buys"
        f" {contribution.gas_limit:,} gas. The call takes {len(steps)} instructions."
    )
    print("  This is the machine at the lines from above, with the stack before each of them:\n")
    _show_trace(steps, contribution.gas_limit, start=_position_of_the_excerpt(steps))
    receipt = confirm(contribution)
    print(f"\n  The call used {receipt.gas_used} gas.")
    _show_balances(chain, people, address)

    heading("Block 4: Charlie claims the coins too early")
    receipt = confirm(charlie.call(chain, address, "claim", timestamp=clock()))
    _show_failure(receipt)
    print("  The contract is as before. The fee of 10 is gone, because the nodes did the work.")
    _show_balances(chain, people, address)

    heading("Block 5: Bob contributes 30 coins, but saves on the fee")
    receipt = confirm(bob.call(chain, address, "contribute", amount=30, fee=1, timestamp=clock()))
    _show_failure(receipt)
    print(f"  A fee of 1 buys {GAS_PER_FEE} gas. His 30 coins come back, the fee does not.")
    _show_balances(chain, people, address)

    heading("Block 6: Bob tries again with a fee of 10")
    confirm(bob.call(chain, address, "contribute", amount=30, timestamp=clock()))
    print(f"  40 + 30 = 70 coins. The goal of {GOAL} is reached.")
    _show_balances(chain, people, address)

    heading("Block 7: Charlie claims the coins")
    receipt = confirm(charlie.call(chain, address, "claim", timestamp=clock()))
    name, value = receipt.events[0]
    print(f'  The contract pays him, and leaves a public note, an event: "{name}" {value}.')
    _show_balances(chain, people, address)

    paragraph("""
        Nobody had to trust Charlie, and nobody had to trust a website. But everybody had to read
        the program: a contract does what it says, not what its author meant.
    """)
    try_next(
        {
            "web": "deploy the example contracts and call them from a form",
            "tamper": "why the past of a contract cannot be edited unnoticed",
            "stake": "a chain without miners",
        }
    )


def _excerpt(source: str) -> list[tuple[str, str]]:
    """Return some lines of the source, each with what its instruction does."""
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    start = lines.index(EXCERPT_AFTER) + 1
    return [
        (f"  {line}", OPCODES[line.split()[0]].summary)
        for line in lines[start : start + EXCERPT_LENGTH]
    ]


def _position_of_the_excerpt(steps: list[TraceStep]) -> int:
    written = [_instruction(step) for step in steps]
    return written.index(EXCERPT_AFTER) + 1


def _instruction(step: TraceStep) -> str:
    return " ".join([str(step.instruction[0]), *map(_literal, step.instruction[1:])])


def _show_trace(steps: list[TraceStep], gas_limit: int, start: int) -> None:
    # A dry run gets the largest amount of gas. Count from what the fee really buys.
    unused = MAX_GAS - gas_limit
    table(
        ["position", "instruction", "gas left", "stack"],
        [
            [
                step.position,
                _instruction(step),
                step.gas_left - unused,
                "  ".join(map(_literal, step.stack)) or "(empty)",
            ]
            for step in steps[start : start + EXCERPT_LENGTH]
        ],
        right=[0, 2],
    )


def _literal(value: Value) -> str:
    return str(value) if isinstance(value, int) else f'"{printable(value)}"'


def _show_failure(receipt: Receipt) -> None:
    print(f'  The call fails: "{receipt.error}". Everything it did is undone.')


def _show_balances(chain: Blockchain, people: People, contract: str) -> None:
    storage = chain.contract(contract).storage
    coins = [f"{name} {chain.balance_of(people[name].address)}" for name in people.names[:3]]
    coins.append(f"contract {chain.balance_of(contract)}")
    print("\n  Coins:    " + "   ".join(coins))
    facts = [f"{key} {storage[key]}" for key in ("status", "raised") if key in storage]
    print("  Storage:  " + ("   ".join(facts) or "empty"))
