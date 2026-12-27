"""Proof of Stake: the next block belongs to whoever wins a draw, not a race."""

from __future__ import annotations

from collections import Counter

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig, ConsensusType
from blockchain_demo.consensus import ProofOfStake
from blockchain_demo.demos.console import (
    heading,
    paragraph,
    short_hash,
    table,
    title,
    try_next,
)
from blockchain_demo.demos.mining import explain_difficulty
from blockchain_demo.demos.story import People, SimulatedClock
from blockchain_demo.errors import InvalidBlockError

SLOT = 10
"""Seconds between two draws."""
STAKES = {"Alice": 60, "Bob": 30, "Charlie": 10}
DRAWS = 1_000
BLOCKS = 5


def stake_demo(leading_zeros: int = 4) -> None:
    """Draw some validators, let them forge, and try to forge out of turn.

    The chain itself needs no difficulty. ``leading_zeros`` is only used to compare the
    work with a chain that uses Proof of Work.
    """
    title("PROOF OF STAKE")
    paragraph("""
        Miners prove that they have worked. Validators lock coins instead, their stake. Time is
        divided into slots, and for each slot a draw decides who may add a block. More stake means
        more wins, and nobody has to burn electricity.
    """)
    people = People(*STAKES)
    clock = SimulatedClock()
    config = ChainConfig(
        consensus=ConsensusType.PROOF_OF_STAKE,
        target_block_time=SLOT * 1000,
        allocations={people[name].address: 100 for name in STAKES},
        stakes={people[name].address: stake for name, stake in STAKES.items()},
    )
    chain = Blockchain(config, clock=clock)
    consensus = ProofOfStake(config)

    heading(f"The winners of {DRAWS:,} draws")
    genesis = chain.validator.genesis
    winners = Counter(
        people.name(consensus.proposer(genesis, slot)) for slot in range(1, DRAWS + 1)
    )
    total = sum(STAKES.values())
    table(
        ["validator", "stake", "expected", "won"],
        [
            [people.label(name), stake, stake * DRAWS // total, winners[name]]
            for name, stake in STAKES.items()
        ],
        right=[1, 2, 3],
    )
    paragraph("""
        The draw is a hash of an earlier block and the number of the slot. Everybody can compute
        it, so everybody agrees on the winner without asking anyone.
    """)

    heading("The first blocks")
    rows = []
    for _ in range(BLOCKS):
        clock.advance(SLOT)  # a slot begins, and only its winner can add a block
        block = chain.forge_block(people[name] for name in people.names)
        assert block is not None  # every slot has a winner, and all of them are here
        rows.append((block.height, people.name(block.proposer), short_hash(block.hash)))
    table(["block", "forged by", "hash"], rows)
    paragraph(f"""
        A slot lasts {SLOT} seconds. If its winner is offline, the next slot has another draw.
        To forge a block is to sign it with the private key of the validator, and nothing else.
    """)

    heading("Out of turn")
    clock.advance(SLOT)
    charlie = people["Charlie"]
    print("  Charlie has not won the next slot. He signs a block all the same.")
    template = chain.create_block_template(charlie.address, public_key=charlie.public_key)
    try:
        chain.add_block(consensus.sign_block(template, charlie.private_key))
    except InvalidBlockError as error:
        print(f"  Rejected: {people.with_names(str(error))}.")
    block = chain.forge_block(people[name] for name in people.names)
    assert block is not None
    print(f"  Block {block.height} comes from {people.name(block.proposer)}, who had won the slot.")

    heading("What it costs")
    table(
        ["", "hashes to find the producer", "signatures"],
        [
            [f"{BLOCKS} blocks with Proof of Work", BLOCKS * 16**leading_zeros, 0],
            [f"{BLOCKS} blocks with Proof of Stake", BLOCKS, BLOCKS],
        ],
        right=[1, 2],
    )
    paragraph(f"""
        The first row is the average for {explain_difficulty(leading_zeros)} per block.
    """)

    heading("What is missing here")
    print("""\
  Slashing      Signing two blocks for the same slot costs nothing here. Real networks take
                a part of the stake away from validators who do it.
  Randomness    The draw depends on the hash of an earlier block. Its validator could try
                several versions of that block and publish the one with the best draw.
  Finality      Real validators also vote, and after the vote a block cannot be replaced.
                Here, a longer branch can still replace the last blocks.""")
    try_next(
        {
            "contract": "a program that lives on the chain and holds coins",
            "network": "three nodes that disagree for a while",
            "web --consensus pos": "watch the validators take turns in your browser",
        }
    )
