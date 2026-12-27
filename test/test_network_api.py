import json
import re
from pathlib import Path

import pytest

import blockchain_demo
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.contracts.assembler import assemble
from blockchain_demo.contracts.library import EXAMPLES
from blockchain_demo.merkle import ProofStep, verify_merkle_proof
from blockchain_demo.network import api, contract_api, sync
from blockchain_demo.network.checks import RequestError
from blockchain_demo.network.node import Node
from blockchain_demo.network.routes import NODE_ROUTES, PLAYGROUND_ROUTES, Router
from blockchain_demo.wallet import Wallet


@pytest.fixture
def node(chain):
    return Node(chain, name="A")


@pytest.fixture
def ask(node):
    """Ask the node through its routes, and check that the answer can be sent."""
    router = Router(node)

    def ask(method, path, body=None, expected=200):
        path, _, query = path.partition("?")
        status, document = router.answer(method, path, query=query, body=body)
        assert status == expected, document
        assert json.loads(json.dumps(document)) == document
        return document

    return ask


def add_block(node, clock, miner, *transactions):
    clock.advance(10_000)
    for transaction in transactions:
        node.submit_transaction(transaction)
    return node.mine_once(miner.address)


# -- the node --------------------------------------------------------------------------


def test_status_of_a_new_node(ask, node, chain, config):
    assert ask("GET", "/status") == {
        "node_id": node.id,
        "name": "A",
        "version": blockchain_demo.__version__,
        "chain_id": chain.chain_id,
        "network": "test",
        "genesis_hash": chain.genesis.hash,
        "consensus": "pow",
        "height": 0,
        "tip_hash": chain.genesis.hash,
        "tip_timestamp": config.genesis_timestamp,
        "total_work": 0,
        "difficulty": 16,
        "leading_zeros": 1,
        "reward": 50,
        "supply": 3_000,
        "mempool_size": 0,
        "peer_count": 0,
        "connected": True,
        "playground": False,
        "production": {
            "active": False,
            "miner": None,
            "height": None,
            "attempts": 0,
            "hash_rate": 0,
        },
        "retargeting": False,
        "target_block_time": 10_000,
    }


def test_status_follows_the_chain(ask, node, clock, alice, bob):
    block = add_block(node, clock, alice)
    node.submit_transaction(alice.transfer(node.chain, bob.address, 5))
    node.connected = False
    status = ask("GET", "/status")
    assert (status["height"], status["tip_hash"]) == (1, block.hash)
    assert (status["tip_timestamp"], status["total_work"]) == (block.timestamp, 16)
    assert (status["supply"], status["mempool_size"]) == (3_050, 1)
    assert status["connected"] is False
    assert status["production"]["miner"] == alice.address
    assert status["production"]["attempts"] == block.nonce + 1


def test_status_announces_the_next_difficulty(alice, clock):
    config = blockchain_demo.ChainConfig(leading_zeros=1, retarget_interval=3)
    chain = Blockchain(config, clock=clock)
    for _ in range(3):
        clock.advance(1_000)  # ten times too fast
        chain.mine_block(alice.address)
    status = api.status(Node(chain))
    assert status["retargeting"] is True
    assert (chain.tip.difficulty, status["difficulty"]) == (16, 64)


def test_config_and_peers(ask, config):
    assert ask("GET", "/config") == config.to_dict()
    assert ask("GET", "/peers") == {"peers": []}


def test_validate(ask, node, clock, alice):
    add_block(node, clock, alice)
    report = ask("GET", "/validate")
    assert report.pop("seconds") >= 0
    assert report == node.chain.validate().to_dict()
    assert (report["valid"], report["issue_count"], len(report["blocks"])) == (True, 0, 2)


# -- blocks ----------------------------------------------------------------------------


def test_a_block_and_its_transactions(ask, node, clock, alice, bob):
    payment = alice.transfer(node.chain, bob.address, 5, memo="hello")
    block = add_block(node, clock, bob, payment)
    add_block(node, clock, bob)
    view = ask("GET", "/blocks/1")
    assert view == ask("GET", f"/blocks/{block.hash}")
    assert view["hash"] == block.hash
    assert view["header"] == block.header.to_dict()
    assert (view["on_chain"], view["confirmations"], view["size"]) == (True, 2, block.size)
    reward, sent = view["transactions"]
    assert reward["transaction"]["type"] == "coinbase"
    assert sent == {
        "hash": payment.hash,
        "transaction": payment.to_dict(),
        "receipt": {
            "transaction": payment.hash,
            "success": True,
            "gas_used": 0,
            "return_value": None,
            "events": [],
            "error": None,
            "contract": None,
        },
    }


def test_pages_of_blocks(ask, node, clock, alice):
    for _ in range(25):
        add_block(node, clock, alice)

    def heights(query):
        answer = ask("GET", f"/blocks{query}")
        assert answer["height"] == 25
        return [block["header"]["height"] for block in answer["blocks"]]

    assert heights("") == list(range(6, 26))
    assert heights("?limit=3") == [23, 24, 25]
    assert heights("?limit=100") == list(range(26))
    assert heights("?start=0&limit=2") == [0, 1]
    assert heights("?start=24") == [24, 25]
    assert heights("?start=26") == []


def test_blocks_outside_the_chain(ask, node, clock, config, alice, bob):
    block = add_block(node, clock, alice)
    rival = Blockchain(config, clock=clock).mine_block(bob.address)
    node.submit_block(rival)
    (view,) = ask("GET", "/forks")["blocks"]
    assert view["hash"] == rival.hash != block.hash
    assert (view["on_chain"], view["confirmations"]) == (False, 0)
    assert view["transactions"][0]["receipt"]["success"] is True
    assert ask("GET", f"/blocks/{rival.hash}") == view


# -- transactions ----------------------------------------------------------------------


def test_the_life_of_a_transaction(ask, node, clock, alice, bob):
    payment = alice.transfer(node.chain, bob.address, 5)
    answer = ask("POST", "/transactions", payment.to_dict(), expected=202)
    assert answer == {"hash": payment.hash, "added": True}
    answer = ask("POST", "/transactions", payment.to_dict(), expected=202)
    assert answer == {"hash": payment.hash, "added": False}
    pending = {
        "status": "pending",
        "hash": payment.hash,
        "transaction": payment.to_dict(),
        "receipt": None,
        "block_hash": None,
        "height": None,
        "position": None,
        "confirmations": 0,
    }
    assert ask("GET", f"/transactions/{payment.hash}") == pending
    ask("GET", f"/transactions/{payment.hash}/proof", expected=404)
    block = add_block(node, clock, bob)
    confirmed = ask("GET", f"/transactions/{payment.hash}")
    assert confirmed.pop("receipt")["success"] is True
    del pending["receipt"]
    assert confirmed == pending | {
        "status": "confirmed",
        "block_hash": block.hash,
        "height": 1,
        "position": 1,
        "confirmations": 1,
    }


def test_a_proof_convinces_without_the_node(ask, node, clock, alice, bob):
    payments = [alice.transfer(node.chain, bob.address, 5, sequence=i) for i in range(4)]
    block = add_block(node, clock, bob, *payments)
    proof = ask("GET", f"/transactions/{payments[2].hash}/proof")
    assert (proof["valid"], proof["position"], proof["height"]) == (True, 3, 1)
    assert proof["block_hash"] == block.hash
    assert proof["header"] == block.header.to_dict()
    assert proof["merkle_root"] == block.header.merkle_root
    steps = [ProofStep(step["side"], step["hash"]) for step in proof["steps"]]
    assert verify_merkle_proof(payments[2].hash, steps, block.header.merkle_root)
    assert not verify_merkle_proof(payments[1].hash, steps, block.header.merkle_root)


def test_the_mempool_is_in_the_order_of_the_miner(ask, node, alice, bob, charlie):
    cheap = alice.transfer(node.chain, bob.address, 1, fee=1, sequence=0)
    behind = alice.transfer(node.chain, bob.address, 1, fee=9, sequence=1)
    dear = bob.transfer(node.chain, alice.address, 1, fee=5, sequence=0)
    too_early = charlie.transfer(node.chain, bob.address, 1, fee=99, sequence=7)
    for transaction in (too_early, cheap, behind, dear):
        node.submit_transaction(transaction)
    waiting = ask("GET", "/mempool")["transactions"]
    expected = [dear, cheap, behind, too_early]
    assert waiting == [{"hash": item.hash, "transaction": item.to_dict()} for item in expected]


# -- accounts --------------------------------------------------------------------------


def test_accounts_from_rich_to_poor(ask, node, clock, alice, bob, charlie):
    code = EXAMPLES["crowdfund"].code
    deployment = alice.deploy(node.chain, "party", code, amount=300, fee=100)
    payment = alice.transfer(node.chain, bob.address, 200, sequence=1)
    add_block(node, clock, charlie, deployment, payment)
    accounts = ask("GET", "/accounts")["accounts"]
    contract = node.chain.contracts()[0].address
    assert [(item["address"], item["balance"]) for item in accounts] == [
        (bob.address, 1_200),
        (charlie.address, 1_150),
        (alice.address, 400),
        (contract, 300),
    ]
    assert accounts[2] == {
        "address": alice.address,
        "balance": 400,
        "sequence": 2,
        "stake": 0,
        "is_contract": False,
        "contract_name": None,
    }
    assert (accounts[3]["is_contract"], accounts[3]["contract_name"]) == (True, "party")


def test_stakes_count_as_wealth(pos_chain, alice, bob, charlie):
    accounts = api.accounts(Node(pos_chain))["accounts"]
    assert [item["address"] for item in accounts] == [
        person.address for person in (alice, bob, charlie)
    ]
    assert [item["stake"] for item in accounts] == [60, 30, 10]


def test_the_history_of_an_account(ask, node, clock, alice, bob):
    first = alice.transfer(node.chain, bob.address, 1)
    add_block(node, clock, bob, first)
    second = bob.transfer(node.chain, alice.address, 2)
    add_block(node, clock, bob, second)
    third = alice.transfer(node.chain, bob.address, 3)
    node.submit_transaction(third)
    account = ask("GET", f"/accounts/{alice.address}")
    assert (account["balance"], account["sequence"], account["next_sequence"]) == (1_001, 1, 2)
    assert [(item["hash"], item["status"]) for item in account["history"]] == [
        (third.hash, "pending"),
        (second.hash, "confirmed"),
        (first.hash, "confirmed"),
    ]
    assert account["history"][1] == ask("GET", f"/transactions/{second.hash}")


def test_an_address_that_nobody_has_used(ask):
    address = Wallet.from_demo_name("nobody").address
    account = ask("GET", f"/accounts/{address}")
    assert account == {
        "address": address,
        "balance": 0,
        "sequence": 0,
        "stake": 0,
        "is_contract": False,
        "contract_name": None,
        "next_sequence": 0,
        "history": [],
    }
    error = ask("GET", f"/accounts/{address[:-2]}", expected=400)["error"]
    assert error == {"code": "bad_request", "message": "the account is not a valid address"}


# -- contracts -------------------------------------------------------------------------


@pytest.fixture
def counter(node, clock, alice, bob):
    """A counter that was increased twice."""
    add_block(node, clock, bob, alice.deploy(node.chain, "my counter", EXAMPLES["counter"].code))
    (contract,) = node.chain.contracts()
    for person in (alice, bob):
        add_block(node, clock, bob, person.call(node.chain, contract.address, "increment"))
    return contract.address


def test_a_contract_of_the_library(ask, node, counter, alice):
    summary = {
        "address": counter,
        "name": "my counter",
        "creator": alice.address,
        "balance": 0,
        "example": "counter",
    }
    assert ask("GET", "/contracts") == {"contracts": [summary]}
    contract = ask("GET", f"/contracts/{counter}")
    assert {key: contract.pop(key) for key in summary} == summary
    assert contract["source"] == EXAMPLES["counter"].source
    assert contract["instructions"][:3] == [
        ["VALUE"],
        ["NOT"],
        ["ASSERT", "this contract does not accept coins"],
    ]
    assert contract["storage"] == {"count": 2}
    assert [method["name"] for method in contract["methods"]] == ["increment", "get"]
    assert [(event["height"], event["name"], event["value"]) for event in contract["events"]] == [
        (3, "incremented", 2),
        (2, "incremented", 1),
    ]
    assert contract["events"][0]["transaction"] == node.chain.block_at(3).transactions[1].hash


def test_a_contract_that_nobody_knows_is_disassembled(ask, node, clock, alice):
    code = assemble('PUSH 1\nJUMPI end\nREVERT "no"\nend: \nSTOP')
    add_block(node, clock, alice, alice.deploy(node.chain, "mine", code))
    (summary,) = ask("GET", "/contracts")["contracts"]
    contract = ask("GET", f"/contracts/{summary['address']}")
    assert (summary["example"], contract["methods"]) == (None, None)
    assert assemble(contract["source"]) == code
    assert contract["events"] == []


def test_a_dry_run_changes_nothing(ask, counter):
    path = f"/contracts/{counter}/dry-run"
    answer = ask("POST", path, {"args": ["increment"]})
    assert answer == {
        "success": True,
        "return_value": 3,
        "gas_used": answer["gas_used"],
        "error": None,
        "events": [{"name": "incremented", "value": 3}],
        "storage": {"count": 3},
    }
    assert ask("POST", path, {"args": ["get"], "caller": None})["return_value"] == 2


def test_a_dry_run_can_be_watched(ask, counter, bob):
    body = {"args": ["get"], "caller": bob.address, "trace": True}
    answer = ask("POST", f"/contracts/{counter}/dry-run", body)
    trace = answer["trace"]
    assert trace[0] == {
        "position": 0,
        "instruction": ["VALUE"],
        "gas_left": 99_999,
        "stack": [],
    }
    assert trace[1]["stack"] == [0]
    assert trace[-1]["instruction"] == ["RETURN"]
    assert trace[-1]["stack"] == [2]
    assert trace[-1]["gas_left"] == 100_000 - answer["gas_used"]


def test_a_dry_run_can_fail(ask, node, counter, bob):
    path = f"/contracts/{counter}/dry-run"
    answer = ask("POST", path, {"args": ["increment"], "caller": bob.address, "amount": 5})
    assert (answer["success"], answer["error"]) == (False, "this contract does not accept coins")
    assert (answer["events"], answer["storage"]) == ([], {"count": 2})
    error = ask("POST", path, {"args": [], "caller": bob.address, "amount": 9_999}, expected=422)
    assert (
        error["error"]["message"]
        == f"the caller only has {node.chain.balance_of(bob.address)} coins"
    )


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({}, "the request is missing args"),
        ({"args": "get"}, "args must be a list"),
        ({"args": [1.5]}, "argument must be an integer, not float"),
        ({"args": [True]}, "argument must be an integer, not bool"),
        ({"args": [["get"]]}, "argument must be an integer, not list"),
        ({"args": ["\ud800"]}, "argument is not valid text"),
        ({"args": ["x" * 257]}, "argument must have at most 256 characters"),
        ({"args": [1] * 17}, "a call takes at most 16 arguments"),
        ({"args": [], "caller": "alice"}, "caller is not a valid address"),
        ({"args": [], "caller": 5}, "caller is not a valid address"),
        ({"args": [], "amount": -1}, f"amount must be between 0 and {2**53 - 1}, got -1"),
        ({"args": [], "trace": 1}, "trace must be true or false"),
        ({"args": [], "tracee": True}, "the request has unexpected tracee"),
    ],
)
def test_wrong_dry_runs(ask, counter, body, message):
    error = ask("POST", f"/contracts/{counter}/dry-run", body, expected=400)["error"]
    assert error == {"code": "bad_request", "message": message}


@pytest.mark.parametrize(
    ("source", "steps"),
    [
        ("again:\nPUSH 1\nPOP\nJUMP again", contract_api.MAX_TRACE),
        # Texts on the stack are what makes a trace enormous.
        (f'again:\nPUSH "{"x" * 250}"\nJUMP again', 126),
    ],
)
def test_the_trace_of_an_endless_program_is_cut(ask, node, clock, alice, source, steps):
    add_block(node, clock, alice, alice.deploy(node.chain, "loop", assemble(source)))
    address = node.chain.contracts()[0].address
    answer = ask("POST", f"/contracts/{address}/dry-run", {"args": [], "trace": True})
    assert answer["success"] is False
    assert len(answer["trace"]) == steps
    assert len(json.dumps(answer)) < 1_500_000


def test_examples(ask):
    examples = ask("GET", "/examples")["examples"]
    assert [example["name"] for example in examples] == list(EXAMPLES)
    token = examples[1]
    assert (token["title"], token["source"]) == ("Token", EXAMPLES["token"].source)
    assert token["methods"][1] == {
        "name": "transfer",
        "params": [{"name": "to", "type": "address"}, {"name": "amount", "type": "integer"}],
        "payable": False,
        "view": False,
        "description": "Give away some of your tokens.",
    }


# -- between nodes ---------------------------------------------------------------------


def test_sync_starts_where_the_chains_part(ask, node, clock, config, alice, bob):
    for _ in range(60):
        add_block(node, clock, alice)
    other = Blockchain(config, clock=clock)
    for block in node.chain.chain[1:6]:
        other.add_block(block)
    other.mine_block(bob.address)
    answer = ask("POST", "/sync", {"locator": other.locator()})
    assert answer["start"] == 6
    assert answer["blocks"] == [block.to_dict() for block in node.chain.blocks(6, 50)]
    assert ask("POST", "/sync", {"locator": node.chain.locator()}) == {"start": 61, "blocks": []}


def test_an_answer_with_large_blocks_has_fewer_of_them(ask, node, clock, alice, monkeypatch):
    blocks = [add_block(node, clock, alice) for _ in range(5)]
    locator = {"locator": [node.chain.genesis.hash]}
    monkeypatch.setattr(sync, "MAX_SYNC_SIZE", 2 * blocks[0].size)
    assert len(ask("POST", "/sync", locator)["blocks"]) == 2
    monkeypatch.setattr(sync, "MAX_SYNC_SIZE", 1)  # one block always has to fit
    assert len(ask("POST", "/sync", locator)["blocks"]) == 1


def test_blocks_from_others(ask, node, clock, config, alice):
    other = Blockchain(config, clock=clock)
    block = other.mine_block(alice.address)
    body = {"block": block.to_dict(), "sender": None}
    assert ask("POST", "/blocks", body) == {"result": "extended"}
    assert ask("POST", "/blocks", {"block": block.to_dict()}) == {"result": "already_known"}
    forged = body | {"block": block.with_seal(nonce=block.nonce + 1).to_dict()}
    error = ask("POST", "/blocks", forged, expected=422)["error"]
    assert error == {"code": "bad_proof", "message": "the block hash does not meet the difficulty"}


def test_errors_carry_a_status_and_a_code():
    error = RequestError(409, "no", "not today")
    assert (error.status, error.code, str(error)) == (409, "no", "not today")


# -- the documentation -----------------------------------------------------------------


def test_the_documentation_lists_every_route():
    text = (Path(__file__).parent.parent / "docs" / "api.md").read_text(encoding="utf-8")
    documented = re.findall(r"^\| \[`(GET|POST) /api(/[^`]*)`\]", text, re.MULTILINE)
    existing = [(route.method, route.path) for route in (*NODE_ROUTES, *PLAYGROUND_ROUTES)]
    assert sorted((method, re.sub(r"\{.*?\}", "*", path)) for method, path in documented) == (
        sorted([("GET", "/status"), *existing])
    )
    for method, path in documented:
        assert text.count(f"`{method} /api{path}") >= 2, f"{path} is listed but not explained"
