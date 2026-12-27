"""An attack on the ledger of the basic demonstration, one repair after the other."""

from __future__ import annotations

from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.demos.console import (
    heading,
    paragraph,
    short_hash,
    table,
    title,
    try_next,
)
from blockchain_demo.demos.mining import mine
from blockchain_demo.demos.story import People, SimulatedClock
from blockchain_demo.tamper import TamperStep, walkthrough
from blockchain_demo.validation import BlockReport

OK, BROKEN, UNKNOWN = "ok", "BROKEN", "?"

CHECKS = {
    "transactions": {"bad_transaction", "bad_coinbase", "too_large", "malformed"},
    "Merkle root": {"bad_merkle_root"},
    "proof": {"bad_proof", "bad_seal", "bad_difficulty", "bad_proposer"},
    "link": {"broken_link", "bad_height", "bad_timestamp", "bad_genesis"},
    "state": {"bad_state", "bad_state_root"},
}
"""The columns of the table, with the codes of the issues that belong to each."""

MEANINGS = {
    "transactions": "every payment is signed by its sender",
    "Merkle root": "the header of the block has the right fingerprint of its transactions",
    "proof": "the hash of the block has enough leading zeros, so somebody did the work",
    "link": "the header has the hash of the block before it",
    "state": "the payments lead to the balances that the header promises",
    UNKNOWN: "cannot be checked, because something before it is broken",
}


def tamper_demo(leading_zeros: int = 4) -> None:
    """Turn a payment of 50 coins into one of 5, and try to get away with it."""
    title("TAMPERING WITH THE LEDGER")
    people = People("Alice", "Bob", "Charlie", "Miner")
    clock = SimulatedClock()
    chain = _ledger_of_the_basic_demo(people, clock, leading_zeros)
    paragraph("""
        Alice paid 50 coins to Bob in block 1, and block 2 came after it. Now an attacker wants
        the ledger to say 5. The blocks are files on the computer of the attacker, so nothing
        prevents the edit. The question is who will believe it.
    """)
    paragraph("""
        After each step below, an honest node checks the result. The columns of the tables are
        its checks:
    """)
    print()
    table([], MEANINGS.items())
    paragraph("Each step repairs what gave the attacker away in the step before.")
    steps = walkthrough(
        chain.validator, chain.chain, height=1, position=1, amount=5, signer=people["Alice"]
    )
    for number, step in enumerate(steps, start=1):
        heading(f"Step {number}: {step.title}")
        _show_checks(step)
        paragraph(step.explanation)
    suggestions = {}
    if steps[-1].report.is_valid:
        _offer_to_an_honest_node(steps[-1], chain, people, clock)
    else:
        suggestions["tamper --difficulty 4"] = "less work, so that the attack goes on"
    try_next(
        suggestions
        | {
            "network": "spend the same coins on two sides of a cut link",
            "stake": "a chain without miners",
            "web": "choose your own transaction to attack, in the tamper lab",
        }
    )


def _ledger_of_the_basic_demo(
    people: People, clock: SimulatedClock, leading_zeros: int
) -> Blockchain:
    alice, bob, charlie, miner = (people[name] for name in people.names)
    allocations = {wallet.address: 100 for wallet in (alice, bob, charlie)}
    config = ChainConfig(leading_zeros=leading_zeros, allocations=allocations)
    chain = Blockchain(config, clock=clock)
    clock.advance(10)
    chain.add_transaction(alice.transfer(chain, bob.address, 50, fee=1, timestamp=clock()))
    chain.add_transaction(bob.transfer(chain, charlie.address, 20, fee=1, timestamp=clock()))
    mine(chain, miner.address)
    clock.advance(10)
    chain.add_transaction(charlie.transfer(chain, alice.address, 10, fee=1, timestamp=clock()))
    mine(chain, miner.address)
    return chain


def _show_checks(step: TamperStep) -> None:
    table(
        # All the columns are wide enough for the worst case, so that the steps look alike.
        ["block", "hash", *(name.ljust(len(BROKEN)) for name in CHECKS)],
        [
            [str(report.height), short_hash(report.hash), *_results(report)]
            for report in step.report.blocks
        ],
        styles={OK: "green", BROKEN: "red"},
    )


def _results(report: BlockReport) -> list[str]:
    """Return the outcome of every check of one block."""
    codes = {issue.code for issue in report.issues}
    results = [BROKEN if codes & belonging else OK for belonging in CHECKS.values()]
    body_is_fine = results[0] == results[1] == OK
    if "unknown_state" in codes or not body_is_fine:
        # Balances only make sense after a series of valid transactions.
        results[-1] = UNKNOWN
    return results


def _offer_to_an_honest_node(
    attack: TamperStep, honest: Blockchain, people: People, clock: SimulatedClock
) -> None:
    heading("The forged chain meets an honest node")
    clock.advance(10)
    mine(honest, people["Miner"].address)
    results = {block.height: honest.add_block(block) for block in attack.blocks[1:]}
    paragraph(
        """
        Only Alice can sign for Alice, so she is the attacker. While she was mining, the others
        have found block 3. She offers her two blocks to one of them:
        """,
        gap=False,
    )
    print()
    forged_work = sum(block.difficulty for block in attack.blocks[1:])
    table(
        ["chain", "height", "total work", "Alice paid Bob"],
        [
            ["honest", honest.height, honest.total_work, 50],
            ["forged", attack.blocks[-1].height, forged_work, 5],
        ],
        right=[1, 2, 3],
    )
    print()
    for height, result in results.items():
        verdict = "valid, but on a side branch" if result is AddBlockResult.SIDE_BRANCH else result
        print(f"  forged block {height}: {verdict}")
    paragraph("""
        The node follows the chain with the most work, so Bob keeps his 50 coins. To win, Alice
        would have to mine faster than all the others together, and make up for every block that
        they have added since. That is why the ledger is tamper-evident, and expensive to rewrite.
    """)
