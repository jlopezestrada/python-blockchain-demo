"""The basic demonstration: three payments, two blocks and an audit."""

from __future__ import annotations

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.demos.console import (
    RULE_WIDTH,
    heading,
    paragraph,
    plural,
    short_hash,
    style,
    table,
    title,
    try_next,
)
from blockchain_demo.demos.mining import explain_difficulty, mine
from blockchain_demo.demos.story import People, SimulatedClock

BLOCK_TIME = 10


def ledger_demo(leading_zeros: int = 4) -> bool:
    """Tell the story of Alice, Bob and Charlie, and return whether the audit passed.

    Nothing in it is random: the keys come from the names, the clock is simulated and
    the search for a nonce starts at 0. So every run gives the same hashes.
    """
    title("PYTHON BLOCKCHAIN DEMO")
    paragraph("""
        A blockchain is a ledger that many computers keep together. Nobody is in charge of it.
        Payments are collected in blocks, and every block contains the hash of the block before
        it. A hash is a fingerprint of some data: change one character and you get another one.
    """)
    people = People("Alice", "Bob", "Charlie", "Miner")
    alice, bob, charlie, miner = (people[name] for name in people.names)
    clock = SimulatedClock()
    config = ChainConfig(
        leading_zeros=leading_zeros,
        allocations={wallet.address: 100 for wallet in (alice, bob, charlie)},
    )
    chain = Blockchain(config, clock=clock)

    heading("The people")
    people.show_coins({"coins": _balances(chain, people)})
    paragraph("""
        The first 300 coins are part of block 0, the genesis block, from which everybody starts.
        An address can be shown to anybody. The private key behind it signs the payments. The
        keys of these four are public knowledge, so use them for demonstrations only.
    """)

    heading("Block 1")
    clock.advance(BLOCK_TIME)
    chain.add_transaction(alice.transfer(chain, bob.address, 50, fee=1, timestamp=clock()))
    print("  Alice signs: 50 coins to Bob, and a fee of 1 for the miner.")
    chain.add_transaction(bob.transfer(chain, charlie.address, 20, fee=1, timestamp=clock()))
    print("  Bob signs: 20 coins to Charlie, and a fee of 1.")
    print("  Both payments wait in the mempool until a miner puts them in a block.")
    paragraph(f"""
        To seal the block, the miner tries one number after the other, the nonce, until the hash
        of the block starts with enough zeros: {explain_difficulty(leading_zeros)}.
    """)
    print()
    _announce(mine(chain, miner.address))

    heading("Block 2")
    clock.advance(BLOCK_TIME)
    chain.add_transaction(charlie.transfer(chain, alice.address, 10, fee=1, timestamp=clock()))
    print("  Charlie signs: 10 coins to Alice, and a fee of 1.")
    _announce(mine(chain, miner.address))

    print()
    title("BLOCKCHAIN LEDGER EXPORT")
    for block in chain.chain:
        _export(block, people, new_coins=config.reward_at(block.height))
    paragraph("""
        Compare the previous hash of each block with the hash of the block above it. They are the
        same. That is the chain.
    """)

    heading("Balances")
    balances = _balances(chain, people)
    table(["name", "coins"], [*balances.items(), ("total", sum(balances.values()))], right=[1])
    paragraph("""
        The miner earned 50 new coins with each block, plus the fees. That is how new coins come
        into being, and why miners spend electricity on this.
    """)

    heading("Audit")
    report = chain.validate()
    if report.is_valid:
        verdict = f"{style('VALID', 'green')}  Every hash, link, signature and balance is right."
    else:
        verdict = f"{style('INVALID', 'red')}  {plural(report.issue_count, 'broken rule')} found."
    print(f"  {verdict}")
    paragraph("""
        This does not mean that nobody can edit the data. It means that an edit gets noticed, and
        that covering it up takes more work with every new block. The ledger is tamper-evident,
        and expensive to rewrite.
    """)

    other = 5 if leading_zeros == 3 else 3
    factor = 16 ** abs(leading_zeros - other)
    comparison = "more" if other > leading_zeros else "less"
    paragraph(f"""
        Run me again: every hash will be the same. Now try --difficulty {other}: the rules are part
        of block 0, so every hash will change.
    """)
    try_next(
        {
            f"--difficulty {other}": f"the same story with {factor:,} times {comparison} work",
            "--verbose": "watch the miner guess",
            "tamper": "edit a payment of the past and see what gives you away",
            "web": "do all of this in your browser",
        }
    )
    return report.is_valid


def _balances(chain: Blockchain, people: People) -> dict[str, int]:
    return {name: chain.balance_of(people[name].address) for name in people.names}


def _announce(block: Block) -> None:
    print(
        f"  Block {block.height} was found after {plural(block.nonce + 1, 'attempt')}."
        f" Its hash is {short_hash(block.hash)}"
    )


def _export(block: Block, people: People, new_coins: int) -> None:
    print(f"BLOCK {block.height}")
    print(f"Hash:          {block.hash}")
    print(f"Previous Hash: {block.previous_hash}")
    print(f"Nonce:         {block.nonce}")
    if block.transactions:
        print(f"Transactions:  {len(block.transactions)}")
    else:
        print(f"Data:          {block.header.message}")
    for transaction in block.transactions:
        recipient, amount = people.name(transaction.recipient), transaction.amount
        if transaction.is_coinbase:
            details = f"{new_coins} new, {amount - new_coins} in fees"
            print(f"  -> {recipient} earned {amount} units ({details})")
        else:
            print(f"  -> {people.name(transaction.sender)} paid {recipient} {amount} units")
    print("-" * RULE_WIDTH)
