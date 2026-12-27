"""Attacking our own chain, to see why it resists.

"Immutable" does not mean that the data cannot be edited: it is just data on a
disk that the attacker owns. It means that every edit is either evident to
everybody or so expensive that it is not worth it. This module plays an attacker
who edits a past transaction and then covers the tracks, one layer at a time.
Each step repairs what the previous one broke and shows what is still wrong.

Nothing here touches the original blocks: every step works on a copy.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from blockchain_demo.block import Block, transactions_root
from blockchain_demo.errors import BlockchainError, InvalidTransactionError
from blockchain_demo.mining import search
from blockchain_demo.state import State
from blockchain_demo.transaction import Transaction
from blockchain_demo.validation import ValidationReport, Validator, create_genesis
from blockchain_demo.wallet import Wallet

MAX_FORGERY_WORK = 5_000_000
"""Hashes that the simulated attacker can afford. More would freeze the demo."""


class TamperError(BlockchainError):
    """The requested manipulation makes no sense."""


@dataclass(frozen=True, slots=True)
class TamperStep:
    """One attempt of the attacker and what an honest node sees.

    Attributes:
        title: What the attacker does.
        explanation: Why it is not enough, or what it would take.
        blocks: The forged chain after the step.
        report: Audit of that chain.
    """

    title: str
    explanation: str
    blocks: tuple[Block, ...]
    report: ValidationReport

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form of the step, without the blocks."""
        return {
            "title": self.title,
            "explanation": self.explanation,
            "report": self.report.to_dict(),
        }


def edit_transaction(
    blocks: Sequence[Block],
    height: int,
    position: int,
    *,
    amount: int | None = None,
    recipient: str | None = None,
) -> list[Block]:
    """Return a copy of a chain with one transaction edited, and nothing else.

    Raises:
        TamperError: If there is no such transaction or nothing would change.
    """
    if not 0 < height < len(blocks):
        raise TamperError(f"there is no block {height} to edit")
    block = blocks[height]
    if not 0 <= position < len(block.transactions):
        raise TamperError(f"block {height} has no transaction {position}")
    original = block.transactions[position]
    edited = replace(
        original,
        amount=original.amount if amount is None else amount,
        recipient=original.recipient if recipient is None else recipient,
    )
    if edited == original:
        raise TamperError("the edited transaction is the same as the original")
    return _replace_transaction(blocks, height, position, edited)


def walkthrough(
    validator: Validator,
    blocks: Sequence[Block],
    height: int,
    position: int,
    *,
    amount: int | None = None,
    recipient: str | None = None,
    signer: Wallet | None = None,
) -> list[TamperStep]:
    """Edit a past transaction and cover the tracks step by step.

    Args:
        validator: Rules of the chain.
        blocks: The honest chain.
        height: Block to attack.
        position: Transaction to edit.
        amount: New amount, or ``None`` to keep it.
        recipient: New recipient, or ``None`` to keep it.
        signer: Wallet of the sender, to show what happens when the attacker is
            the sender of the payment and can sign the edited version.

    Raises:
        TamperError: If the edit is not possible.
    """

    def step(title: str, explanation: str, forged: Sequence[Block]) -> TamperStep:
        return TamperStep(title, explanation, tuple(forged), validator.audit(forged))

    edited = edit_transaction(blocks, height, position, amount=amount, recipient=recipient)
    # The block reward is the only transaction that nobody signs.
    is_reward = blocks[height].transactions[position].is_coinbase
    steps = [
        step(
            "Edit the transaction",
            "The header of the block still commits to the original transactions, and "
            + (
                "the rules say how much a block may create and who gets it."
                if is_reward
                else "the signature of the sender was made for the original text."
            ),
            edited,
        ),
        step(
            "Recompute the Merkle root and the state root",
            "The header now matches its transactions, but a different header has a different"
            " hash. The seal of the block is broken, and any block after it points to a hash that"
            " no longer exists.",
            _recommit(validator, edited, height),
        ),
    ]
    if validator.config.is_proof_of_stake:
        return [
            *steps,
            step(
                "Try to seal the block again",
                "Only the validator whose turn it was can sign this block. Without that private"
                " key the attack ends here.",
                steps[-1].blocks,
            ),
        ]
    work = sum(block.difficulty for block in blocks[height:])
    if work > MAX_FORGERY_WORK:
        return [
            *steps,
            step(
                "Mine it again",
                f"Redoing this block and those after it takes about {work:,} hashes, more than this"
                " demonstration can spend. That is what proof of work is for.",
                steps[-1].blocks,
            ),
        ]
    steps.append(
        step(
            "Mine the block again",
            "The block has a valid proof of work again, and with it a new hash. Any block after it"
            " still points to the old one.",
            _remine(validator, edited, height, height + 1),
        )
    )
    everything = _remine(validator, edited, height, len(blocks))
    steps.append(
        step(
            "Mine every later block again",
            f"All the links and proofs are right, at the cost of about {work:,} hashes. "
            + (
                "The reward is still wrong, and no amount of computing power can fix it: every"
                " node works out by itself what it has to be."
                if is_reward
                else "The signature is still wrong, and no amount of computing power can fix it:"
                " that takes the private key of the sender."
            ),
            everything,
        )
    )
    if signer is not None and not is_reward:
        signed = step(
            "Sign the edited transaction with the key of the sender",
            "Every rule is met, because the sender is rewriting their own payment: a double"
            " spend. The network still ignores it unless this branch gathers more total work"
            " than the honest one, which keeps growing. That is why people wait for"
            " confirmations.",
            _remine(validator, _resign(edited, height, position, signer), height, len(blocks)),
        )
        if not signed.report.is_valid:
            signed = replace(
                signed,
                explanation="The signature is right, but the ledger no longer adds up: this payment"
                " or a later one cannot be made any more, for instance because it spends coins"
                " that its sender does not have. Not even the owner of a key can sign that away.",
            )
        steps.append(signed)
    return steps


def _replace_transaction(
    blocks: Sequence[Block], height: int, position: int, transaction: Transaction
) -> list[Block]:
    transactions = list(blocks[height].transactions)
    transactions[position] = transaction
    forged = list(blocks)
    forged[height] = Block(blocks[height].header, tuple(transactions))
    return forged


def _resign(blocks: Sequence[Block], height: int, position: int, signer: Wallet) -> list[Block]:
    edited = blocks[height].transactions[position]
    return _replace_transaction(blocks, height, position, signer.sign(edited))


def _recommit(validator: Validator, blocks: Sequence[Block], height: int) -> list[Block]:
    """Make the header of one block match its transactions."""
    forged = list(blocks)
    state = _state_before(validator, blocks, height)
    forged[height] = _commit(validator, forged[height], forged[height - 1], state)
    return forged


def _remine(validator: Validator, blocks: Sequence[Block], start: int, end: int) -> list[Block]:
    """Fix commitments, links and proofs of the blocks from ``start`` up to ``end``."""
    forged = list(blocks)
    state = _state_before(validator, blocks, start)
    for height in range(start, end):
        block = _commit(validator, forged[height], forged[height - 1], state)
        result = search(block.header.seal_hash, block.difficulty)
        assert result is not None  # it only gives up when it is told to stop
        forged[height] = block.with_seal(nonce=result.nonce)
    return forged


def _state_before(validator: Validator, blocks: Sequence[Block], height: int) -> State:
    state = create_genesis(validator.config).state
    assert state is not None
    for block in blocks[1:height]:
        context = validator.context(block.height, block.timestamp)
        validator.execute(block.transactions, state, context)
    return state


def _commit(validator: Validator, block: Block, parent: Block, state: State) -> Block:
    """Return the block with a consistent header, and advance ``state`` past it."""
    trial = state.copy()
    context = validator.context(block.height, block.timestamp)
    try:
        validator.execute(block.transactions, trial, context)
        root = trial.root()
        state.replace_with(trial)
    except InvalidTransactionError:
        # The edited payment cannot even be executed, for instance because the
        # sender never had that much. The forger has to leave the old value.
        root = block.header.state_root
    header = replace(
        block.header,
        previous_hash=parent.hash,
        merkle_root=transactions_root(block.transactions),
        state_root=root,
    )
    return Block(header, block.transactions)
