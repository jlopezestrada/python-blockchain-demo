# HTTP interface

Every node answers to JSON over HTTP. The web interface, the wallet commands and the other nodes all
use the interface of this page, and so can you. The objects themselves, such as blocks and
transactions, are defined in the [protocol](protocol.md).

Start three nodes to try it, and ask the first one how it is:

```bash
python main.py web --no-browser
curl http://127.0.0.1:8000/api/status
```

From Python, `NodeClient` does the same and turns the answers into objects:

```python
from blockchain_demo.network import NodeClient
from blockchain_demo.wallet import Wallet

client = NodeClient("http://127.0.0.1:8000")
alice, bob = Wallet.from_demo_name("alice"), Wallet.from_demo_name("bob")
print(client.status()["height"], client.account(alice.address)["balance"])
client.submit_transaction(alice.transfer(client, bob.address, 5, fee=1))
print(client.get("/mempool")["transactions"][0]["hash"])
```

The examples below are real answers of such a playground, with line breaks to make them readable. Long
hex strings are cut with `…`, and `...` stands for more of the same.

## Overview

| Route | Purpose |
| --- | --- |
| [`GET /api/status`](#status) | Where the node stands |
| [`GET /api/config`](#status) | The rules of its chain |
| [`GET /api/validate`](#status) | Check the whole chain again |
| [`GET /api/blocks`](#blocks) | Some blocks of the chain |
| [`GET /api/blocks/{height or hash}`](#blocks) | One block |
| [`GET /api/forks`](#blocks) | Known blocks outside the chain |
| [`GET /api/transactions/{hash}`](#transactions) | A confirmed or pending transaction |
| [`GET /api/transactions/{hash}/proof`](#transactions) | Evidence that a block contains it |
| [`GET /api/mempool`](#transactions) | The pending transactions |
| [`POST /api/transactions`](#transactions) | Send a signed transaction |
| [`GET /api/accounts`](#accounts) | Who has what |
| [`GET /api/accounts/{address}`](#accounts) | One account and its history |
| [`GET /api/contracts`](#contracts) | The deployed contracts |
| [`GET /api/contracts/{address}`](#contracts) | One contract: code, storage, events |
| [`POST /api/contracts/{address}/dry-run`](#contracts) | Try a call without a transaction |
| [`GET /api/examples`](#contracts) | The contracts of the library |
| [`GET /api/peers`](#between-nodes) | The nodes that this one talks to |
| [`POST /api/peers`](#between-nodes) | Introduce a node to this one |
| [`POST /api/sync`](#between-nodes) | Get the blocks that you lack |
| [`POST /api/blocks`](#between-nodes) | Hand over a new block |
| [`GET /api/playground`](#playground) | Wallets and nodes of the playground |
| [`POST /api/playground/wallets`](#playground) | Create a wallet |
| [`POST /api/playground/transactions`](#playground) | Fill in, sign and send a transaction |
| [`POST /api/playground/mine`](#playground) | Mine some blocks now |
| [`POST /api/playground/production`](#playground) | Switch automatic mining on or off |
| [`POST /api/playground/nodes/{name}`](#playground) | Cut or restore the connection of a node |
| [`POST /api/playground/tamper`](#playground) | Attack a copy of the chain |

## Conventions

- Amounts are whole coins, and times are milliseconds since the Unix epoch.
- A `POST` needs the header `Content-Type: application/json` and one JSON object of at most
  2,000,000 bytes. Without that header the answer is 415. A page of another website cannot send it
  without permission, which a node never gives, so such a page cannot use the node on your computer.
- An unknown field is an error, so a typing mistake does not go unnoticed. An optional field may be
  left out or `null`.
- Numbers with a decimal point, repeated keys and text with half a character are errors.
- The connection is closed after 10 seconds of silence.

### Errors

Whatever goes wrong, the answer has this form. The code is for programs and the message for people:

```console
$ curl http://127.0.0.1:8000/api/blocks/99
{"error": {"code": "not_found", "message": "there is no block 99"}}
```

| Status | Codes | Meaning |
| --- | --- | --- |
| 400 | `bad_request`, `bad_host` | The request makes no sense |
| 404 | `not_found` | There is no such address, block, transaction, contract or node |
| 405 | `method_not_allowed` | The header `Allow` names the method that works |
| 409 | `disconnected`, `cannot_mine`, `no_common_block`, `name_taken`, `too_many` | Not possible in the current situation |
| 413 | `too_large` | The body has more than 2,000,000 bytes |
| 415 | `not_json` | The header `Content-Type: application/json` is missing |
| 422 | `invalid_transaction`, `invalid_contract`, `peer_not_accepted`, `not_acceptable`, `unknown_wallet`, `unknown_address`, `unknown_example`, `unknown_parent`, and the codes of a [validation report](#status) such as `bad_proof` | Well written, but against the rules |
| 500 | `storage`, `internal` | A problem of the node. Its log has the details |

## Status

`GET /api/status` tells where the node stands. Other nodes compare its `total_work` with their own.

```json
{
  "node_id": "e16bec4c664de4e9", "name": "A", "version": "1.0.0",
  "chain_id": "playground-820be6d48633d773", "network": "playground",
  "genesis_hash": "29658957524e0671…", "consensus": "pow",
  "height": 3, "tip_hash": "0000ca44d0248ecb…", "tip_timestamp": 1798323121578,
  "total_work": 196608, "difficulty": 65536, "leading_zeros": 4,
  "reward": 50, "supply": 3150, "mempool_size": 0, "peer_count": 2,
  "connected": true, "playground": true,
  "production": {"active": false, "miner": null, "height": null, "attempts": 0, "hash_rate": 0},
  "retargeting": false, "target_block_time": 10000
}
```

- `node_id` is random and new at every start. A node recognises itself by it.
- `difficulty` is that of the next block: the number of hashes that it takes on average.
  `leading_zeros` is the setting from which the difficulty started. It means nothing with Proof of
  Stake.
- `production` describes the search for the next block. With Proof of Stake only `active` matters,
  since there is no search.
- `connected` is false while the node plays that its connection is cut.

`GET /api/config` returns the rules of the chain, as the [protocol](protocol.md) defines them. A node
that wants to join copies them, because a single difference would make it another network.

```json
{
  "name": "playground", "consensus": "pow", "leading_zeros": 4, "block_reward": 50,
  "halving_interval": 1000, "target_block_time": 10000, "retarget_interval": 0,
  "max_block_transactions": 100, "genesis_timestamp": 1735689600000,
  "allocations": {"BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD": 1000, "...": 1000},
  "stakes": {}
}
```

`GET /api/validate` checks every block again, from the genesis block on, and reports each problem as
`{"code", "message"}`. `seconds` is the time that it took.

```json
{
  "valid": true, "issue_count": 0,
  "blocks": [{"height": 0, "hash": "29658957524e0671…", "issues": []}, "..."],
  "seconds": 0.002
}
```

## Blocks

`GET /api/blocks?start=1&limit=1` returns up to `limit` blocks (1 to 100, normally 20) from the height
`start` upwards. Without `start` you get the most recent ones. The order is always ascending, and
`height` is that of the whole chain.

```json
{
  "blocks": [
    {
      "hash": "00003453e6498d57…",
      "header": {
        "height": 1, "previous_hash": "29658957524e0671…", "timestamp": 1798323101578,
        "merkle_root": "bb7f0e800fd544ad…", "state_root": "ddbdac0a47e8cbb3…",
        "difficulty": 65536, "proposer": "BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD",
        "message": "", "nonce": 13880, "public_key": "", "signature": ""
      },
      "transactions": [
        {"hash": "227e3a3ec660715e…", "transaction": {"type": "coinbase", "...": "..."},
         "receipt": {"success": true, "...": "..."}},
        "..."
      ],
      "size": 1159, "on_chain": true, "confirmations": 3
    }
  ],
  "height": 3
}
```

`GET /api/blocks/{height or hash}` returns one such block. By height you only find blocks of the chain,
and by hash also those of other branches.

`GET /api/forks` returns `{"blocks": [...]}` with the known blocks outside the chain. Their `on_chain`
is false and their `confirmations` are 0. Their receipts tell what the transactions did on that branch,
which has no effect on the chain.

## Transactions

`GET /api/transactions/{hash}` finds a transaction. While its `status` is `pending`, the last five
fields are `null`, or 0 for the confirmations.

```json
{
  "status": "confirmed",
  "hash": "970028eb0d4346e2…",
  "transaction": {
    "type": "transfer", "chain_id": "playground-820be6d48633d773",
    "sender": "BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD",
    "recipient": "BJLRyuK249pM15dujcEXBM6upsvEbdAKxu",
    "amount": 25, "fee": 2, "sequence": 2, "timestamp": 1798323131685, "data": {"memo": "lunch"},
    "public_key": "03aa28d08f7b2b7e…", "signature": "36692dc5f00d1185…"
  },
  "receipt": {
    "transaction": "970028eb0d4346e2…", "success": true, "gas_used": 0, "return_value": null,
    "events": [], "error": null, "contract": null
  },
  "block_hash": "00002f00316c107c…", "height": 4, "position": 1, "confirmations": 1
}
```

`GET /api/transactions/{hash}/proof` returns the evidence that a block contains the transaction. Start
with the hash of the transaction, combine it with one `hash` after another on the given `side`, and you
must arrive at the `merkle_root` of the header. `valid` says that the node did so, but the point is that
you can do it yourself.

```json
{
  "transaction_hash": "970028eb0d4346e2…", "block_hash": "00002f00316c107c…", "height": 4,
  "header": {"height": 4, "merkle_root": "cd884c75d64e087e…", "...": "..."},
  "position": 1, "steps": [{"side": "left", "hash": "067afbbf6bb830d2…"}],
  "merkle_root": "cd884c75d64e087e…", "valid": true
}
```

`GET /api/mempool` returns `{"transactions": [{"hash", "transaction"}, ...]}`, at most 1,000 of them, in
the order in which a miner would pick them. Those that cannot be in the next block yet, because an
earlier one of the same sender is missing, come last.

`POST /api/transactions` takes a signed transaction, which is the `transaction` object of the examples
above, and passes it on to the peers. `added` is false if the node had it already. The status is 202,
because nothing is settled before a block includes it.

```json
{"hash": "970028eb0d4346e2…", "added": true}
```

A node never asks for a private key. Sign on your side, as `Wallet` does, and send the result.

## Accounts

`GET /api/accounts` returns the 200 richest accounts, contracts included. `sequence` is the number of
confirmed transactions of the account.

```json
{
  "accounts": [
    {"address": "BJLRyuK249pM15dujcEXBM6upsvEbdAKxu", "balance": 1155, "sequence": 2, "stake": 0,
     "is_contract": false, "contract_name": null},
    "..."
  ]
}
```

`GET /api/accounts/{address}` returns one of them with two more fields. An address that nobody has used
is no error: it has 0 coins.

- `next_sequence` is the sequence number for the next transaction. It counts the pending ones too.
- `history` has the last 50 transactions of the account in the form of
  `GET /api/transactions/{hash}`: first the pending ones, then the confirmed ones, the latest first.

## Contracts

`GET /api/contracts` lists the deployed contracts. `example` is the name of the library contract with
the same code, or `null`. The `name` was chosen by the creator, so it proves nothing.

```json
{
  "contracts": [
    {"address": "CNc6eT9iHpVzD5B3rPgmPxWXoeZWQFaeqC", "name": "counter",
     "creator": "BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD", "balance": 0, "example": "counter"}
  ]
}
```

`GET /api/contracts/{address}` adds what is inside:

```json
{
  "address": "CNc6eT9iHpVzD5B3rPgmPxWXoeZWQFaeqC", "...": "...",
  "source": "; COUNTER - the \"hello world\" of smart contracts\n...",
  "instructions": [["VALUE"], ["NOT"], ["ASSERT", "this contract does not accept coins"], "..."],
  "storage": {"count": 1},
  "methods": [
    {"name": "increment", "params": [], "payable": false, "view": false,
     "description": "Add one and return the new count."},
    "..."
  ],
  "events": [{"height": 3, "transaction": "b8ea16ff6cbff9b7…", "name": "incremented", "value": 1}]
}
```

- `source` is the commented original for a contract of the library. The chain only stores
  instructions, so for any other contract it is made from them. `methods` is then `null`.
- `events` has the last 50, the latest first.

`POST /api/contracts/{address}/dry-run` runs the contract on this node only. Nothing changes and
nothing is paid.

| Field | Meaning |
| --- | --- |
| `args` | Arguments of the call, such as `["increment"]` |
| `caller` | Optional: address that would call. Normally the contract itself |
| `amount` | Optional: coins that it would send |
| `trace` | Optional: `true` to see every step |

```json
{
  "success": true, "return_value": 2, "gas_used": 90, "error": null,
  "events": [{"name": "incremented", "value": 2}],
  "storage": {"count": 2},
  "trace": [
    {"position": 0, "instruction": ["VALUE"], "gas_left": 99999, "stack": []},
    {"position": 1, "instruction": ["NOT"], "gas_left": 99997, "stack": [0]},
    "..."
  ]
}
```

A contract that fails is an answer like any other: the status is 200, `success` is false and `error`
says why. `trace` is only there if you ask for it. It has at most 2,000 steps, and fewer if the values
on the stack are very long.

`GET /api/examples` returns `{"examples": [...]}` with the `name`, `title`, `description`, `source` and
`methods` of every contract of the library. The `type` of a parameter is one of those in
[contracts](contracts.md), such as `address` or `integer`.

## Between nodes

A node that calls another one adds the header `X-Blockchain-Peer` with its own address. The other one
uses it for one thing: not to send the same news back.

`GET /api/peers` lists the nodes that this one talks to. Their `height` and `total_work` are what they
claimed when they were `last_seen`. After five `failures` in a row, a peer is forgotten, unless the
operator of the node chose it.

```json
{
  "peers": [
    {"url": "http://127.0.0.1:41057", "name": "B", "height": 3, "tip_hash": "0000ca44d0248ecb…",
     "total_work": 196608, "last_seen": 1798323131661, "failures": 0},
    "..."
  ]
}
```

`POST /api/peers` with `{"url": "http://127.0.0.1:8001"}` introduces a node, usually the one that sends
it. This node first asks the new one for its status and only accepts it with the same genesis block. The
answer is `{"added": true}`, or false if it was a peer already. Otherwise the error names the difference:

```json
{
  "error": {
    "code": "peer_not_accepted",
    "message": "http://127.0.0.1:42899 belongs to another network: the peer uses leading_zeros 2, this node uses 4"
  }
}
```

`POST /api/sync` returns the blocks that somebody lacks. The `locator` lists hashes of their chain from
the tip downwards, first one by one and then in ever larger steps. The first hash that is also on the
chain of this node is where the two chains part, and `blocks` has what follows it: at most 50 blocks and
about 8 MB. Ask again until nothing follows.

```console
$ curl -H 'Content-Type: application/json' http://127.0.0.1:8000/api/sync \
    -d '{"locator": ["0000ca44d0248ecb…", "0000a08ef359419c…", "29658957524e0671…"]}'
{"start": 4, "blocks": [{"header": {"height": 4, "...": "..."}, "transactions": ["..."]}]}
```

`POST /api/blocks` hands over a block, as `{"block": {"header": {...}, "transactions": [...]}, "sender":
"http://127.0.0.1:8001"}`. The answer is `{"result": "extended"}`, or one of these:

| `result` | Meaning |
| --- | --- |
| `extended` | It is the new tip of the chain |
| `side_branch` | It is valid, but another branch has more work |
| `reorganised` | Its branch now has the most work and has become the chain |
| `already_known` | It was here before |
| `syncing` | Blocks before it are missing. The node is asking the `sender` for them |

Without a `sender`, a block whose parent is missing gives the error `unknown_parent`.

## Playground

These routes only exist on the first node of `python main.py web`, which holds the wallets and signs for
whoever asks. **The keys of Alice, Bob and Charlie are public knowledge**: they are computed from the
names. Never use them for anything of value.

Wherever an address is expected, the name of a wallet will do. In `args`, write it as `"@bob"`. `node` is
always optional, and is the first node, `A`, if it is absent.

`GET /api/playground` returns the wallets and the three nodes. With Proof of Stake, `slot_schedule` tells
who may forge a block in the next five slots, as things are now.

```json
{
  "wallets": [{"name": "alice", "address": "BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD"}, "..."],
  "nodes": [
    {"name": "A", "url": "http://127.0.0.1:8000", "height": 3, "tip_hash": "0ff5d96f479754e7…",
     "total_work": 3, "connected": true, "mempool_size": 0, "producing": true},
    "..."
  ],
  "slot_schedule": [
    {"slot": 1, "starts_at": 1798323169955, "proposer": "B9rkYK57256NsCF75g7kpv4fnNE1fdT7Qq"},
    "..."
  ]
}
```

`POST /api/playground/wallets` with `{"name": "dora"}` creates a wallet with a random key. It is only in
memory, so it is gone when the program ends.

```json
{"name": "dora", "address": "BS5a9Lc7LAqfn64vxNZGoEoxybGCCyDTLz"}
```

`POST /api/playground/transactions` builds, signs and sends a transaction.

```console
$ curl -H 'Content-Type: application/json' http://127.0.0.1:8000/api/playground/transactions \
    -d '{"wallet": "alice", "type": "transfer", "recipient": "bob", "amount": 25, "memo": "lunch"}'
{"hash": "970028eb0d4346e2…", "transaction": {"type": "transfer", "...": "..."}}
```

| `type` | Fields besides `wallet` and `type` |
| --- | --- |
| `transfer` | `recipient`, `amount`, optionally `memo` |
| `deploy` | `example` or `source`, optionally `name` and `amount` |
| `call` | `contract` (its address), optionally `args` and `amount` |
| `stake`, `unstake` | `amount` |

All of them accept `fee`, `sequence` and `node`. Normally the fee is 10 for a call and the lowest one that
is allowed for the rest, and the sequence number is the next one of the sender. Choose them yourself to
replace a pending transaction, which takes a higher fee, or to spend the same coins twice while a node is
cut off.

`POST /api/playground/mine` accepts `miner`, `count` (1 to 30, normally 1) and `node`, and answers when
the blocks are there. It stops after two minutes, even if some are missing. With Proof of Stake, the
error `cannot_mine` explains why there is nothing to mine.

```json
{"blocks": [{"hash": "00002f00316c107c…", "height": 4, "nonce": 132033, "attempts": 132034,
             "seconds": 0.0409}]}
```

`POST /api/playground/production` with `{"active": true, "node": "B"}` makes a node mine all the time,
with a pause of 2 seconds after each block. The answer repeats what is now the case:
`{"node": "B", "active": true}`. Proof of Stake nodes always forge.

`POST /api/playground/nodes/{name}` with `{"connected": false}` cuts a node off from the others, and with
`true` it finds them again. The answer describes the node as `GET /api/playground` does. Meanwhile, it
still serves you, so you can spend the same coins on both sides and watch what happens afterwards.

`POST /api/playground/tamper` edits a transaction in a copy of the chain, and then tries to cover up the
change. The real chain stays as it is.

```console
$ curl -H 'Content-Type: application/json' http://127.0.0.1:8000/api/playground/tamper \
    -d '{"height": 1, "position": 1, "amount": 900}'
{"steps": [{"title": "Edit the transaction", "explanation": "The header of the block still ...",
            "report": {"valid": false, "issue_count": 6, "blocks": ["..."]}, "blocks": ["..."]}, "..."],
 "original": ["..."]}
```

`position` counts from 0, which is the coinbase. Give a new `amount`, a new `recipient` or both. Each step
has the `report` of a validation and the `blocks` as they are then, without receipts, to compare them with
the `original` ones.

## Before you open a node to others

By default a node only listens on `127.0.0.1`, so only programs on your computer can reach it. With
`--host 0.0.0.0` everybody in your network can. Consider this first:

- There are no user accounts and no encryption. Whoever reaches a node may use every route of it.
- In a playground, that includes spending the coins of its wallets. A playground that listens on
  `127.0.0.1` only answers to requests for `localhost`, `127.0.0.1` or `[::1]`, so that no website can
  reach it under a name of its own.
- A node contacts the addresses that others announce. Somebody could use it to find out which addresses
  of your network answer.
- Requests, connections, peers and pending transactions are limited, but this is a program to learn
  from. It is not made to withstand the internet.
