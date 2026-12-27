"""Commands for the owner of some coins: ``wallet``, ``send`` and ``balance``.

The private key stays in this process. A node only sees the signed transaction.
"""

from __future__ import annotations

import argparse
import getpass
import os

from blockchain_demo.crypto import is_valid_address
from blockchain_demo.demos.console import plural, program_name, table
from blockchain_demo.errors import WalletError
from blockchain_demo.network.client import NodeClient
from blockchain_demo.wallet import Keystore, Wallet

PASSPHRASE_VARIABLE = "BLOCKCHAIN_DEMO_PASSPHRASE"  # noqa: S105 - a name, not a secret


def run_wallet_new(arguments: argparse.Namespace) -> int:
    """Create a wallet with a random key and store it encrypted."""
    keystore, name = Keystore(arguments.wallet_dir), str(arguments.name)
    if _exists(keystore, name):  # better said before asking for a passphrase
        raise WalletError(f"there is already a wallet called {name!r}")
    stored = keystore.save(name, Wallet.create(), _new_passphrase(name))
    print(f"Created the wallet {name!r}.\n")
    table([], [("address", stored.address), ("stored in", keystore.directory)])
    print(
        "\nGive the address to whoever wants to pay you. Keep the file and the passphrase: without"
        "\nthem nobody can move the coins of this address, and nobody can help you."
    )
    return 0


def run_wallet_list(arguments: argparse.Namespace) -> int:
    """List the stored wallets. It needs no passphrase."""
    wallets = Keystore(arguments.wallet_dir).list()
    if wallets:
        table(["name", "address"], [(wallet.name, wallet.address) for wallet in wallets])
    else:
        print(f"There are no wallets in {arguments.wallet_dir}.")
        print(f"Create one with: {program_name()} wallet new alice")
    return 0


def run_wallet_show(arguments: argparse.Namespace) -> int:
    """Show the address of one wallet."""
    address = Keystore(arguments.wallet_dir).address_of(arguments.name)
    table([], [("name", arguments.name), ("address", address)])
    return 0


def run_send(arguments: argparse.Namespace) -> int:
    """Sign a payment here and hand it to a node."""
    keystore = Keystore(arguments.wallet_dir)
    recipient = resolve_address(keystore, arguments.recipient)
    wallet = open_wallet(keystore, arguments.sender)
    node = NodeClient(arguments.node)
    transaction = wallet.transfer(
        node, recipient, arguments.amount, fee=arguments.fee, memo=arguments.memo
    )
    node.submit_transaction(transaction)
    print(f"Sent {plural(transaction.amount, 'coin')} with a fee of {transaction.fee}.\n")
    table(
        [],
        [
            ("from", f"{arguments.sender}, {wallet.address}"),
            ("to", recipient),
            ("transaction", transaction.hash),
        ],
    )
    print("\nThe payment waits at the node until a block includes it. Only then it counts.")
    return 0


def run_balance(arguments: argparse.Namespace) -> int:
    """Ask a node for the coins of an address."""
    address = resolve_address(Keystore(arguments.wallet_dir), arguments.who)
    account = NodeClient(arguments.node).account(address)
    rows = [("address", address), ("balance", plural(account["balance"], "coin"))]
    if account["stake"]:
        rows.append(("staked", plural(account["stake"], "coin")))
    rows.append(("sent", plural(account["sequence"], "transaction")))
    table([], rows)
    return 0


def resolve_address(keystore: Keystore, who: str) -> str:
    """Return an address given as such, or as the name of a stored wallet.

    Raises:
        WalletError: If it is neither.
    """
    if is_valid_address(who):
        return who
    if len(who) > 32 or who != who.lower():
        # Names are short and in lower case, so this was meant to be an address.
        raise WalletError(f"{who!r} is not an address: a character is wrong or missing")
    return keystore.address_of(who)


def open_wallet(keystore: Keystore, name: str) -> Wallet:
    """Decrypt a stored wallet with a passphrase from the user or the environment."""
    keystore.address_of(name)  # fail before asking when there is no such wallet
    passphrase = os.environ.get(PASSPHRASE_VARIABLE)
    if passphrase is None:
        passphrase = getpass.getpass(f"Passphrase of the wallet {name!r}: ")
    return keystore.load(name, passphrase)


def _exists(keystore: Keystore, name: str) -> bool:
    try:
        keystore.address_of(name)
    except WalletError:
        return False
    return True


def _new_passphrase(name: str) -> str:
    passphrase = os.environ.get(PASSPHRASE_VARIABLE)
    if passphrase is None:
        passphrase = getpass.getpass(f"New passphrase for the wallet {name!r}: ")
        if passphrase != getpass.getpass("The same again: "):
            raise WalletError("the two passphrases are different")
    if not passphrase:
        raise WalletError("the passphrase cannot be empty")
    return passphrase
