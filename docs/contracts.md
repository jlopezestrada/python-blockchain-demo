# Smart contracts

A smart contract is a program that lives on the chain and can hold coins. Once deployed, nobody can
replace it, and every node runs it and must get the same result. This page explains how to write one,
try it and deploy it. For something to run first, `python main.py contract` tells the story of a
crowdfunding campaign, and `python main.py web` lets you deploy the examples and call them from forms.

- [A first contract](#a-first-contract)
- [Try it and deploy it](#try-it-and-deploy-it)
- [Watch it run](#watch-it-run)
- [How the machine works](#how-the-machine-works)
- [Instructions](#instructions)
- [Gas and fees](#gas-and-fees)
- [Limits](#limits)
- [Before you trust it with coins](#before-you-trust-it-with-coins)
- [The examples](#the-examples)

## A first contract

A billboard has room for one message. Pay more than the last author and yours takes its place. Save
this as `billboard.asm`:

```asm
; BILLBOARD - one message for everybody to see
;
; Whoever pays more than the last author can replace the message. The last author
; gets their coins back, so the contract holds the price of one message and no more.
;
; Methods: write(text) with coins, remove(), read()
; Storage: "message", "author", "price"

.name "billboard"

    ARG 0                   ; argument 0 is the name of the method
    PUSH "write"
    EQ
    JUMPI write
    VALUE                   ; the other methods refuse coins
    NOT
    ASSERT "this method does not accept coins"
    ARG 0
    PUSH "remove"
    EQ
    JUMPI remove
    ARG 0
    PUSH "read"
    EQ
    JUMPI read
    REVERT "unknown method"

write:
    VALUE                   ; stack: value
    PUSH "price"
    SLOAD                   ; stack: value price     (a missing key reads as 0)
    GT                      ; stack: 1 when value > price, else 0
    ASSERT "pay more than the last author"
    PUSH "price"
    SLOAD
    NOT
    JUMPI store             ; the board is empty, so there is nobody to pay back
    PUSH "author"
    SLOAD
    PUSH "price"
    SLOAD                   ; stack: author price
    TRANSFER
store:
    ARG 1
    PUSH "message"
    SSTORE                  ; takes the key and the value
    CALLER
    PUSH "author"
    SSTORE
    VALUE
    PUSH "price"
    SSTORE
    ARG 1
    LOG "written"
    STOP

remove:
    CALLER
    PUSH "author"
    SLOAD
    EQ                      ; the author of an empty board is 0, which is nobody
    ASSERT "only the author can remove the message"
    CALLER
    PUSH "price"
    SLOAD
    TRANSFER                ; give the coins back
    PUSH 0
    PUSH "message"
    SSTORE                  ; writing 0 deletes the key
    PUSH 0
    PUSH "author"
    SSTORE
    PUSH 0
    PUSH "price"
    SSTORE
    STOP

read:
    PUSH "message"
    SLOAD
    RETURN
```

The language is an *assembler*: one line is one instruction of the machine.

- A comment starts with `;` or `#` and runs to the end of the line.
- `write:` is a *label*. It marks the instruction that follows, so that `JUMP` and `JUMPI` can go there.
- An operand is an integer or a text in double quotes. Inside a text, write `\"` for a quote, `\\`
  for a backslash, `\n` for a new line and `\u20ac` for any character by its code.
- `.name` is optional and gives the contract a name. It is not an instruction.

The machine knows nothing about methods. It always starts at the first instruction, and by convention
the first argument of a call says what to do.

## Try it and deploy it

The best place to test a contract is a chain of your own, in memory, where mining takes no time. To
import the package from your own scripts, install it once with `python -m pip install -e .` in the
project folder. Then save this next to `billboard.asm` and run it:

```python
from pathlib import Path

from blockchain_demo import Blockchain, ChainConfig, Wallet
from blockchain_demo.contracts.assembler import parse

# Everybody can guess the keys of these wallets. Use Wallet.create() for real ones.
alice, bob, charlie = (Wallet.from_demo_name(name) for name in ("alice", "bob", "charlie"))
chain = Blockchain(
    ChainConfig(leading_zeros=0, allocations={alice.address: 1000, bob.address: 1000})
)


def send(transaction):
    """Put a transaction into a block and return its receipt."""
    chain.add_transaction(transaction)
    block = chain.mine_block(charlie.address)
    return chain.receipts(block.hash)[1]  # number 0 is the reward of the miner


program = parse(Path("billboard.asm").read_text(encoding="utf-8"))
deployment = alice.deploy(chain, program.name, program.code)
billboard = send(deployment).contract
print("deployed for a fee of", deployment.fee)

receipt = send(alice.call(chain, billboard, "write", "Hello!", amount=5))
print(receipt.success, receipt.events, "gas:", receipt.gas_used)

receipt = send(bob.call(chain, billboard, "write", "Buy my cakes", amount=5))
print(receipt.success, receipt.error)

receipt = send(bob.call(chain, billboard, "write", "Buy my cakes", amount=8))
print(receipt.success, "coins in the contract:", chain.balance_of(billboard))
print(chain.dry_run(billboard, "read").return_value)
```

It prints:

```text
deployed for a fee of 14
True (('written', 'Hello!'),) gas: 207
False pay more than the last author
True coins in the contract: 8
Buy my cakes
```

What to notice:

- **Deploying** is a transaction that stores the code. *No code runs*, so a contract that needs a setup
  has a method for it, usually called `init`. The receipt has the address of the contract, which starts
  with `C`.
- **Calling** is a transaction with arguments and, if you want, coins. The coins arrive before the code
  runs, so `VALUE` and the balance of the contract already include them.
- **A call can fail** and still be in a block. The receipt says why. The storage, the events and the
  coins are then as if the call had never happened, but the fee is paid: the nodes did the work.
- **Reading is free.** `dry_run` asks a single node, changes nothing and needs no transaction. It also
  tells you what a call *would* do; pass `caller=` and `amount=` for that.

To turn the script into a test, replace each `print` by an `assert`, and do not only try what should
work. Try to remove the message of somebody else, to pay less, to call `remove` twice and to send coins
to `read`. The tests of the examples, in `test/test_contract_library.py`, are a good model.

There are two more ways to deploy. On a running node, use a client instead of the chain:
`client = NodeClient("http://127.0.0.1:8000")`, from `blockchain_demo.network.client`, and then
`client.submit_transaction(alice.deploy(client, program.name, program.code))`. In the browser, start
`python main.py web`, open *Contracts* and paste your source code into *Your own contract*.

## Watch it run

`dry_run` can report every step. Add this to the script:

```python
def show(step):
    instruction = " ".join(str(part) for part in step.instruction)
    print(f"{step.position:>3}  {instruction:<20.20} {step.gas_left:>6}  {list(step.stack)}")


chain.dry_run(billboard, "read", trace=show)
```

The columns are the position in the program, the instruction, the gas that is left after paying for it,
and the stack *before* the instruction, with the top on the right:

```text
  0  ARG 0                 99999  []
  1  PUSH write            99998  ['read']
  2  EQ                    99996  ['read', 'write']
  3  JUMPI 16              99993  [0]
  4  VALUE                 99992  []
  5  NOT                   99990  [0]
  6  ASSERT this method d  99988  [1]
  7  ARG 0                 99987  []
  8  PUSH remove           99986  ['read']
  9  EQ                    99984  ['read', 'remove']
 10  JUMPI 42              99981  [0]
 11  ARG 0                 99980  []
 12  PUSH read             99979  ['read']
 13  EQ                    99977  ['read', 'read']
 14  JUMPI 61              99974  [1]
 61  PUSH message          99973  []
 62  SLOAD                 99963  ['message']
 63  RETURN                99962  ['Buy my cakes']
```

When a contract does not do what you expect, this is the first thing to look at.

## How the machine works

It is a *stack machine*, like the one of Ethereum. Instructions take their inputs from the top of a
stack and leave their result there. To compute `7 - 2`, push the left operand first:

```asm
    PUSH 7                  ; stack: 7
    PUSH 2                  ; stack: 7 2
    SUB                     ; stack: 5
    RETURN
```

- **Values** are integers from 0 to 9,007,199,254,740,991 (2^53 - 1, the largest number that JSON
  carries exactly in every language) or texts of up to 256 characters. There are no fractions, no
  negative numbers and no booleans: 1 is true and 0 is false.
- **Arithmetic is checked.** A result that does not fit makes the call fail instead of wrapping around.
  Silent overflow has emptied real contracts.
- **The storage** is a table from text to value that survives between calls. A key that is missing reads
  as 0, and writing 0 deletes a key. To keep one value per person, build the key:
  `PUSH "balance:"`, `CALLER`, `CONCAT`.
- **Paying out** is `TRANSFER`, and only the code of the contract can do it. It refuses invalid addresses
  and other contracts, so paying 0 coins is a way to check an address.
- **Events** are messages for applications. Contracts cannot read them.
- **The end** is `RETURN`, `STOP` or the last line, which keep the changes, or `REVERT`, a failed `ASSERT`
  or any mistake, which undo them.
- **Every node gets the same result**, so there is nothing to ask for a random number, a file, a web page
  or the exact time. `HEIGHT` and `TIMESTAMP` come from the block.

## Instructions

The operand, when there is one, is written after the name. *value* is an integer or a text, *target* is a
label, *depth* counts from the top of the stack, *index* is the number of an argument (the first one is
0), and *text* is the name of an event or an error message. In the column *Stack*, the top is on the right. In all cases, the
call fails when the stack does not hold what the instruction needs.

<!-- This table is generated from OPCODES in contracts/vm.py. A test fails when they differ. -->

| Instruction | Gas | Stack | What it does |
| --- | ---: | --- | --- |
| `PUSH value` | 1 | `-> v` | Put the operand on the stack. |
| `POP` | 1 | `a ->` | Discard the top. |
| `DUP depth` | 1 | `-> v` | Copy the value n below the top (0: the top). |
| `SWAP depth` | 1 | `a .. b -> b .. a` | Swap the top with the n-th below. |
| `ADD` | 2 | `a b -> a+b` | Add. |
| `SUB` | 2 | `a b -> a-b` | Subtract; reverts below zero. |
| `MUL` | 2 | `a b -> a*b` | Multiply. |
| `DIV` | 2 | `a b -> a/b` | Divide, rounding down; reverts when b is 0. |
| `MOD` | 2 | `a b -> a%b` | Remainder of a division; reverts when b is 0. |
| `EQ` | 2 | `a b -> a==b` | Equal. An integer never equals a text. |
| `NE` | 2 | `a b -> a!=b` | Different. |
| `LT` | 2 | `a b -> a<b` | Less than; integers only. |
| `GT` | 2 | `a b -> a>b` | Greater than; integers only. |
| `LE` | 2 | `a b -> a<=b` | Less than or equal; integers only. |
| `GE` | 2 | `a b -> a>=b` | Greater than or equal; integers only. |
| `NOT` | 2 | `a -> a==0` | 1 when a is 0, else 0. |
| `AND` | 2 | `a b -> r` | 1 when neither is 0. |
| `OR` | 2 | `a b -> r` | 1 when at least one is not 0. |
| `CONCAT` | 3 | `a b -> ab` | Join two values as text; integers become decimal. |
| `JUMP target` | 2 | `->` | Continue at another instruction. |
| `JUMPI target` | 3 | `c ->` | Jump when c is not 0. |
| `CALLER` | 1 | `-> address` | Who signed the transaction. |
| `CREATOR` | 1 | `-> address` | Who deployed this contract. |
| `VALUE` | 1 | `-> coins` | Coins sent with the call. |
| `SELF` | 1 | `-> address` | Address of this contract. |
| `HEIGHT` | 1 | `-> n` | Height of the current block. |
| `TIMESTAMP` | 1 | `-> ms` | Timestamp of the current block. |
| `ARGC` | 1 | `-> n` | Number of arguments. |
| `ARG index` | 1 | `-> v` | Argument n; reverts when it is missing. |
| `BALANCE` | 5 | `address -> coins` | Current balance of an address. |
| `SLOAD` | 10 | `key -> v` | Read from storage; 0 when the key is missing. |
| `SSTORE` | 50 | `v key ->` | Write to storage; writing 0 deletes the key. |
| `TRANSFER` | 50 | `address coins ->` | Pay from the contract to an account. |
| `LOG text` | 10 | `v ->` | Record an event with this name. |
| `ASSERT text` | 2 | `c ->` | Revert with the message when c is 0. |
| `REVERT text` | 1 | `->` | Undo everything and report the message. |
| `RETURN` | 1 | `v ->` | Finish with a result. |
| `STOP` | 1 | `->` | Finish without a result. |

## Gas and fees

Nobody can tell in advance whether a program ever stops, so every instruction costs *gas* and a call
ends when its gas runs out. The fee of the call buys the gas in advance:

| | |
| --- | --- |
| A fee of 1 coin buys | 100 gas |
| Smallest fee of a call | 1 coin |
| Fee of `wallet.call` unless you choose another | 10 coins, enough for one call of any example |
| Most gas for one call, whatever the fee | 100,000 (a fee of 1,000 coins) |
| Most gas for all the calls of a block | 1,000,000 |
| Fee of a deployment | 1 coin per 100 bytes of the transaction, rounded up |

- The whole fee goes to the miner, whether the call fails or needs less gas than it bought. Ethereum
  gives the rest back; here it stays simple.
- A call that runs out of gas fails like any other: it changes nothing and the fee is lost. Try it with a
  `dry_run` first, which tells you the gas it uses. Then allow some more, because the state of the
  contract may change before your call is in a block.
- Every node has to keep what a contract stores. That is why `SSTORE` is so expensive.

## Limits

They keep a contract from filling the memory of the nodes. A deployment that is too large is refused, and
a call that goes beyond a limit fails.

| | |
| --- | --- |
| Instructions in a contract | 1,024 |
| Bytes in the deployment transaction | 16,384 |
| Values on the stack | 256 |
| Characters in a text | 256 |
| Keys in the storage | 1,024 |
| Events in a call | 64 |
| Arguments of a call | 16 |
| Characters in the name of a contract | 40 |

## Before you trust it with coins

Nobody can repair a contract that is on the chain, not even its author. Ask these questions first:
forgetting them has cost people real money on real networks.

- **Can the coins always leave?** Think of every state the contract can be in. Methods that do not expect
  coins must refuse them. Coins that are attached to a *deployment* get in without running any code, so
  deploy with amount 0 unless the contract has a use for them.
- **Who can call each method?** Compare `CALLER` with `CREATOR`, or with an address in the storage. An
  `init` without that check belongs to whoever calls it first.
- **What if it is called twice?** Even twice in the same block. Write down that the coins are gone, and
  only then pay.
- **What if somebody is faster?** Transactions are public before they are in a block, and miners choose the
  order. Usually, whoever pays a higher fee goes first.
- **Does it count people?** It can only count addresses, and everybody can have thousands.
- **Does it need a secret or luck?** Everybody can read the code, the storage and the arguments of every
  call. The block does not help either: its producer chooses the timestamp, within limits.
- **Can the storage fill up?** If strangers can add keys, somebody can use up all of them. The methods that
  give coins back must still work then. For the same reason, do not write loops over what strangers add:
  one day they need more gas than a call can have.
- **Is the block of the deployment final?** Wait for some confirmations before you send coins to a new
  contract. Its address depends on who deployed it and when, not on the code, so after a
  reorganisation there could be another program at the same address.

If you want to use somebody else's contract, read its code. The chain stores no comments, but
`disassemble(chain.contract(address).code)`, from `blockchain_demo.contracts.assembler`, turns it back
into source.

## The examples

They are in `src/blockchain_demo/contracts/examples/`, commented line by line, and in the dictionary
`EXAMPLES` of `blockchain_demo.contracts.library`, ready to deploy. Read them in this order:

| Example | What it does | What it teaches |
| --- | --- | --- |
| `counter` | A number that anybody can increase | Methods, storage, events |
| `token` | A currency of its own | One storage key per person, an owner, checked sums |
| `crowdfund` | All or nothing fundraising | Holding coins, deadlines, paying out exactly once |
| `escrow` | Buying from a stranger | Several people with different rights |
| `name_registry` | Names for addresses | Giving change, keys that strangers choose |
| `voting` | One address, one vote | Loops, and why an address is not a person |
