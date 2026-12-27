"""Turning a form filled in by a person into a signed transaction.

Only the playground does this, because only the playground holds wallets. A real node
never sees a private key: it receives transactions that are already signed.

In a form, the name of a wallet can stand for its address. In the arguments of a
contract call, which can also be plain texts, the name is written as ``@bob``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.contracts.assembler import parse
from blockchain_demo.contracts.library import EXAMPLES, ParameterType
from blockchain_demo.contracts.vm import Code
from blockchain_demo.crypto import is_valid_address
from blockchain_demo.errors import SerializationError
from blockchain_demo.network.checks import RequestError, read_fields
from blockchain_demo.network.contract_api import example_of
from blockchain_demo.transaction import MAX_CONTRACT_NAME, MAX_MEMO, Transaction, TransactionType
from blockchain_demo.utils import require_int, require_str
from blockchain_demo.wallet import DEFAULT_CALL_FEE, Wallet

MAX_SOURCE = 100_000

_COMMON = {"fee", "sequence", "node"}
# Required and optional fields of each type, next to "wallet" and "type".
_FIELDS: dict[str, tuple[set[str], set[str]]] = {
    TransactionType.TRANSFER: ({"recipient", "amount"}, {"memo"}),
    TransactionType.DEPLOY: (set(), {"example", "source", "name", "amount"}),
    TransactionType.CALL: ({"contract"}, {"args", "amount"}),
    TransactionType.STAKE: ({"amount"}, set()),
    TransactionType.UNSTAKE: ({"amount"}, set()),
}


def build_transaction(
    form: object, wallets: Mapping[str, Wallet], chain: Blockchain
) -> Transaction:
    """Build and sign the transaction that a form describes.

    Whether it makes sense, for instance whether there are enough coins, is for the node
    to say when it receives the transaction. That is more instructive.

    Args:
        form: Document with ``wallet``, ``type`` and the fields of that type.
        wallets: The known wallets by name.
        chain: Chain for which the transaction is meant.

    Raises:
        SerializationError: If a field is missing, unexpected or mistyped.
        RequestError: If a name is unknown.
        AssemblerError: If the source code of a contract has a mistake.
    """
    kind = form.get("type") if isinstance(form, dict) else None
    if not isinstance(kind, str) or kind not in _FIELDS:
        raise SerializationError(f"type must be one of {', '.join(_FIELDS)}")
    required, optional = _FIELDS[kind]
    fields = read_fields(form, {"wallet", "type"} | required, optional | _COMMON)
    wallet = find_wallet(fields["wallet"], wallets)
    amount = require_int(fields.get("amount", 0), "amount")
    fee = require_int(fields["fee"], "fee") if "fee" in fields else None
    sequence = require_int(fields["sequence"], "sequence") if "sequence" in fields else None
    match kind:
        case TransactionType.TRANSFER:
            return wallet.transfer(
                chain,
                resolve_address(fields["recipient"], wallets),
                amount,
                fee=fee or 0,
                memo=require_str(fields.get("memo", ""), "memo", MAX_MEMO),
                sequence=sequence,
            )
        case TransactionType.DEPLOY:
            name, code = _program(fields)
            return wallet.deploy(chain, name, code, fee=fee, amount=amount, sequence=sequence)
        case TransactionType.CALL:
            contract = require_str(fields["contract"], "contract", 64)
            return wallet.call(
                chain,
                contract,
                *_resolve_args(fields.get("args", []), contract, wallets, chain),
                fee=DEFAULT_CALL_FEE if fee is None else fee,
                amount=amount,
                sequence=sequence,
            )
        case TransactionType.STAKE:
            return wallet.stake(chain, amount, fee=fee or 0, sequence=sequence)
        case _:
            return wallet.unstake(chain, amount, fee=fee or 0, sequence=sequence)


def find_wallet(name: object, wallets: Mapping[str, Wallet]) -> Wallet:
    """Return the wallet with a name, or with an address.

    Raises:
        RequestError: If there is none.
    """
    text = require_str(name, "wallet", 64).removeprefix("@")
    if text.lower() in wallets:
        return wallets[text.lower()]
    for wallet in list(wallets.values()):
        if wallet.address == text:
            return wallet
    raise RequestError(422, "unknown_wallet", f"there is no wallet called {text!r}")


def resolve_address(text: object, wallets: Mapping[str, Wallet]) -> str:
    """Return the address that a name stands for. An address stands for itself.

    Raises:
        RequestError: If it is neither.
    """
    name = require_str(text, "address", 64)
    if is_valid_address(name):
        return name
    wallet = wallets.get(name.removeprefix("@").lower())
    if wallet is None:
        raise RequestError(
            422,
            "unknown_address",
            f"{name!r} is neither the name of a wallet nor a valid address",
        )
    return wallet.address


def _program(fields: Mapping[str, Any]) -> tuple[str, Code]:
    """Return the name and the code of the contract to deploy."""
    if ("example" in fields) == ("source" in fields):
        raise SerializationError("a deployment needs either example or source")
    if "example" in fields:
        key = require_str(fields["example"], "example", 64)
        if key not in EXAMPLES:
            raise RequestError(422, "unknown_example", f"there is no example called {key!r}")
        name, code = key, EXAMPLES[key].code
    else:
        name, code = parse_source(fields["source"])
    if "name" in fields:
        name = require_str(fields["name"], "name", MAX_CONTRACT_NAME)
    return name or "unnamed", code


def parse_source(source: object) -> tuple[str, Code]:
    """Assemble source code typed by a person."""
    assembled = parse(require_str(source, "source", MAX_SOURCE))
    return assembled.name, assembled.code


def _resolve_args(
    args: object, contract: str, wallets: Mapping[str, Wallet], chain: Blockchain
) -> list[Any]:
    """Replace names of wallets by addresses in the arguments of a call.

    For a contract of the library it is known which parameters are addresses, and only
    those are touched. For any other contract, everything that starts with ``@`` is.
    """
    if not isinstance(args, list):
        raise SerializationError("args must be a list")
    texts = _text_positions(args, contract, chain)
    return [
        resolve_address(arg, wallets)
        if isinstance(arg, str) and arg.startswith("@") and position not in texts
        else arg
        for position, arg in enumerate(args)
    ]


def _text_positions(args: list[Any], contract: str, chain: Blockchain) -> set[int]:
    known = next((item for item in chain.contracts() if item.address == contract), None)
    example = None if known is None else example_of(known)
    for method in () if example is None else example.methods:
        if args[:1] == [method.name]:
            return {
                position
                for position, parameter in enumerate(method.params, start=1)
                if parameter.type is not ParameterType.ADDRESS
            }
    return set()
