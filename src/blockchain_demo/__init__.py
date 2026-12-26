"""An educational blockchain that only needs the Python standard library.

The names below are enough to play with it in a Python shell::

    >>> from blockchain_demo import Blockchain, ChainConfig, Wallet
    >>> alice, bob = Wallet.create(), Wallet.create()
    >>> chain = Blockchain(ChainConfig(allocations={alice.address: 100}))
    >>> chain.add_transaction(alice.transfer(chain, bob.address, 30))
    True
    >>> block = chain.mine_block(bob.address)
    >>> chain.balance_of(alice.address), chain.balance_of(bob.address)
    (70, 80)
    >>> chain.is_chain_valid()
    True
"""

from blockchain_demo.block import Block, BlockHeader
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig, ConsensusType
from blockchain_demo.errors import BlockchainError
from blockchain_demo.transaction import Transaction, TransactionType
from blockchain_demo.wallet import Wallet

__version__ = "1.0.0"

__all__ = [
    "Block",
    "BlockHeader",
    "Blockchain",
    "BlockchainError",
    "ChainConfig",
    "ConsensusType",
    "Transaction",
    "TransactionType",
    "Wallet",
    "__version__",
]
