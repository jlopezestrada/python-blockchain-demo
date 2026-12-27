# Guide

A short course on blockchains with this project. Every chapter has an idea, the file where it lives,
something to run and an exercise. An hour is enough for the first five chapters.

On macOS and Linux the command is usually `python3`; on Windows it is `python` or `py`.

| | Chapter | File |
| --- | --- | --- |
| 1 | [Blocks and hashes](#1-blocks-and-hashes) | `examples/tiny_chain.py` |
| 2 | [Transactions and signatures](#2-transactions-and-signatures) | `transaction.py`, `wallet.py`, `crypto.py` |
| 3 | [Merkle trees](#3-merkle-trees) | `merkle.py`, `block.py` |
| 4 | [Proof of Work](#4-proof-of-work) | `mining.py`, `consensus.py` |
| 5 | [Attacking the chain](#5-attacking-the-chain) | `tamper.py`, `validation.py` |
| 6 | [The state and the mempool](#6-the-state-and-the-mempool) | `state.py`, `mempool.py` |
| 7 | [A network, forks and confirmations](#7-a-network-forks-and-confirmations) | `blockchain.py`, `network/node.py` |
| 8 | [Proof of Stake](#8-proof-of-stake) | `consensus.py` |
| 9 | [Smart contracts](#9-smart-contracts) | `contracts/` |

The files are in `src/blockchain_demo/` unless the path says otherwise.

## 1. Blocks and hashes

A hash function turns any data into a fingerprint of fixed size. Change one letter and the
fingerprint is completely different. A block contains some data and the fingerprint of the block
before it, so the blocks form a chain: to change an old block without breaking the chain, you have to
change every block after it as well.

```bash
python examples/tiny_chain.py
```

That file is a complete blockchain in less than 80 lines. Read it first. The rest of the project
exists because of what it lacks.

**Exercise.** Edit the data of the *last* block of the tiny chain. Is it detected? Why is the last
block the weakest?

## 2. Transactions and signatures

A blockchain has no passwords. An account is an address, an address is the hash of a public key, and
only the holder of the private key can sign a payment from it. Everybody can check the signature.

The signature covers all the fields of the transaction, including two that prevent copying it:

- the **sequence number** counts the transactions of the sender, so each one can run only once;
- the **chain id** names the network, so it cannot run on another one.

```python
from blockchain_demo import Blockchain, ChainConfig, Wallet

alice, bob = Wallet.create(), Wallet.create()
chain = Blockchain(ChainConfig(allocations={alice.address: 100}))
payment = alice.transfer(chain, bob.address, 30, fee=1)
print(payment.to_dict())
```

**Exercise.** Use `dataclasses.replace(payment, amount=40)` to build a greedier payment and give it
to `chain.add_transaction`. What does the chain answer? What if you send the original twice?

## 3. Merkle trees

The header of a block does not hash the list of transactions directly. It hashes them in pairs, then
the results in pairs, until one hash is left: the Merkle root. With it, somebody who only has the
header can check that a transaction is in the block by looking at a handful of hashes instead of all
the transactions. That is how a wallet on a phone can work.

Open a transaction in the web interface (`python main.py web`) and look at its proof.

**Exercise.** How many hashes does the proof need in a block with 1,000 transactions? And with a
million?

## 4. Proof of Work

Anybody could write a new block, so the network makes it expensive: the hash of the block, read as a
number, must be below a target. The only way is to change the **nonce** and try again. The result is
checked with a single hash.

```bash
python main.py --difficulty 5 --verbose
python main.py benchmark
```

Each extra zero multiplies the work by 16. Real networks adjust the difficulty so that blocks appear
at a steady pace however many miners there are. Try `python main.py web --block-time 5`.

**Exercise.** Write down the time that the demo needs with difficulties 3 to 6. Does it grow as you
expected? Why does it vary, and why is a miner never "almost there"?

## 5. Attacking the chain

"The blockchain is immutable" is a slogan. The blocks are just data on a disk, and the owner of the
disk can edit them. What the design achieves is that an edit is evident, or too expensive.

```bash
python main.py tamper
```

The attacker repairs one check after another. Computing power can redo hashes and proofs, but not
the signature of somebody else. And if you rewrite *your own* payment, the forged chain is perfectly
valid: it loses only because the honest one has more work.

**Exercise.** In the tamper lab of the web interface, predict which checks will fail before you reveal
each step.

## 6. The state and the mempool

The chain stores history. The balances are the result of replaying it, and each node does that on its
own. The header contains a hash of all balances, the **state root**, so a disagreement is noticed at
once.

Transactions wait in the **mempool** until a miner picks them. Space is limited, so miners start with
the highest fees.

**Exercise.** Send three payments with different fees in the web interface, look at the list of those that
wait, and mine a block. Then try to pay more than you have.

## 7. A network, forks and confirmations

Every node has its own copy. When two miners find a block at the same time, there are two valid
chains for a while. The rule is simple: the one with the most accumulated work wins, and the nodes on
the other branch switch.

```bash
python main.py network
```

Or with real nodes, each in its own terminal. The first two compete for the blocks, and the third one
only watches them:

```bash
python main.py wallet new ana
python main.py wallet new berta
python main.py node --port 8001 --mine ana --block-time 5
python main.py node --port 8002 --mine berta --peer http://127.0.0.1:8001
python main.py node --port 8003 --peer http://127.0.0.1:8001 --peer http://127.0.0.1:8002
```

`docker compose up` does the same in three containers.

**Exercise.** On the network page of the web interface, cut the line of one node, spend the same coins on both sides, mine a
different number of blocks on each, and join them again. Which payment survives? How many
confirmations would you wait for before you hand over a car?

## 8. Proof of Stake

Instead of burning electricity, validators lock coins. Each turn is drawn at random, in proportion to
the stake. It needs no computing power, but it is harder to get right, and `consensus.py` explains two
attacks that shaped even this small version.

```bash
python main.py stake
python main.py web --consensus pos
```

**Exercise.** Read `ProofOfStake.proposer`. What could a validator do if the seed were known a year in
advance and stakes took effect at once?

## 9. Smart contracts

A contract is a program stored on the chain that can hold coins. Every node runs it and must get the
same result, so it cannot use random numbers, files or the network, and every instruction costs gas
so that no program runs forever.

```bash
python main.py contract
```

The language and all instructions are in [contracts.md](contracts.md).

**Exercise.** Write a "piggy bank" that accepts coins from anybody and only returns them to its creator
after a certain height.

## How real networks differ

| | This project | Bitcoin | Ethereum |
| --- | --- | --- | --- |
| Hash | SHA-256 | Double SHA-256 | Keccak-256 |
| Signatures | ECDSA, secp256k1 | ECDSA and Schnorr, secp256k1 | ECDSA for accounts, BLS for validators |
| Ledger | Accounts | Unspent outputs | Accounts |
| Encoding | JSON | Binary | RLP and SSZ |
| Block producers | Work or stake | Work | Stake |
| Block time | Your choice | About 10 minutes | 12 seconds |
| Choice of branch | Most weight; no change deeper than 100 blocks | Most work | Most votes of validators |
| Finality | By depth | Never absolute, only less and less likely to change | By vote of two thirds of the stake |
| Contracts | Stack machine with fewer than 40 instructions | Limited scripts | Stack machine (EVM) |
| Cheating validators | Not punished | Do not apply | Lose part of their stake |
