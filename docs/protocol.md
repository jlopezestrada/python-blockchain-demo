# Protocol

This page is the exact definition of the chain. With it, you could write a compatible node in
another language. For the ideas behind it, read the [guide](guide.md) first.

## Data

- Every integer is between 0 and 2^53 − 1, so JSON is exact in every language. There are no floats.
- Times are integer milliseconds since the Unix epoch.
- **Canonical JSON** is JSON with sorted keys, no spaces, and non-ASCII characters escaped as
  `\uXXXX`. Every hash of a document is the SHA-256 of its canonical JSON.
- Hashes, keys and signatures are lowercase hex. Text may not contain lone surrogates.
- Objects have exactly the fields listed here. A missing or an extra field is an error, because an
  ignored field would let two different documents pass for the same block.

## Keys and addresses

| Item | Definition |
| --- | --- |
| Private key | 32 bytes, a number from 1 to n − 1 of the curve secp256k1 |
| Public key | 33 bytes, compressed SEC 1 |
| Signature | 64 bytes, `r` then `s`; ECDSA over SHA-256 with the nonce of RFC 6979 and low `s` |
| Account address | Base58Check with version `0x19` of the first 20 bytes of SHA-256(SHA-256(public key)); starts with `B` |
| Contract address | Base58Check with version `0x1c` of the first 20 bytes of the double SHA-256 of the 32-byte hash of the deploying transaction; starts with `C` |

## Transactions

| Field | Meaning |
| --- | --- |
| `type` | `coinbase`, `transfer`, `deploy`, `call`, `stake` or `unstake` |
| `chain_id` | Name of the network and the first 16 characters of its configuration hash |
| `sender` | Address, or `null` in a coinbase |
| `recipient` | Address, or `null` for `deploy`, `stake` and `unstake` |
| `amount`, `fee` | Coins |
| `sequence` | Number of earlier transactions of the sender; the block height in a coinbase |
| `timestamp` | Informative only |
| `data` | `{}`, or `{"memo"}`, `{"code","name"}`, `{"args"}` depending on the type |
| `public_key`, `signature` | Of the sender; empty in a coinbase |

The signature covers the bytes `blockchain-demo/transaction\n` followed by the canonical JSON of all
fields except `signature`. The **transaction hash** covers all fields, the signature included.

A transaction is valid in a block when:

1. its fields respect the types and limits, and it takes at most 16,384 bytes;
2. `chain_id` is the one of the chain, and the signature belongs to the sender;
3. `sequence` is exactly the next one of the sender;
4. the sender has `amount + fee` coins (only the fee for `unstake`);
5. the fee is at least 1 for a `call`, and 1 per 100 bytes for a `deploy`;
6. the contract of a `call` exists;
7. `stake` and `unstake` happen on a Proof of Stake chain, and some stake remains.

A `call` may fail inside the contract. It then stays in the block: the fee is paid and the sequence
number is used, but the coins and the storage go back to what they were.

## Blocks

| Header field | Meaning |
| --- | --- |
| `height` | Height of the previous block plus one |
| `previous_hash` | Hash of the previous block |
| `timestamp` | Later than the previous block, and not in the future beyond the tolerance |
| `merkle_root` | Commitment to the transactions |
| `state_root` | Commitment to all accounts and contracts after the block |
| `difficulty` | Expected number of hashes; must be the value that the rules give |
| `proposer` | Address that receives the reward |
| `message` | Up to 100 characters of free text |
| `nonce` | Solution of the Proof of Work; 0 in Proof of Stake |
| `public_key`, `signature` | Of the proposer in Proof of Stake; empty in Proof of Work |

```text
seal hash  = SHA-256(canonical JSON of the header without nonce and signature)
block hash = SHA-256(seal hash ‖ nonce as 8 bytes, big-endian ‖ signature as hex text)
```

The first transaction is the coinbase. All its fields follow from the block: the recipient is the
proposer and the amount is the block reward plus all fees. The other transactions are executed in
order, and the coinbase is credited last.

A block has at most `max_block_transactions` transactions besides the coinbase, 1,000,000 bytes of
transactions and 1,000,000 of gas, counted by the gas limits of its calls.

### Merkle tree

A leaf is SHA-256(`0x00` ‖ transaction hash) and an inner node is SHA-256(`0x01` ‖ left ‖ right). A
node without a sibling moves up unchanged. The root of an empty list is SHA-256 of nothing.

### State root

The Merkle root of these hashes, ordered by the text before the arrow:

```text
account:<address>  →  hash of ["account", address, balance, sequence, stake]
contract:<address> →  hash of ["contract", address, creator, name, code, storage]
```

Accounts in which all three numbers are 0 do not exist.

## Configuration and genesis block

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | `blockchain-demo` | Name of the network |
| `consensus` | `pow` | `pow` or `pos` |
| `leading_zeros` | 4 | Initial difficulty is 16^leading_zeros |
| `block_reward` | 50 | New coins per block |
| `halving_interval` | 1,000 | Blocks until the reward halves; 0 for never |
| `target_block_time` | 10,000 | Milliseconds between blocks; length of a slot in Proof of Stake |
| `retarget_interval` | 0 | Blocks between difficulty adjustments; 0 for never |
| `max_block_transactions` | 100 | Besides the coinbase |
| `genesis_timestamp` | 1735689600000 | 2025-01-01, 00:00 UTC |
| `allocations` | `{}` | Initial balances by address |
| `stakes` | `{}` | Initial stakes by address |

The configuration hash covers all of them plus `"protocol": 1`. The genesis block follows from the
configuration alone, and its message is `Genesis Block <configuration hash>`. Two nodes whose rules
differ in anything therefore have different genesis blocks and refuse each other.

## Proof of Work

A block is sealed when `block hash × difficulty < 2^256`, reading the hash as a number. With a
difficulty of 16^N, that is the same as N leading zero digits.

After every `retarget_interval` blocks, the difficulty is multiplied by the intended duration of
those blocks and divided by the real one, by a factor of at most 4 up or down. The first window
starts at block 1, because the genesis timestamp says nothing about mining.

## Proof of Stake

Slot *s* begins *s* × `target_block_time` after the timestamp of the previous block. A block at height
*h* in slot *s* must come from the validator chosen like this:

1. take the stakes as they were after block *h* − 10 (or the genesis block), ordered by address;
2. compute the hash of `["proof-of-stake", hash of block h − 5 (or genesis), h, s]`;
3. take that number modulo the total stake, and find in whose interval it falls.

The proposer signs `blockchain-demo/block\n` followed by the 32 bytes of the seal hash. The difficulty
is always 1.

## Choice of the chain

Each block weighs its difficulty. The chain is the branch with the greatest total weight, and the
first one seen wins a tie. No branch may start more than 100 blocks below the tip.

A block may be ahead of the local clock by at most half of `target_block_time`, and never more than
2 minutes. This check only applies to blocks that arrive, not to those that are already stored.

## Files

A chain file has one canonical JSON document per line: `{"config": …, "format": 1}` and then the
blocks `{"header": …, "transactions": […]}` in order of arrival, side branches included. Lines are
only ever appended.

## Known limits

This is teaching software. Do not use it for anything of value.

- The cryptography is not constant time.
- Nobody is punished for signing two competing Proof of Stake blocks, and staked coins can be
  withdrawn at once. Whoever proposes block *h* − 5 can try several versions of it to influence the
  draw for block *h*.
- Within the last 100 blocks, a validator can use slots that others missed long ago to build a longer
  branch.
- A new node trusts the first peers that it meets, and two halves of a network that are separated for
  more than 100 blocks need a person to choose one.
