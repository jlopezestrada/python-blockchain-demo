import threading
import time
from dataclasses import replace

import pytest

from blockchain_demo.crypto import is_valid_address
from blockchain_demo.errors import ConfigError, NetworkError
from blockchain_demo.network import playground as playground_module
from blockchain_demo.network.playground import Playground
from blockchain_demo.transaction import Transaction
from blockchain_demo.utils import now_ms
from test.test_network_support import no_leaked_threads, request_json, wait_until


@pytest.fixture
def playground():
    with no_leaked_threads(), Playground(difficulty=1, port=0) as playground:
        yield playground


@pytest.fixture
def ask(playground):
    def ask(method, path, body=None, expected=200):
        status, document = request_json(playground.url, method, f"/api{path}", body)
        assert status == expected, document
        return document

    return ask


@pytest.fixture
def send(ask):
    """Fill in the form of a transaction."""

    def send(expected=200, **form):
        return ask("POST", "/playground/transactions", form, expected)

    return send


def nodes_of(ask):
    return {node["name"]: node for node in ask("GET", "/playground")["nodes"]}


def agree(ask):
    return len({node["tip_hash"] for node in nodes_of(ask).values()}) == 1


# -- the start -------------------------------------------------------------------------


def test_the_overview(ask, playground, alice, bob, charlie):
    overview = ask("GET", "/playground")
    assert overview["wallets"] == [
        {"name": "alice", "address": alice.address},
        {"name": "bob", "address": bob.address},
        {"name": "charlie", "address": charlie.address},
    ]
    assert overview["slot_schedule"] is None
    chain = playground.members["A"].node.chain
    assert overview["nodes"] == [
        {
            "name": name,
            "url": playground.members[name].server.url,
            "height": 3,
            "tip_hash": chain.tip.hash,
            "total_work": 48,
            "connected": True,
            "mempool_size": 0,
            "producing": False,
        }
        for name in "ABC"
    ]
    assert overview["nodes"][0]["url"] == playground.url
    assert ask("GET", "/status")["playground"] is True
    other = request_json(overview["nodes"][1]["url"], "GET", "/api/status")[1]
    assert (other["name"], other["playground"]) == ("B", False)


def test_no_screen_is_empty_at_the_start(ask, alice, bob, charlie):
    blocks = ask("GET", "/blocks")["blocks"]
    kinds = [[item["transaction"]["type"] for item in block["transactions"]] for block in blocks]
    assert kinds == [
        [],
        ["coinbase", "transfer", "transfer"],
        ["coinbase", "deploy", "transfer"],
        ["coinbase", "call"],
    ]
    miners = [block["header"]["proposer"] for block in blocks]
    assert miners == ["", alice.address, bob.address, charlie.address]
    ages = [round((now_ms() - block["header"]["timestamp"]) / 1_000) for block in blocks[1:]]
    assert ages[0] - ages[1] == ages[1] - ages[2] == 10
    assert 10 <= ages[2] < 40
    for block in blocks[1:]:
        sealed = block["header"]["timestamp"]
        times = [item["transaction"]["timestamp"] for item in block["transactions"]]
        assert [sealed - time for time in times] == [0] + [5_000] * (len(times) - 1)
    (contract,) = ask("GET", "/contracts")["contracts"]
    assert (contract["example"], contract["creator"]) == ("counter", alice.address)
    assert ask("GET", f"/contracts/{contract['address']}")["storage"] == {"count": 1}
    assert ask("GET", "/validate")["valid"] is True


def test_a_high_difficulty_starts_without_history(monkeypatch):
    monkeypatch.setattr(playground_module, "_MAX_HISTORY_DIFFICULTY", 16)
    with Playground(difficulty=2, port=0) as playground:
        assert playground.members["A"].node.chain.height == 0


def test_its_own_rules(config, alice):
    poor = replace(config, allocations={alice.address: 1})
    with Playground(poor, port=0) as playground:
        assert playground.config == poor
        # Nobody can afford the payments of the history.
        assert playground.members["A"].node.chain.height == 0
    with pytest.raises(ConfigError, match="leading_zeros must be between 0 and 12"):
        Playground(difficulty=13, port=0)


def test_a_block_time_adjusts_the_difficulty():
    playground = Playground(difficulty=1, block_time=2.5, port=0)
    assert (playground.config.target_block_time, playground.config.retarget_interval) == (2_500, 10)
    playground.stop()


def test_a_port_in_use_leaves_nothing_behind(playground):
    with no_leaked_threads(), pytest.raises(NetworkError, match="Maybe another program uses"):
        Playground(port=playground.members["A"].server.port)


def test_serving_until_it_is_stopped():
    with no_leaked_threads():
        playground = Playground(difficulty=1, port=0)
        thread = threading.Thread(target=playground.serve_forever)
        thread.start()
        wait_until(lambda: len(playground.members["C"].node.peers()) == 2)
        playground.stop()
        thread.join(5)
        assert not thread.is_alive()


# -- transactions ----------------------------------------------------------------------


def test_a_payment_by_name(ask, send, alice, bob):
    sent = send(wallet="Alice", type="transfer", recipient="bob", amount=7, fee=3, memo="Tea")
    transaction = Transaction.from_dict(sent["transaction"])
    transaction.check()
    assert transaction.hash == sent["hash"]
    assert (transaction.sender, transaction.recipient) == (alice.address, bob.address)
    assert (transaction.amount, transaction.fee, transaction.sequence) == (7, 3, 2)
    assert transaction.data["memo"] == "Tea"
    assert ask("GET", f"/transactions/{sent['hash']}")["status"] == "pending"
    (block,) = ask("POST", "/playground/mine", {})["blocks"]
    assert ask("GET", f"/transactions/{sent['hash']}")["block_hash"] == block["hash"]


def test_addresses_work_as_well_as_names(send, alice, bob):
    sent = send(wallet=alice.address, type="transfer", recipient=bob.address, amount=1)
    assert sent["transaction"]["recipient"] == bob.address
    sent = send(wallet="@alice", type="transfer", recipient="@Bob", amount=1, sequence=3)
    assert sent["transaction"]["recipient"] == bob.address
    assert sent["transaction"]["sequence"] == 3


def test_the_reason_of_a_refusal_is_exact(ask, send, alice):
    def reason(status, **form):
        return send(expected=status, **form)["error"]["message"]

    payment = {"wallet": "alice", "type": "transfer", "recipient": "bob", "amount": 1}
    balance = ask("GET", f"/accounts/{alice.address}")["balance"]
    assert reason(422, **payment | {"amount": 5_000}) == (
        f"the sender has {balance} coins, 0 of them committed to pending transactions,"
        " and needs 5000"
    )
    assert reason(422, **payment, sequence=0) == (
        "sequence number 0 was already used, the next one is 2"
    )
    assert reason(422, **payment | {"amount": 0}) == "a transfer must move at least 1 coin"
    assert reason(422, **payment | {"recipient": "bobb"}) == (
        "'bobb' is neither the name of a wallet nor a valid address"
    )
    assert reason(422, **payment | {"wallet": "dora"}) == "there is no wallet called 'dora'"
    assert reason(400, **payment | {"amount": 1.5}) == "amount must be an integer, not float"
    assert reason(400, **payment | {"type": "coinbase"}) == (
        "type must be one of transfer, deploy, call, stake, unstake"
    )
    assert reason(400, **payment, args=[]) == "the request has unexpected args"
    assert reason(400, wallet="bob", type="transfer") == "the request is missing amount, recipient"
    assert reason(422, wallet="bob", type="stake", amount=5) == (
        "staking needs a Proof of Stake chain"
    )
    assert reason(404, **payment, node="D") == "there is no node 'D', only A, B, C"
    assert ask("GET", "/status")["mempool_size"] == 0


def test_a_double_spend_on_two_nodes(ask, send, alice, bob, charlie):
    """What the network page offers, step by step."""
    payment = {"wallet": "alice", "type": "transfer", "amount": 900}
    answer = ask("POST", "/playground/nodes/A", {"connected": False})
    assert (answer["name"], answer["connected"]) == ("A", False)
    on_a = send(**payment, recipient="bob")
    on_b = send(**payment, recipient="charlie", node="B")
    assert on_a["transaction"]["sequence"] == on_b["transaction"]["sequence"]
    ask("POST", "/playground/mine", {})
    mined = ask("POST", "/playground/mine", {"node": "b", "count": 2})["blocks"]
    assert [block["height"] for block in mined] == [4, 5]
    wait_until(lambda: nodes_of(ask)["C"]["height"] == 5)
    assert nodes_of(ask)["A"]["height"] == 4
    assert ask("GET", f"/transactions/{on_a['hash']}")["confirmations"] == 1

    ask("POST", "/playground/nodes/a", {"connected": True})
    wait_until(lambda: agree(ask))
    assert nodes_of(ask)["A"]["tip_hash"] == mined[1]["hash"]
    ask("GET", f"/transactions/{on_a['hash']}", expected=404)
    assert ask("GET", f"/transactions/{on_b['hash']}")["confirmations"] == 2
    assert len(ask("GET", "/forks")["blocks"]) == 1
    ask("POST", "/playground/nodes/D", {"connected": True}, expected=404)
    ask("POST", "/playground/nodes/A", {"connected": 1}, expected=400)


def test_new_wallets(ask, send):
    wallet = ask("POST", "/playground/wallets", {"name": " Dora "})
    assert wallet["name"] == "dora"
    assert is_valid_address(wallet["address"])
    assert ask("GET", "/playground")["wallets"][-1] == wallet
    assert (
        send(wallet="alice", type="transfer", recipient="dora", amount=5)["transaction"][
            "recipient"
        ]
        == (wallet["address"])
    )
    error = ask("POST", "/playground/wallets", {"name": "DORA"}, expected=409)["error"]
    assert error == {"code": "name_taken", "message": "there is already a wallet called dora"}
    for name in ("", "-", "a b", "x" * 33, "é", "../x"):
        ask("POST", "/playground/wallets", {"name": name}, expected=400)


def test_the_number_of_wallets_is_limited(ask, monkeypatch):
    monkeypatch.setattr(playground_module, "MAX_WALLETS", 4)
    ask("POST", "/playground/wallets", {"name": "one"})
    error = ask("POST", "/playground/wallets", {"name": "two"}, expected=409)["error"]
    assert error["code"] == "too_many"


# -- contracts -------------------------------------------------------------------------


def deployed(ask, sent):
    ask("POST", "/playground/mine", {})
    receipt = ask("GET", f"/transactions/{sent['hash']}")["receipt"]
    assert receipt["success"], receipt
    return receipt["contract"]


def test_a_token_from_the_library(ask, send, alice, bob):
    contract = deployed(ask, send(wallet="alice", type="deploy", example="token"))
    call = {"type": "call", "contract": contract}
    send(wallet="alice", **call, args=["mint", "@alice", 100])
    sent = send(wallet="alice", **call, args=["transfer", "@bob", 30], fee=20)
    assert sent["transaction"]["data"]["args"] == ["transfer", bob.address, 30]
    assert sent["transaction"]["fee"] == 20
    ask("POST", "/playground/mine", {})
    view = ask("GET", f"/contracts/{contract}")
    assert view["name"] == "token"
    assert sorted(value for value in view["storage"].values() if isinstance(value, int)) == [
        30,
        70,
        100,
    ]
    error = send(422, wallet="alice", **call, args=["transfer", "@bobb", 30])["error"]
    assert error["message"] == "'@bobb' is neither the name of a wallet nor a valid address"


def test_a_text_that_looks_like_a_name_stays_a_text(ask, send):
    contract = deployed(ask, send(wallet="alice", type="deploy", example="name_registry"))
    call = {"wallet": "bob", "type": "call", "contract": contract}
    sent = send(**call, args=["register", "@bob"], amount=1)
    assert sent["transaction"]["data"]["args"] == ["register", "@bob"]
    # Without knowing the method, every such text is taken for a name.
    sent = send(**call, args=["mystery", "@bob", 5])
    assert is_valid_address(sent["transaction"]["data"]["args"][1])


def test_a_program_of_ones_own(ask, send):
    source = '.name "doorbell"\nCALLER\nLOG "ding dong"\n'
    form = {"wallet": "bob", "type": "deploy", "source": source}
    contract = deployed(ask, send(**form, amount=5))
    view = ask("GET", f"/contracts/{contract}")
    assert (view["name"], view["balance"], view["example"]) == ("doorbell", 5, None)
    contract = deployed(ask, send(**form, name="bell"))
    assert ask("GET", f"/contracts/{contract}")["name"] == "bell"
    contract = deployed(ask, send(**form | {"source": "STOP"}))
    assert ask("GET", f"/contracts/{contract}")["name"] == "unnamed"


@pytest.mark.parametrize(
    ("form", "status", "message"),
    [
        ({}, 400, "a deployment needs either example or source"),
        ({"example": "token", "source": "STOP"}, 400, "a deployment needs either example or"),
        ({"example": "bitcoin"}, 422, "there is no example called 'bitcoin'"),
        ({"source": "STOP\nFLY"}, 422, "line 2: unknown instruction 'FLY'"),
        ({"source": "STOP", "name": "x" * 41}, 400, "name must have at most 40 characters"),
        ({"source": "STOP", "fee": 0}, 422, "this deploy needs a fee of at least"),
        ({"source": ["STOP"]}, 400, "source must be a string, not list"),
    ],
)
def test_mistakes_in_a_deployment(send, form, status, message):
    error = send(status, wallet="alice", type="deploy", **form)["error"]
    assert error["message"].startswith(message)


def test_calling_what_is_not_there(send, bob):
    call = {"wallet": "alice", "type": "call", "contract": bob.address}
    assert send(422, **call)["error"]["message"] == "a call needs the address of a contract"
    assert send(400, **call, args="x")["error"]["message"] == "args must be a list"


# -- mining ----------------------------------------------------------------------------


def test_mining_reports_the_effort(ask, bob, charlie):
    found = ask("POST", "/playground/mine", {"miner": "bob", "count": 3})["blocks"]
    assert [block["height"] for block in found] == [4, 5, 6]
    for block in found:
        header = ask("GET", f"/blocks/{block['hash']}")["header"]
        assert header["proposer"] == bob.address
        assert header["nonce"] == block["nonce"]
        assert block["attempts"] == block["nonce"] + 1
        assert block["seconds"] >= 0
    wait_until(lambda: agree(ask))
    (block,) = ask("POST", "/playground/mine", {"node": "C"})["blocks"]
    wait_until(lambda: agree(ask))
    assert ask("GET", f"/blocks/{block['height']}")["header"]["proposer"] == charlie.address
    for count in (0, 31, "3"):
        ask("POST", "/playground/mine", {"count": count}, expected=400)
    ask("POST", "/playground/mine", {"miner": "nobody"}, expected=422)


def test_automatic_mining(ask, monkeypatch, bob):
    monkeypatch.setattr(playground_module, "PRODUCTION_PAUSE", 0.01)
    answer = ask("POST", "/playground/production", {"active": True, "node": "B"})
    assert answer == {"node": "B", "active": True}
    wait_until(lambda: ask("GET", "/status")["height"] >= 6)
    assert [node["producing"] for node in nodes_of(ask).values()] == [False, True, False]
    ask("POST", "/playground/production", {"active": False, "node": "B"})
    assert nodes_of(ask)["B"]["producing"] is False
    wait_until(lambda: agree(ask))
    assert ask("GET", "/blocks/5")["header"]["proposer"] == bob.address
    ask("POST", "/playground/production", {"active": "yes"}, expected=400)


def test_stopping_ends_a_long_search():
    with no_leaked_threads():
        playground = Playground(difficulty=12, port=0)
        playground.start()
        answers = []
        thread = threading.Thread(
            target=lambda: answers.append(playground.mine({"count": 30, "node": None}))
        )
        thread.start()
        wait_until(lambda: playground.members["A"].node.production.attempts > 0)
        started = time.monotonic()
        playground.stop()
        thread.join()
        assert time.monotonic() - started < 2
        assert answers == [{"blocks": []}]


# -- the tamper lab --------------------------------------------------------------------


def test_tampering_works_on_a_copy(ask, charlie):
    before = ask("GET", "/blocks?start=0&limit=100")["blocks"]
    body = {"height": 1, "position": 1, "amount": 5, "recipient": "charlie"}
    answer = ask("POST", "/playground/tamper", body)
    assert [step["title"] for step in answer["steps"]] == [
        "Edit the transaction",
        "Recompute the Merkle root and the state root",
        "Mine the block again",
        "Mine every later block again",
        "Sign the edited transaction with the key of the sender",
    ]
    assert [step["report"]["valid"] for step in answer["steps"]] == [False] * 4 + [True]
    assert [block["hash"] for block in answer["original"]] == [block["hash"] for block in before]
    for step in answer["steps"]:
        assert [block["header"]["height"] for block in step["blocks"]] == [0, 1, 2, 3]
        edited = step["blocks"][1]["transactions"][1]
        assert (edited["transaction"]["amount"], edited["receipt"]) == (5, None)
        assert edited["transaction"]["recipient"] == charlie.address
    first, last = answer["steps"][0]["blocks"], answer["steps"][-1]["blocks"]
    assert [block["on_chain"] for block in first] == [True, False, True, True]
    assert [block["on_chain"] for block in last] == [True, False, False, False]
    assert ask("GET", "/blocks?start=0&limit=100")["blocks"] == before


def test_nobody_can_sign_the_reward(ask):
    answer = ask("POST", "/playground/tamper", {"height": 3, "position": 0, "amount": 9_000})
    assert not any(step["report"]["valid"] for step in answer["steps"])


@pytest.mark.parametrize(
    ("change", "status", "message"),
    [
        ({"height": 0}, 422, "there is no block 0 to edit"),
        ({"height": 99}, 422, "there is no block 99 to edit"),
        ({"position": 9}, 422, "block 1 has no transaction 9"),
        ({"amount": None}, 422, "the edited transaction is the same as the original"),
        ({"amount": -5}, 400, "amount must be between"),
        ({"height": "1"}, 400, "height must be an integer, not str"),
        ({"recipient": "nobody"}, 422, "'nobody' is neither"),
    ],
)
def test_impossible_edits(ask, change, status, message):
    body = {"height": 1, "position": 1, "amount": 5} | change
    error = ask("POST", "/playground/tamper", body, expected=status)["error"]
    assert error["message"].startswith(message)


# -- Proof of Stake --------------------------------------------------------------------


def test_a_playground_with_stakes(alice, bob, charlie):
    with no_leaked_threads(), Playground(consensus="pos", block_time=0.2, port=0) as playground:

        def ask(method, path, body=None, expected=200):
            status, document = request_json(playground.url, method, f"/api{path}", body)
            assert status == expected, document
            return document

        validators = {alice.address, bob.address, charlie.address}
        overview = ask("GET", "/playground")
        schedule = overview["slot_schedule"]
        assert len(schedule) == 5
        assert {turn["proposer"] for turn in schedule} <= validators
        assert [turn["slot"] - schedule[0]["slot"] for turn in schedule] == [0, 1, 2, 3, 4]
        assert schedule[1]["starts_at"] - schedule[0]["starts_at"] == 200
        assert all(node["producing"] for node in overview["nodes"])
        status = ask("GET", "/status")
        assert (status["consensus"], status["retargeting"]) == ("pos", False)

        wait_until(lambda: ask("GET", "/status")["height"] >= 6)
        assert ask("GET", "/validate")["valid"] is True
        for path, body in (("mine", {}), ("production", {"active": True})):
            error = ask("POST", f"/playground/{path}", body, expected=409)["error"]
            assert error["code"] == "cannot_mine"
            assert error["message"].startswith("nobody mines on this chain")

        # Whoever stakes coins becomes a validator, and node A forges for new wallets.
        dora = ask("POST", "/playground/wallets", {"name": "dora"})["address"]
        assert "dora" in playground.members["A"].node.wallets
        form = {"wallet": "alice", "type": "transfer", "recipient": "dora", "amount": 100}
        ask("POST", "/playground/transactions", form)
        wait_until(lambda: ask("GET", f"/accounts/{dora}")["balance"] == 100)
        ask("POST", "/playground/transactions", {"wallet": "dora", "type": "stake", "amount": 90})
        wait_until(lambda: ask("GET", f"/accounts/{dora}")["stake"] == 90)
        ask("POST", "/playground/transactions", {"wallet": "dora", "type": "unstake", "amount": 40})
        wait_until(lambda: ask("GET", f"/accounts/{dora}")["stake"] == 50)


def test_the_default_slots(pos_config):
    playground = Playground(consensus="pos", port=0)
    assert playground.config.target_block_time == 5_000
    assert playground.config.stakes == pos_config.stakes
    playground.stop()
