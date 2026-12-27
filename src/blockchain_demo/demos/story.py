"""What the demonstrations have in common: the people and a clock of their own.

The ledger only knows addresses. Names are kept here, on this computer, exactly like
the contacts of a phone.
"""

from __future__ import annotations

from blockchain_demo.config import DEFAULT_GENESIS_TIMESTAMP
from blockchain_demo.demos.console import short_address, table
from blockchain_demo.wallet import Wallet


class People:
    """The wallets of a story, by name.

    Their keys are made from the names, so everybody can compute them. That is what
    makes a demonstration repeatable, and why these wallets must never hold anything
    of value.
    """

    def __init__(self, *names: str) -> None:
        self._wallets = {name: Wallet.from_demo_name(name) for name in names}
        self._names = {wallet.address: name for name, wallet in self._wallets.items()}

    def __getitem__(self, name: str) -> Wallet:
        """Return the wallet of somebody."""
        return self._wallets[name]

    @property
    def names(self) -> list[str]:
        """Everybody, in the order of appearance."""
        return list(self._wallets)

    def add_address(self, name: str, address: str) -> None:
        """Give a name to an address without a wallet, such as a contract."""
        self._names[address] = name

    def name(self, address: str | None) -> str:
        """Return the name of an address."""
        return self._names.get(address or "", address or "nobody")

    def label(self, name: str) -> str:
        """Return the name with its address, such as ``Alice (BJr8Cd…WshwD)``."""
        return f"{name} ({short_address(self._wallets[name].address)})"

    def with_names(self, text: str) -> str:
        """Replace the known addresses in a text, such as an error message."""
        for address, name in self._names.items():
            text = text.replace(address, name)
        return text

    def show_coins(self, columns: dict[str, dict[str, int]]) -> None:
        """Print a table with one row per person and one column per set of amounts."""
        table(
            ["name", "address", *columns],
            [
                [name, short_address(self._wallets[name].address)]
                + [amounts[name] for amounts in columns.values()]
                for name in self._wallets
            ],
            right=range(2, 2 + len(columns)),
        )


class SimulatedClock:
    """A clock that only moves when it is told to.

    The timestamp is part of every hash. With the clock of the computer, each run
    would give other hashes, and nobody could compare two of them.
    """

    def __init__(self, start: int = DEFAULT_GENESIS_TIMESTAMP) -> None:
        self._now = start

    def __call__(self) -> int:
        """Return the simulated time in milliseconds."""
        return self._now

    def advance(self, seconds: float) -> None:
        """Let some time pass."""
        self._now += round(seconds * 1000)
