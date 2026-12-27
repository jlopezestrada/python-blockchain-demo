import dataclasses
import hashlib
import json
from dataclasses import replace

import pytest

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import MAX_SUPPLY, ChainConfig, ConsensusType
from blockchain_demo.crypto import contract_address
from blockchain_demo.errors import BlockchainError, ConfigError, SerializationError
from blockchain_demo.transaction import MAX_CHAIN_ID
from blockchain_demo.utils import MAX_INT
from blockchain_demo.wallet import Wallet

ALICE = Wallet.from_demo_name("alice").address
BOB = Wallet.from_demo_name("bob").address
FIELDS = [field.name for field in dataclasses.fields(ChainConfig)]


# --- Identity of a network ------------------------------------------------------------


def test_the_hash_covers_the_protocol_version_and_every_rule():
    config = ChainConfig(name="demo", allocations={BOB: 2, ALICE: 1})
    text = (
        '{"allocations":{"' + BOB + '":2,"' + ALICE + '":1},"block_reward":50,"consensus":"pow",'
        '"genesis_timestamp":1735689600000,"halving_interval":1000,"leading_zeros":4,'
        '"max_block_transactions":100,"name":"demo","protocol":1,"retarget_interval":0,'
        '"stakes":{},"target_block_time":10000}'
    )
    assert config.hash == hashlib.sha256(text.encode()).hexdigest()
    assert config.chain_id == f"demo-{config.hash[:16]}"


CHANGES = {
    "name": "other",
    "consensus": "pow",
    "leading_zeros": 5,
    "block_reward": 51,
    "halving_interval": 1_001,
    "target_block_time": 5_001,
    "retarget_interval": 2,
    "max_block_transactions": 101,
    "genesis_timestamp": 1,
    "allocations": {ALICE: 1_001},
    "stakes": {ALICE: 61},
}


@pytest.mark.parametrize("field", FIELDS)
def test_changing_any_rule_gives_another_network(field, pos_config):
    changes = {field: CHANGES[field]}
    if field == "consensus":
        changes["stakes"] = {}  # Proof of Work does not accept them
    changed = replace(pos_config, **changes)
    assert changed != pos_config
    assert changed.hash != pos_config.hash
    assert changed.chain_id != pos_config.chain_id
    assert Blockchain(changed).genesis.hash != Blockchain(pos_config).genesis.hash


def test_the_same_rules_are_the_same_network():
    one = ChainConfig(allocations={ALICE: 1, BOB: 2})
    two = ChainConfig(allocations={BOB: 2, ALICE: 1}, consensus="pow")
    assert one == two
    assert one.hash == two.hash


def test_the_longest_name_still_fits_in_a_transaction():
    config = ChainConfig(name="n" * 24)
    assert len(config.chain_id) == MAX_CHAIN_ID


# --- Frozen ---------------------------------------------------------------------------


def test_a_configuration_cannot_change_after_it_was_hashed(pos_config):
    before = pos_config.hash
    with pytest.raises(dataclasses.FrozenInstanceError):
        pos_config.block_reward = 1_000
    for balances in (pos_config.allocations, pos_config.stakes):
        with pytest.raises(TypeError):
            balances[ALICE] = 1_000_000
    pos_config.to_dict()["allocations"][ALICE] = 1_000_000
    pos_config.to_dict()["stakes"][ALICE] = 1_000_000
    assert ChainConfig.from_dict(pos_config.to_dict()).hash == before


def test_the_dicts_of_the_caller_are_copied():
    allocations, stakes = {ALICE: 1}, {BOB: 2}
    config = ChainConfig(consensus="pos", allocations=allocations, stakes=stakes)
    allocations[ALICE] = stakes[BOB] = 1_000_000
    assert (dict(config.allocations), dict(config.stakes)) == ({ALICE: 1}, {BOB: 2})


# --- Rules ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "lowest", "highest"),
    [
        ("leading_zeros", 0, 12),
        ("block_reward", 0, 1_000_000),
        ("halving_interval", 0, MAX_INT),
        ("target_block_time", 1, 86_400_000),
        ("retarget_interval", 0, 100_000),
        ("max_block_transactions", 1, 1_000),
        ("genesis_timestamp", 0, MAX_INT),
    ],
)
def test_numbers_have_limits(field, lowest, highest):
    for value in (lowest, highest):
        assert getattr(ChainConfig(**{field: value}), field) == value
    for value in (lowest - 1, highest + 1):
        with pytest.raises(ConfigError) as caught:
            ChainConfig(**{field: value})
        assert str(caught.value) == f"{field} must be between {lowest} and {highest}, got {value}"
    for value in (True, 1.0, "1", None):
        with pytest.raises(ConfigError, match=f"^{field} must be an integer, not "):
            ChainConfig(**{field: value})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"name": ""}, "the network needs a name"),
        ({"name": " \t"}, "the network needs a name"),
        ({"name": "n" * 25}, "name must have at most 24 characters"),
        ({"name": 5}, "name must be a string, not int"),
        ({"name": "\ud800"}, "name is not valid text"),
        ({"consensus": "poa"}, "consensus must be 'pow' or 'pos'"),
        ({"consensus": "POW"}, "consensus must be 'pow' or 'pos'"),
        ({"consensus": None}, "consensus must be 'pow' or 'pos'"),
        ({"consensus": ["pow"]}, "consensus must be 'pow' or 'pos'"),
        (
            {"retarget_interval": 1},
            "retarget_interval needs at least 2 blocks to measure a duration",
        ),
        ({"allocations": {"alice": 5}}, "allocations has an invalid address: 'alice'"),
        ({"allocations": {ALICE[:-1] + "E": 5}}, f"invalid address: '{ALICE[:-1]}E'"),
        ({"allocations": {5: 5}}, "allocations has an invalid address: 5"),
        ({"allocations": {ALICE: 0}}, f"allocations of {ALICE} must be between 1 and"),
        ({"allocations": {ALICE: -5}}, f"allocations of {ALICE} must be between 1 and"),
        ({"allocations": {ALICE: 1.5}}, f"allocations of {ALICE} must be an integer, not float"),
        ({"allocations": {ALICE: True}}, f"allocations of {ALICE} must be an integer, not bool"),
        ({"stakes": {ALICE: 5}}, "stakes only make sense on a Proof of Stake chain"),
        ({"consensus": "pos"}, "a Proof of Stake chain needs at least one initial stake"),
        ({"consensus": "pos", "stakes": {"x": 5}}, "stakes has an invalid address: 'x'"),
        ({"consensus": "pos", "stakes": {ALICE: 0}}, f"stakes of {ALICE} must be between 1 and"),
    ],
)
def test_inconsistent_rules_are_refused(changes, message):
    with pytest.raises(ConfigError) as caught:
        ChainConfig(**changes)
    assert message in str(caught.value)


@pytest.mark.parametrize("field", ["allocations", "stakes"])
def test_contracts_cannot_have_coins_before_they_exist(field):
    address = contract_address(ALICE, 0)
    with pytest.raises(ConfigError, match=f"^{field} has an invalid address: '{address}'$"):
        ChainConfig(**{"consensus": "pos", "stakes": {ALICE: 1}, field: {address: 1}})


def test_the_initial_supply_has_a_limit_that_includes_the_stakes():
    message = f"^the initial supply cannot exceed {MAX_SUPPLY}$"
    ChainConfig(allocations={ALICE: MAX_SUPPLY - 1, BOB: 1})
    with pytest.raises(ConfigError, match=message):
        ChainConfig(allocations={ALICE: MAX_SUPPLY, BOB: 1})
    ChainConfig(consensus="pos", allocations={ALICE: MAX_SUPPLY - 1}, stakes={ALICE: 1})
    with pytest.raises(ConfigError, match=message):
        ChainConfig(consensus="pos", allocations={ALICE: MAX_SUPPLY}, stakes={ALICE: 1})


# --- Derived values -------------------------------------------------------------------


def test_the_kind_of_consensus(config, pos_config):
    assert config.consensus is ConsensusType.PROOF_OF_WORK
    assert pos_config.consensus is ConsensusType.PROOF_OF_STAKE
    assert (config.is_proof_of_stake, pos_config.is_proof_of_stake) == (False, True)
    # Text is accepted, but the rest of the code can rely on the real type.
    assert ChainConfig(consensus="pow").consensus is ConsensusType.PROOF_OF_WORK


def test_each_leading_zero_multiplies_the_work_by_16(pos_config):
    assert [ChainConfig(leading_zeros=n).initial_difficulty for n in range(5)] == [
        1,
        16,
        256,
        4_096,
        65_536,
    ]
    assert replace(pos_config, leading_zeros=3).initial_difficulty == 1


@pytest.mark.parametrize(
    ("height", "reward"),
    [(0, 50), (1, 50), (10, 50), (11, 25), (20, 25), (21, 12), (51, 1), (61, 0), (10**9, 0)],
)
def test_the_reward_halves_every_interval(height, reward):
    assert ChainConfig(block_reward=50, halving_interval=10).reward_at(height) == reward


def test_the_reward_never_halves_without_an_interval():
    config = ChainConfig(block_reward=7, halving_interval=0)
    assert [config.reward_at(height) for height in (0, 1, 10**12)] == [7, 7, 7]


@pytest.mark.parametrize(
    ("block_time", "drift"), [(1, 0), (10_000, 5_000), (240_000, 120_000), (86_400_000, 120_000)]
)
def test_the_clock_margin_is_half_a_block_but_never_more_than_two_minutes(block_time, drift):
    assert ChainConfig(target_block_time=block_time).max_clock_drift == drift


# --- JSON -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["config", "pos_config"])
def test_json_round_trip(name, request):
    config = request.getfixturevalue(name)
    copy = ChainConfig.from_dict(json.loads(json.dumps(config.to_dict())))
    assert copy == config
    assert copy.hash == config.hash


@pytest.mark.parametrize("field", FIELDS)
def test_every_field_is_required(field, config):
    raw = config.to_dict()
    del raw[field]
    with pytest.raises(SerializationError, match=f"^chain configuration is missing {field}$"):
        ChainConfig.from_dict(raw)


def test_other_fields_are_refused(config):
    with pytest.raises(SerializationError, match=r"^chain configuration has unexpected hash$"):
        ChainConfig.from_dict({**config.to_dict(), "hash": config.hash})


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize(
    "value",
    [None, True, 1.5, 10**400, "\ud800", [], [[]], {"a": 1}],
    ids=["null", "bool", "float", "huge", "surrogate", "list", "lists", "object"],
)
def test_mistyped_fields_are_refused(field, value, config):
    with pytest.raises(BlockchainError):
        ChainConfig.from_dict({**config.to_dict(), field: value})


@pytest.mark.parametrize("field", ["allocations", "stakes"])
@pytest.mark.parametrize("value", [None, [], [[ALICE, 5]], "x"])
def test_balances_must_be_objects(field, value, config):
    with pytest.raises(SerializationError, match=f"^{field} must be an object$"):
        ChainConfig.from_dict({**config.to_dict(), field: value})


@pytest.mark.parametrize("value", [None, [], "{}", 5])
def test_a_configuration_must_be_an_object(value):
    with pytest.raises(SerializationError, match=r"^chain configuration must be an object"):
        ChainConfig.from_dict(value)
