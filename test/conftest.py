"""Fixtures shared by the tests: known people, a quick chain and a clock that obeys."""

import pytest

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import DEFAULT_GENESIS_TIMESTAMP, ChainConfig, ConsensusType
from blockchain_demo.wallet import Wallet


class FakeClock:
    """A clock in milliseconds that only moves when it is told to.

    Give it to ``Blockchain(config, clock=clock)``.
    """

    def __init__(self, now=DEFAULT_GENESIS_TIMESTAMP + 1_000):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, milliseconds):
        self.now += milliseconds
        return self.now


@pytest.fixture(scope="session")
def alice():
    return Wallet.from_demo_name("alice")


@pytest.fixture(scope="session")
def bob():
    return Wallet.from_demo_name("bob")


@pytest.fixture(scope="session")
def charlie():
    return Wallet.from_demo_name("charlie")


@pytest.fixture(scope="session")
def config(alice, bob, charlie):
    """Proof of Work with 16 expected hashes per block, and 1,000 coins for each person."""
    return ChainConfig(
        name="test",
        leading_zeros=1,
        allocations={person.address: 1_000 for person in (alice, bob, charlie)},
    )


@pytest.fixture(scope="session")
def pos_config(alice, bob, charlie):
    """Proof of Stake with slots of 5 seconds. Alice, Bob and Charlie stake 60, 30 and 10."""
    return ChainConfig(
        name="test-pos",
        consensus=ConsensusType.PROOF_OF_STAKE,
        target_block_time=5_000,
        allocations={person.address: 1_000 for person in (alice, bob, charlie)},
        stakes={alice.address: 60, bob.address: 30, charlie.address: 10},
    )


@pytest.fixture
def clock():
    """One second after the genesis block."""
    return FakeClock()


@pytest.fixture
def chain(config, clock):
    """An empty Proof of Work chain that lives in memory."""
    return Blockchain(config, clock=clock)


@pytest.fixture
def pos_chain(pos_config, clock):
    """An empty Proof of Stake chain that lives in memory."""
    return Blockchain(pos_config, clock=clock)
