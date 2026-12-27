"""A whole blockchain in one page: hash, link, mine, validate, tamper.

Run it with ``python examples/tiny_chain.py``. What it lacks, and the module of
src/blockchain_demo that adds it:

* signatures, so that only Alice can spend the coins of Alice ... crypto.py, wallet.py
* balances, so that nobody spends coins they do not have ........ state.py
* a proof that one payment is in a block, without the others .... merkle.py
* a rule to choose between two competing chains ................. blockchain.py
* other computers ............................................... network/
"""

import hashlib
import json
from dataclasses import dataclass, replace

DIFFICULTY = 4  # zeros at the start of every hash: 16**4 = 65,536 attempts on average


@dataclass(frozen=True)
class Block:
    """Some payments, the hash of the block before and the number that miners look for."""

    height: int
    previous_hash: str
    payments: tuple[str, ...]
    nonce: int = 0

    @property
    def hash(self) -> str:
        """The fingerprint of everything above. One different character changes it."""
        content = [self.height, self.previous_hash, self.payments, self.nonce]
        return hashlib.sha256(json.dumps(content).encode()).hexdigest()


def mine(block: Block) -> Block:
    """Try one nonce after the other until the hash starts with enough zeros."""
    while not block.hash.startswith("0" * DIFFICULTY):
        block = replace(block, nonce=block.nonce + 1)
    return block


def find_problem(chain: list[Block]) -> str:
    """Check every proof and every link, and return the first problem or nothing."""
    previous_hash = "0" * 64
    for block in chain:
        if block.previous_hash != previous_hash:
            return f"block {block.height} does not point to the block before it"
        if not block.hash.startswith("0" * DIFFICULTY):
            return f"block {block.height} has no proof of work"
        previous_hash = block.hash
    return ""


def main() -> None:
    """Build a chain of three blocks and try to change the past."""
    chain: list[Block] = []
    ledger = [["Genesis"], ["Alice pays Bob 50", "Bob pays Charlie 20"], ["Charlie pays Alice 10"]]
    for payments in ledger:
        previous_hash = chain[-1].hash if chain else "0" * 64
        chain.append(mine(Block(len(chain), previous_hash, tuple(payments))))
        print(chain[-1].height, chain[-1].hash, "nonce", chain[-1].nonce, *payments, sep="  ")
    print("The chain is", find_problem(chain) or "valid", end="\n\n")

    print("Now somebody changes a payment of block 1:")
    chain[1] = replace(chain[1], payments=("Alice pays Bob 5", "Bob pays Charlie 20"))
    print("  Found:", find_problem(chain))
    print("They mine block 1 again:")
    chain[1] = mine(chain[1])
    print("  Found:", find_problem(chain))
    print("They have to mine every later block too, faster than all the others add new ones.")


if __name__ == "__main__":
    main()
