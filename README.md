# Python Blockchain Demo

A small blockchain to look into. It has signed payments, mining, forks, a peer-to-peer network,
Proof of Stake and smart contracts, and it is written to be read: plain Python, with nothing to
install.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/chain-dark.png">
  <img alt="The web interface. Four blocks in a row, joined by a ribbon whose colours come from their hashes." src="docs/images/chain-light.png">
</picture>

## Start here

You need Python 3.11 or newer.

```bash
git clone https://github.com/jlopezestrada/python-blockchain-demo.git
cd python-blockchain-demo

python main.py           # three payments, two blocks, and what they mean
python main.py tamper    # edit a payment of the past and see what gives you away
python main.py web       # three nodes and a web page to play with them
```

On macOS and Linux the command is often `python3`, and on Windows it can be `py`.

The first command ends like this. Run it again and every hash is the same, because every hash
follows from the data:

```text
BLOCK 2
Hash:          0000f54a7f87460bbb64151dcada66831decfea0d0c9929c6fcdb1d7896b660d
Previous Hash: 00005286e7ac7a834fb8df4d5f0da0d08cad5f807e302c6bd2074546c1fc4024
Nonce:         11931
Transactions:  2
  -> Miner earned 51 units (50 new, 1 in fees)
  -> Charlie paid Alice 10 units
```

## What you can find out

- **Why a payment cannot be edited unnoticed.** The tamper lab lets you play the attacker. You repair
  one check after another until only the signature of somebody else is in your way.
- **Why shops wait for confirmations.** Cut the line of one node, spend the same coins on both sides,
  and see one of the payments disappear when the line comes back.
- **What mining is.** Watch the miner guess, and feel what one more zero costs.
- **What replaces mining in Proof of Stake**, and what this simple version leaves out.
- **What a smart contract is.** Deploy one, call it, and go through its instructions one at a time.

## Commands

| Command | What it does |
| --- | --- |
| `python main.py` | The basic demo. `--difficulty N` sets the zeros, `--verbose` shows the search |
| `python main.py tamper` | An attack on the ledger in five steps |
| `python main.py network` | Three nodes, a cut line and a double spend |
| `python main.py stake` | Blocks without miners |
| `python main.py contract` | A crowdfunding campaign as a smart contract |
| `python main.py web` | The web interface. Try `--block-time 5` or `--consensus pos` |
| `python main.py benchmark` | How fast this computer mines and signs |
| `python main.py node` | One real node, to build a network with others |
| `python main.py wallet`, `send`, `balance` | Your own keys, protected by a passphrase, and payments with them |
| `python main.py validate FILE` | Audit the chain file of a node |

Every command explains its options, for example with `python main.py web --help`.

## A network of your own

Create two wallets. Then start each node in a terminal of its own, on one computer or on several:

```bash
python main.py wallet new ana
python main.py wallet new berta

python main.py node --port 8001 --mine ana --block-time 5 --data-dir data
python main.py node --port 8002 --peer http://127.0.0.1:8001
```

The second node copies the rules and the blocks of the first one. Now Ana can pay through either:

```bash
python main.py send ana berta 30 --fee 1 --node http://127.0.0.1:8002
python main.py balance berta --node http://127.0.0.1:8001
```

With Docker, `docker compose up` starts three nodes in three containers, two of which mine. For the
web interface in a container:

```bash
docker build -t blockchain-demo .
docker run --rm -p 127.0.0.1:8000:8000 blockchain-demo
```

## In your own code

```python
from blockchain_demo import Blockchain, ChainConfig, Wallet

alice, bob, miner = Wallet.create(), Wallet.create(), Wallet.create()
chain = Blockchain(ChainConfig(allocations={alice.address: 100}))

chain.add_transaction(alice.transfer(chain, bob.address, 30, fee=1))
chain.mine_block(miner.address)

print(chain.balance_of(alice.address))  # 69
print(chain.balance_of(miner.address))  # 51: a reward of 50 and the fee
print(chain.is_chain_valid())  # True
```

For this, install the package with `python -m pip install .` or start Python in the `src` directory.

## Reading the code

Begin with [`examples/tiny_chain.py`](examples/tiny_chain.py): a whole blockchain in less than 80
lines. The rest of the project is the answer to what that one lacks. This is a good order:

| File in `src/blockchain_demo/` | What it is about |
| --- | --- |
| `merkle.py` | One hash for many transactions, and short proofs |
| `crypto.py` | Signatures and addresses, down to the curve |
| `transaction.py` | What a payment says and what is signed |
| `block.py` | The header, and why hashing it is enough |
| `state.py` | Who has what after each transaction |
| `mining.py`, `consensus.py` | Who may add the next block, by work or by stake |
| `validation.py` | All the rules in one place |
| `mempool.py`, `blockchain.py` | The waiting room, and the choice between branches |
| `contracts/` | The machine that runs contracts, and six examples |
| `network/` | Nodes that talk over HTTP |

The [guide](docs/guide.md) is a course in nine chapters, with exercises. The
[protocol](docs/protocol.md) says exactly what is hashed and signed, the
[contract language](docs/contracts.md) has every instruction, and the [API](docs/api.md) has every
route of a node.

## What this is not

It is for learning. Do not put anything of value in it.

- The signatures are correct, but written for clarity. The time that they take depends
  on the key, which is a way to steal it.
- "Immutable" is a slogan. This ledger is tamper-evident, and expensive to rewrite.
- The nodes talk without encryption, and nothing protects a node whose peers all belong to an attacker.
- A node keeps the whole chain in memory.
- Validators who cheat are not punished.

The end of the [guide](docs/guide.md#how-real-networks-differ) compares it with Bitcoin and Ethereum.

## Development

```bash
python -m venv .venv
source .venv/bin/activate      # on Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"

python -m pytest --cov         # tests, with coverage
ruff check . && ruff format --check .
mypy
```

The program itself only uses the standard library, and it should stay that way. The tests need the
tools above, and compare the signatures with those of the `cryptography` package.

The workflow in [`.github/workflows/checks.yml`](.github/workflows/checks.yml) runs the same checks on
Linux, macOS and Windows. It never runs by itself: you start it from the "Actions" tab.

Ideas for the next steps: punish validators who sign two blocks for one slot, light nodes that only
keep the headers, transactions with several signatures, and a compact binary format.

## License

[MIT](LICENSE)
