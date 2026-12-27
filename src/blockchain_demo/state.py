"""The state: who owns what after a given block.

The chain stores history; the state is what that history adds up to. This project
uses accounts, like Ethereum, instead of Bitcoin's unspent outputs, because an
account with a balance is easier to reason about and is what contracts need.

The state is never transmitted. Every node derives it by executing the blocks,
and the ``state_root`` in each header proves that all of them got the same result.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from blockchain_demo.contracts.vm import (
    MAX_GAS,
    Code,
    ExecutionContext,
    ExecutionResult,
    Trace,
    Value,
    code_to_json,
    execute,
)
from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import ContractError, InvalidTransactionError
from blockchain_demo.merkle import merkle_root
from blockchain_demo.transaction import GAS_PER_BYTE, Transaction, TransactionType
from blockchain_demo.utils import MAX_INT, hash_object


@dataclass(frozen=True, slots=True)
class Account:
    """What the ledger knows about one address.

    Attributes:
        balance: Coins that can be spent.
        sequence: Number of transactions sent so far.
        stake: Coins locked as a Proof of Stake validator.
    """

    balance: int = 0
    sequence: int = 0
    stake: int = 0


@dataclass(frozen=True, slots=True)
class Contract:
    """A deployed smart contract. Its coins are in the account of its address."""

    address: str
    creator: str
    name: str
    code: Code
    storage: Mapping[str, Value]


@dataclass(frozen=True, slots=True, kw_only=True)
class BlockContext:
    """What a transaction can know about the block that contains it."""

    height: int
    timestamp: int
    staking: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Receipt:
    """Outcome of a transaction that was included in a block.

    A transaction can be valid and still fail: a contract may refuse the call.
    The fee is paid all the same, because the network did the work.
    """

    transaction: str
    success: bool = True
    gas_used: int = 0
    return_value: Value | None = None
    events: tuple[tuple[str, Value], ...] = ()
    error: str | None = None
    contract: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the receipt."""
        return {
            "transaction": self.transaction,
            "success": self.success,
            "gas_used": self.gas_used,
            "return_value": self.return_value,
            "events": [{"name": name, "value": value} for name, value in self.events],
            "error": self.error,
            "contract": self.contract,
        }


_EMPTY_ACCOUNT = Account()


class State:
    """Accounts and contracts at one point of the chain.

    Copies are cheap: the records are immutable, so a copy only duplicates the
    dictionaries that point to them.
    """

    __slots__ = ("_accounts", "_contracts", "_leaves")

    def __init__(self) -> None:
        self._accounts: dict[str, Account] = {}
        self._contracts: dict[str, Contract] = {}
        # Hash of each record, so that only the changed ones are hashed again.
        self._leaves: dict[str, str] = {}

    @classmethod
    def genesis(cls, allocations: Mapping[str, int], stakes: Mapping[str, int]) -> State:
        """Build the state in which a chain starts."""
        state = cls()
        for address in allocations.keys() | stakes.keys():
            state._set_account(
                address,
                Account(balance=allocations.get(address, 0), stake=stakes.get(address, 0)),
            )
        return state

    def copy(self) -> State:
        """Return an independent copy."""
        clone = State()
        clone._accounts = self._accounts.copy()
        clone._contracts = self._contracts.copy()
        clone._leaves = self._leaves.copy()
        return clone

    def replace_with(self, other: State) -> None:
        """Take over the content of another state, which must not be used afterwards."""
        self._accounts = other._accounts
        self._contracts = other._contracts
        self._leaves = other._leaves

    def account(self, address: str) -> Account:
        """Return an account. Unknown addresses are simply empty accounts."""
        return self._accounts.get(address, _EMPTY_ACCOUNT)

    def accounts(self) -> Iterator[tuple[str, Account]]:
        """Iterate over every address with a record, contracts included."""
        return iter(self._accounts.items())

    def contract(self, address: str) -> Contract:
        """Return a deployed contract.

        Raises:
            ContractError: If there is no contract at that address.
        """
        try:
            return self._contracts[address]
        except KeyError:
            raise ContractError(f"there is no contract at {address}") from None

    def contracts(self) -> Iterable[Contract]:
        """Return every deployed contract."""
        return self._contracts.values()

    def validators(self) -> list[tuple[str, int]]:
        """Return the addresses that have a stake, with it, in a fixed order."""
        return sorted(
            (address, account.stake) for address, account in self._accounts.items() if account.stake
        )

    @property
    def total_supply(self) -> int:
        """Every coin that exists, spendable or staked."""
        return sum(account.balance + account.stake for account in self._accounts.values())

    def root(self) -> str:
        """Return the Merkle root that commits to the whole state."""
        return merkle_root([self._leaves[key] for key in sorted(self._leaves)])

    # -- transitions -------------------------------------------------------------------

    def apply(self, transaction: Transaction, context: BlockContext) -> Receipt:
        """Execute a transaction, which must already have passed ``check()``.

        Either every effect of the transaction is applied or none is.

        Raises:
            InvalidTransactionError: If the transaction cannot be part of a block
                at this point. The state is unchanged.
        """
        if transaction.sender is None:
            raise InvalidTransactionError("a block reward cannot be sent as a transaction")
        account = self.account(transaction.sender)
        self._check_affordable(transaction, account, context)
        charged = replace(
            account, balance=account.balance - transaction.fee, sequence=account.sequence + 1
        )
        match transaction.type:
            case TransactionType.TRANSFER:
                return self._transfer(transaction, charged)
            case TransactionType.STAKE | TransactionType.UNSTAKE:
                return self._move_stake(transaction, charged)
            case TransactionType.DEPLOY:
                return self._deploy(transaction, charged)
            case _:
                return self._call(transaction, charged, context)

    def credit(self, address: str, amount: int) -> None:
        """Add coins to an account.

        Raises:
            InvalidTransactionError: If the balance would leave the valid range.
        """
        account = self.account(address)
        if account.balance + amount > MAX_INT:
            raise InvalidTransactionError(f"the balance of {address} would overflow")
        self._set_account(address, replace(account, balance=account.balance + amount))

    def _check_affordable(
        self, transaction: Transaction, account: Account, context: BlockContext
    ) -> None:
        if transaction.sequence != account.sequence:
            raise InvalidTransactionError(
                f"expected sequence {account.sequence} for this sender, got {transaction.sequence}"
            )
        if transaction.cost > account.balance:
            raise InvalidTransactionError(
                f"the sender has {account.balance} coins but needs {transaction.cost}"
            )
        if transaction.fee < transaction.minimum_fee:
            raise InvalidTransactionError(
                f"this {transaction.type} needs a fee of at least {transaction.minimum_fee}"
            )
        if transaction.type in (TransactionType.STAKE, TransactionType.UNSTAKE):
            if not context.staking:
                raise InvalidTransactionError("staking needs a Proof of Stake chain")
            if transaction.type is TransactionType.UNSTAKE:
                self._check_unstake(transaction, account)
        if transaction.type is TransactionType.CALL:
            try:
                self.contract(str(transaction.recipient))
            except ContractError as error:
                raise InvalidTransactionError(str(error)) from error

    def _check_unstake(self, transaction: Transaction, account: Account) -> None:
        if transaction.amount > account.stake:
            raise InvalidTransactionError(
                f"the sender has {account.stake} coins staked, not {transaction.amount}"
            )
        if transaction.amount == sum(stake for _, stake in self.validators()):
            raise InvalidTransactionError("the last validator cannot leave, the chain would stop")

    def _transfer(self, transaction: Transaction, charged: Account) -> Receipt:
        sender, recipient = str(transaction.sender), str(transaction.recipient)
        if recipient != sender:  # paying yourself only costs the fee
            self.credit(recipient, transaction.amount)  # first, because it can fail
            charged = replace(charged, balance=charged.balance - transaction.amount)
        self._set_account(sender, charged)
        return Receipt(transaction=transaction.hash)

    def _move_stake(self, transaction: Transaction, charged: Account) -> Receipt:
        amount = transaction.amount
        if transaction.type is TransactionType.UNSTAKE:
            amount = -amount
        self._set_account(
            str(transaction.sender),
            replace(charged, balance=charged.balance - amount, stake=charged.stake + amount),
        )
        return Receipt(transaction=transaction.hash)

    def _deploy(self, transaction: Transaction, charged: Account) -> Receipt:
        sender = str(transaction.sender)
        address = contract_address(sender, transaction.sequence)
        self._set_account(sender, replace(charged, balance=charged.balance - transaction.amount))
        self.credit(address, transaction.amount)
        self._set_contract(
            Contract(
                address=address,
                creator=sender,
                name=transaction.data["name"],
                code=transaction.code,
                storage={},
            )
        )
        return Receipt(
            transaction=transaction.hash,
            gas_used=transaction.size * GAS_PER_BYTE,
            contract=address,
        )

    def _call(self, transaction: Transaction, charged: Account, context: BlockContext) -> Receipt:
        sender, target = str(transaction.sender), str(transaction.recipient)
        # Work on a copy: if the contract fails, the copy is simply dropped.
        trial = self.copy()
        trial._set_account(sender, replace(charged, balance=charged.balance - transaction.amount))
        trial.credit(target, transaction.amount)
        result = trial._run(
            target,
            caller=sender,
            value=transaction.amount,
            args=transaction.args,
            gas_limit=transaction.gas_limit,
            context=context,
        )
        if result.success:
            trial._settle(target, result)
            self.replace_with(trial)
        else:
            self._set_account(sender, charged)
        return Receipt(
            transaction=transaction.hash,
            success=result.success,
            gas_used=result.gas_used,
            return_value=result.return_value,
            events=result.events,
            error=result.error,
            contract=target,
        )

    def dry_run(
        self,
        address: str,
        args: tuple[Value, ...],
        *,
        caller: str,
        amount: int = 0,
        context: BlockContext,
        trace: Trace | None = None,
    ) -> ExecutionResult:
        """Run a contract without a transaction and without keeping its effects.

        Reading a contract is free because only the node that is asked does it.

        Raises:
            ContractError: If there is no contract at that address.
            InvalidTransactionError: If the caller does not have ``amount`` coins.
        """
        trial = self.copy()
        account = trial.account(caller)
        if amount > account.balance:
            raise InvalidTransactionError(f"the caller only has {account.balance} coins")
        trial._set_account(caller, replace(account, balance=account.balance - amount))
        trial.credit(address, amount)
        return trial._run(
            address,
            caller=caller,
            value=amount,
            args=args,
            gas_limit=MAX_GAS,
            context=context,
            trace=trace,
        )

    def _run(
        self,
        address: str,
        *,
        caller: str,
        value: int,
        args: tuple[Value, ...],
        gas_limit: int,
        context: BlockContext,
        trace: Trace | None = None,
    ) -> ExecutionResult:
        contract = self.contract(address)
        return execute(
            contract.code,
            contract.storage,
            ExecutionContext(
                contract=address,
                creator=contract.creator,
                caller=caller,
                value=value,
                args=args,
                height=context.height,
                timestamp=context.timestamp,
                gas_limit=gas_limit,
                balance_of=lambda account: self.account(account).balance,
            ),
            trace,
        )

    def _settle(self, address: str, result: ExecutionResult) -> None:
        for recipient, amount in result.transfers:
            account = self.account(address)
            self._set_account(address, replace(account, balance=account.balance - amount))
            self.credit(recipient, amount)
        self._set_contract(replace(self.contract(address), storage=result.storage))

    def _set_account(self, address: str, account: Account) -> None:
        if account == _EMPTY_ACCOUNT:
            # "Unknown" and "empty" are the same thing, so they need the same root.
            self._accounts.pop(address, None)
            self._leaves.pop(f"account:{address}", None)
            return
        self._accounts[address] = account
        self._leaves[f"account:{address}"] = hash_object(
            ["account", address, account.balance, account.sequence, account.stake]
        )

    def _set_contract(self, contract: Contract) -> None:
        self._contracts[contract.address] = contract
        self._leaves[f"contract:{contract.address}"] = hash_object(
            [
                "contract",
                contract.address,
                contract.creator,
                contract.name,
                code_to_json(contract.code),
                dict(contract.storage),
            ]
        )
