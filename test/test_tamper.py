"""The attacker: every layer of the forgery repairs one check and leaves the next one broken."""

import pytest

from blockchain_demo import tamper
from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.errors import WalletError
from blockchain_demo.tamper import TamperError, edit_transaction, walkthrough
from blockchain_demo.wallet import Wallet

MINER = Wallet.from_demo_name("miner")


def codes(step):
    """The broken rules of each block."""
    return [[issue.code for issue in block.issues] for block in step.report.blocks]


@pytest.fixture
def story(chain, clock, alice, bob, charlie):
    """Alice pays Bob 50 and Bob pays Charlie 20; then Charlie pays Alice 10; then nothing."""
    chain.add_transaction(alice.transfer(chain, bob.address, 50, timestamp=1))
    chain.add_transaction(bob.transfer(chain, charlie.address, 20, timestamp=2))
    chain.mine_block(MINER.address)
    chain.add_transaction(charlie.transfer(chain, alice.address, 10, timestamp=3))
    chain.mine_block(MINER.address)
    chain.mine_block(MINER.address)
    assert chain.is_chain_valid()
    return chain


def test_an_edit_changes_one_transaction_and_nothing_else(story, charlie):
    blocks = story.chain
    before = [block.to_dict() for block in blocks]
    forged = edit_transaction(blocks, 1, 1, amount=5)
    assert forged[1].transactions[1].amount == 5
    assert forged[1].header is blocks[1].header
    assert [forged[i] is blocks[i] for i in range(4)] == [True, False, True, True]
    changed = {**before[1], "transactions": [dict(item) for item in before[1]["transactions"]]}
    changed["transactions"][1]["amount"] = 5
    assert forged[1].to_dict() == changed
    # Amount and recipient can be edited together. Nothing of this reaches the original.
    both = edit_transaction(blocks, 1, 1, amount=6, recipient=charlie.address)[1].transactions[1]
    assert (both.amount, both.recipient) == (6, charlie.address)
    assert [block.to_dict() for block in blocks] == before


@pytest.mark.parametrize(
    ("height", "position", "message"),
    [
        (0, 0, "there is no block 0 to edit"),
        (4, 0, "there is no block 4 to edit"),
        (-1, 0, "there is no block -1 to edit"),
        (1, 3, "block 1 has no transaction 3"),
        (1, -1, "block 1 has no transaction -1"),
    ],
)
def test_only_what_exists_can_be_edited(story, height, position, message):
    with pytest.raises(TamperError) as error:
        edit_transaction(story.chain, height, position, amount=5)
    assert str(error.value) == message


def test_an_edit_has_to_change_something(story, bob):
    for same in ({}, {"amount": 50}, {"recipient": bob.address}):
        with pytest.raises(TamperError, match="is the same as the original"):
            walkthrough(story.validator, story.chain, 1, 1, **same)


def test_the_attack_step_by_step(story, alice):
    before = [block.to_dict() for block in story.chain]
    steps = walkthrough(story.validator, story.chain, 1, 1, amount=5, signer=alice)
    assert [step.title for step in steps] == [
        "Edit the transaction",
        "Recompute the Merkle root and the state root",
        "Mine the block again",
        "Mine every later block again",
        "Sign the edited transaction with the key of the sender",
    ]
    lost = "unknown_state"  # nobody can tell the balances after a block that is not valid
    assert [codes(step) for step in steps] == [
        [[], ["bad_merkle_root", "bad_transaction"], [lost], [lost]],
        [[], ["bad_proof", "bad_transaction"], ["broken_link", lost], [lost]],
        [[], ["bad_transaction"], ["broken_link", lost], [lost]],
        [[], ["bad_transaction"], [lost], [lost]],
        [[], [], [], []],
    ]
    assert all(len(step.blocks) == 4 for step in steps)
    assert steps[-1].report.is_valid
    assert "a double spend" in steps[-1].explanation
    # 16 expected attempts for each of the three blocks.
    assert "about 48 hashes. The signature is still wrong" in steps[3].explanation
    assert [block.to_dict() for block in story.chain] == before
    assert story.is_chain_valid()


def test_without_the_key_of_the_sender_the_attack_ends_at_the_signature(story):
    steps = walkthrough(story.validator, story.chain, 1, 1, amount=5)
    assert len(steps) == 4
    assert not any(step.report.is_valid for step in steps)
    issues = steps[-1].report.blocks[1].issues
    assert [issue.message for issue in issues] == [
        "transaction 1: the signature does not match the transaction"
    ]


def test_somebody_else_cannot_sign(story, bob):
    with pytest.raises(WalletError, match="a wallet can only sign for its own address"):
        walkthrough(story.validator, story.chain, 1, 1, amount=5, signer=bob)


def test_the_forged_chain_has_different_balances(story, config, clock, alice, bob):
    forged = walkthrough(story.validator, story.chain, 1, 1, amount=5, signer=alice)[-1].blocks
    victim = Blockchain(config, clock=clock)
    for block in forged[1:]:
        victim.add_block(block)
    assert story.balance_of(bob.address) == 1_000 + 50 - 20
    assert victim.balance_of(bob.address) == 1_000 + 5 - 20
    assert victim.balance_of(alice.address) == story.balance_of(alice.address) + 45


def test_an_honest_node_only_follows_the_forged_chain_if_it_has_more_work(
    story, config, clock, alice, bob
):
    """This is the only defence against a sender who rewrites their own payment."""
    forged = walkthrough(story.validator, story.chain, 1, 1, amount=5, signer=alice)[-1].blocks
    attacker = Blockchain(config, clock=clock)
    honest = story.chain
    for block in forged[1:]:
        assert attacker.add_block(block) is AddBlockResult.EXTENDED
        assert story.add_block(block) is AddBlockResult.SIDE_BRANCH
    assert story.chain == honest
    # With more computing power than everybody else the attack does succeed.
    overtaking = attacker.mine_block(MINER.address)
    assert story.add_block(overtaking) is AddBlockResult.REORGANISED
    assert story.balance_of(bob.address) == 1_000 + 5 - 20
    assert story.is_chain_valid()


def test_the_last_block_can_be_attacked_as_well(story, charlie):
    blocks = story.chain[:3]
    steps = walkthrough(story.validator, blocks, 2, 1, amount=11, signer=charlie)
    assert [codes(step)[2] for step in steps] == [
        ["bad_merkle_root", "bad_transaction"],
        ["bad_proof", "bad_transaction"],
        ["bad_transaction"],
        ["bad_transaction"],
        [],
    ]


def test_a_forged_recipient(story, charlie, alice):
    steps = walkthrough(story.validator, story.chain, 1, 1, recipient=charlie.address, signer=alice)
    assert codes(steps[0])[1] == ["bad_merkle_root", "bad_transaction"]
    assert steps[-1].report.is_valid
    assert steps[-1].blocks[1].transactions[1].recipient == charlie.address


def test_the_reward_is_not_signed_but_cannot_be_edited_either(story, alice):
    steps = walkthrough(story.validator, story.chain, 1, 0, amount=5_000, signer=alice)
    assert [codes(step)[1] for step in steps] == [
        ["bad_merkle_root", "bad_coinbase"],
        ["bad_proof", "bad_coinbase"],
        ["bad_coinbase"],
        ["bad_coinbase"],
    ]
    # Nothing here may talk about a signature that does not exist.
    assert not any("signature" in step.explanation for step in steps)
    assert "The reward is still wrong" in steps[-1].explanation


@pytest.mark.parametrize("amount", [5_000, 1_001])
def test_a_payment_that_the_sender_could_never_afford(story, alice, amount):
    """The signature is right and it still does not help."""
    steps = walkthrough(story.validator, story.chain, 1, 1, amount=amount, signer=alice)
    assert codes(steps[-1]) == [[], ["bad_state"], ["unknown_state"], ["unknown_state"]]
    assert "Every rule is met" not in steps[-1].explanation
    assert steps[-1].explanation.startswith("The signature is right, but the ledger no longer adds")


def test_an_edit_that_makes_a_later_payment_impossible(chain, alice, bob):
    chain.add_transaction(alice.transfer(chain, bob.address, 50))
    chain.mine_block(MINER.address)
    chain.add_transaction(alice.transfer(chain, bob.address, 900))
    chain.mine_block(MINER.address)
    steps = walkthrough(chain.validator, chain.chain, 1, 1, amount=500, signer=alice)
    assert codes(steps[-1]) == [[], [], ["bad_state"]]
    assert "Every rule is met" not in steps[-1].explanation


def test_the_simulated_attacker_has_limits(story, monkeypatch):
    monkeypatch.setattr(tamper, "MAX_FORGERY_WORK", 48)
    assert len(walkthrough(story.validator, story.chain, 1, 1, amount=5)) == 4
    monkeypatch.setattr(tamper, "MAX_FORGERY_WORK", 47)
    steps = walkthrough(story.validator, story.chain, 1, 1, amount=5)
    assert [step.title for step in steps][2:] == ["Mine it again"]
    assert "takes about 48 hashes" in steps[-1].explanation
    assert steps[-1].blocks == steps[1].blocks
    # An attack on a recent block is cheaper.
    assert len(walkthrough(story.validator, story.chain, 2, 1, amount=5)) == 4


def test_the_attack_on_a_proof_of_stake_chain(pos_chain, clock, alice, bob, charlie):
    pos_chain.add_transaction(alice.transfer(pos_chain, bob.address, 50, timestamp=1))
    while pos_chain.height < 2:
        clock.advance(5_000)
        assert pos_chain.forge_block([alice, bob, charlie])
    steps = walkthrough(pos_chain.validator, pos_chain.chain, 1, 1, amount=5, signer=alice)
    assert [step.title for step in steps] == [
        "Edit the transaction",
        "Recompute the Merkle root and the state root",
        "Try to seal the block again",
    ]
    assert [codes(step) for step in steps] == [
        [[], ["bad_merkle_root", "bad_transaction"], ["unknown_state"]],
        [[], ["bad_seal", "bad_transaction"], ["broken_link", "unknown_state"]],
        [[], ["bad_seal", "bad_transaction"], ["broken_link", "unknown_state"]],
    ]
    assert pos_chain.is_chain_valid()


def test_the_json_form_of_a_step(story):
    step = walkthrough(story.validator, story.chain, 1, 1, amount=5)[0]
    assert step.to_dict() == {
        "title": step.title,
        "explanation": step.explanation,
        "report": step.report.to_dict(),
    }
    assert step.to_dict()["report"]["valid"] is False
