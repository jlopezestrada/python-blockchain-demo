import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import replace

import pytest

from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.config import ChainConfig, ConsensusType
from blockchain_demo.errors import MiningError, NetworkError, UnknownParentError
from blockchain_demo.network import node as node_module
from blockchain_demo.network.client import NodeClient, RemoteError
from blockchain_demo.network.node import DisconnectedError, Node
from blockchain_demo.network.server import NodeServer
from blockchain_demo.transaction import TransactionType
from blockchain_demo.wallet import Wallet
from test.test_network_support import (
    Network,
    fake_peer,
    hang,
    no_leaked_threads,
    read_request,
    send_json,
    wait_until,
)


@pytest.fixture
def network(config):
    with no_leaked_threads():
        network = Network(config)
        yield network
        network.stop()


def tips(*nodes):
    return {node.chain.tip.hash for node in nodes}


def status_of(chain, **changes):
    """What an honest node with that chain would say about itself."""
    status = {
        "node_id": "somebody",
        "name": "somebody",
        "genesis_hash": chain.genesis.hash,
        "height": chain.height,
        "tip_hash": chain.tip.hash,
        "total_work": chain.total_work,
    }
    return status | changes


# -- gossip ----------------------------------------------------------------------------


def test_news_travel_from_node_to_node(network, alice, bob, charlie):
    """A and C are not connected: what they learn from each other goes through B."""
    a = network.add("A")
    b = network.add("B", a)
    c = network.add("C", b)
    wait_until(lambda: [len(node.peers()) for node in (a, b, c)] == [1, 2, 1])

    payment = alice.transfer(a.chain, bob.address, 50, fee=2)
    assert a.submit_transaction(payment) is True
    wait_until(lambda: c.chain.pending_transactions() == [payment])

    block = c.mine_once(charlie.address)
    assert block.transactions[1:] == (payment,)
    wait_until(lambda: a.chain.tip == block)
    assert tips(a, b, c) == {block.hash}
    assert a.chain.balance_of(bob.address) == 1_050
    assert a.chain.balance_of(charlie.address) == 1_052
    assert a.chain.pending_transactions() == []


def test_known_news_are_not_repeated(network, alice, bob):
    a = network.add("A")
    payment = alice.transfer(a.chain, bob.address, 1)
    assert a.submit_transaction(payment) is True
    assert a.submit_transaction(payment) is False
    block = a.mine_once(alice.address)
    assert a.submit_block(block) is AddBlockResult.ALREADY_KNOWN


def test_a_new_peer_hears_about_older_pending_transactions(network, alice, bob):
    a = network.add("A")
    payment = alice.transfer(a.chain, bob.address, 50)
    a.submit_transaction(payment)
    b = network.add("B", a)
    wait_until(lambda: b.chain.pending_transactions() == [payment])


@contextmanager
def recording_peer(chain):
    """An honest node, except that it never passes on what it receives."""
    received = []

    def behaviour(connection):
        method, path, body = read_request(connection)
        if method == "POST":
            received.append((path, body))
        send_json(connection, status_of(chain) | {"added": True, "result": "syncing"})

    with fake_peer(behaviour) as url:
        yield url, received


def test_a_peer_does_not_hear_its_own_news(network, config, alice, bob):
    with recording_peer(Blockchain(config)) as (url, received):
        a = network.add("A")
        a.add_peer(url)
        payments = [alice.transfer(a.chain, bob.address, 1, sequence=i) for i in range(3)]
        a.submit_transaction(payments[0])
        # Once this message is through, the introductions are over.
        wait_until(lambda: "/api/transactions" in [path for path, _ in received])
        a.submit_transaction(payments[1], sender=url)
        a.submit_transaction(payments[2])
        wait_until(lambda: received[-1] == ("/api/transactions", payments[2].to_dict()))
        assert ("/api/transactions", payments[1].to_dict()) not in received


def test_a_peer_that_is_behind_is_told_once(network, config, alice):
    """It could ask for the missing blocks, but there is no use in insisting."""
    chain = Blockchain(config)
    chain.mine_block(alice.address)
    with recording_peer(Blockchain(config)) as (url, received):
        a = network.add("A", chain=chain)
        a.add_peer(url)
        seen = a.peers()[0].last_seen
        wait_until(lambda: a.peers()[0].last_seen > seen + 300)  # several polls later
        blocks = [body for path, body in received if path == "/api/blocks"]
        assert blocks == [{"block": chain.tip.to_dict(), "sender": a.url}]


# -- partitions ------------------------------------------------------------------------


def test_a_double_spend_in_a_partition_ends_with_a_reorganisation(network, alice, bob, charlie):
    a = network.add("A")
    b = network.add("B", a)
    c = network.add("C", a, b)
    wait_until(lambda: [len(node.peers()) for node in (a, b, c)] == [2, 2, 2])
    first = b.mine_once(charlie.address)
    wait_until(lambda: tips(a, b, c) == {first.hash})

    a.connected = False
    to_bob = alice.transfer(a.chain, bob.address, 900)
    to_charlie = alice.transfer(b.chain, charlie.address, 900)
    assert to_bob.sequence == to_charlie.sequence == 0
    a.submit_transaction(to_bob)
    b.submit_transaction(to_charlie)
    dropped = a.mine_once(bob.address)
    kept = [b.mine_once(charlie.address), b.mine_once(charlie.address)]
    wait_until(lambda: c.chain.tip == kept[1])
    assert a.chain.tip == dropped
    assert a.chain.balance_of(bob.address) == 1_000 + 900 + 50
    assert c.chain.balance_of(bob.address) == 1_000

    a.connected = True
    wait_until(lambda: tips(a, b, c) == {kept[1].hash})
    assert a.chain.chain == [a.chain.genesis, first, *kept]
    assert a.chain.side_blocks() == [dropped]
    assert a.chain.balance_of(bob.address) == 1_000
    assert a.chain.balance_of(charlie.address) == 1_000 + 900 + 3 * 50
    # The payment to Bob cannot wait for another block: its sequence number is used.
    assert a.chain.find_transaction(to_bob.hash) is None
    assert a.chain.pending_transactions() == []
    assert a.chain.is_chain_valid()


def test_the_longer_side_wins_whoever_was_cut_off(network, alice, bob):
    """B does not ask for a minute, so A has to notice that B is behind and tell it."""
    a = network.add("A", poll_interval=60)
    b = network.add("B", a, poll_interval=60)
    wait_until(lambda: len(a.peers()) == 1)
    a.connected = False
    lost = b.mine_once(bob.address)
    kept = [a.mine_once(alice.address) for _ in range(3)]
    a.connected = True
    wait_until(lambda: b.chain.tip == kept[-1])
    assert b.chain.side_blocks() == [lost]


def test_a_disconnected_node_still_serves_its_own_users(network, alice, bob):
    a = network.add("A")
    b = network.add("B", a)
    wait_until(lambda: len(a.peers()) == 1)
    a.connected = False
    payment = alice.transfer(a.chain, bob.address, 5)
    block = b.mine_once(bob.address)
    user, peer = NodeClient(a.url), NodeClient(a.url, sender=b.url)

    assert user.status()["connected"] is False
    assert user.submit_transaction(payment) is True
    for refused in (
        peer.status,
        lambda: peer.submit_transaction(payment),
        lambda: user.submit_block(block, b.url),
        lambda: user.sync(b.chain.locator()),
        lambda: user.post("/peers", {"url": b.url}),
    ):
        with pytest.raises(RemoteError, match="disconnected from the network") as caught:
            refused()
        assert caught.value.status == 409
    with pytest.raises(DisconnectedError):
        a.sync_with(b.url)
    wait_until(lambda: b.peers()[0].failures >= 2)
    assert b.chain.pending_transactions() == []

    a.connected = True
    wait_until(lambda: b.chain.pending_transactions() == [payment])
    wait_until(lambda: a.chain.tip == block)
    wait_until(lambda: b.peers()[0].failures == 0)


def test_a_message_to_a_disconnected_peer_is_a_failure(network, alice, bob):
    a = network.add("A", poll_interval=60)
    b = network.add("B", a, poll_interval=60)
    wait_until(lambda: len(a.peers()) == 1)
    a.connected = False
    b.submit_transaction(alice.transfer(b.chain, bob.address, 1))
    wait_until(lambda: b.peers()[0].failures == 1)


# -- synchronisation -------------------------------------------------------------------


@pytest.fixture(scope="module")
def long_chain(config, alice):
    """A chain of 120 blocks: more than two answers to a synchronisation request."""
    chain = Blockchain(config)
    for _ in range(120):
        chain.mine_block(alice.address)
    return chain


def copy_of(chain, height):
    copy = Blockchain(chain.config)
    for block in chain.chain[1 : height + 1]:
        copy.add_block(block)
    return copy


def test_a_node_that_joins_late_catches_up_by_itself(network, long_chain):
    a = network.add("A", chain=long_chain)
    late = network.add("late", a)
    wait_until(lambda: late.chain.tip == a.chain.tip, timeout=30)
    assert late.chain.chain == long_chain.chain


def test_blocks_arrive_in_batches_of_fifty(network, long_chain):
    a = network.add("A", chain=long_chain)
    late = network.add("late", start=False)
    sizes = []
    add_block = late.chain.add_block
    ask = NodeClient(a.url).sync
    assert len(ask(late.chain.locator())) == 50
    late.chain.add_block = lambda block: sizes.append(block.height) or add_block(block)
    assert late.sync_with(a.url) == 120
    assert sizes == list(range(1, 121))
    assert late.sync_with(a.url) == 0


def test_whoever_catches_up_tells_the_others(network, config, long_chain, alice, bob):
    """Without waiting for the next poll, which is a minute away."""
    a = network.add("A", chain=long_chain)
    with recording_peer(Blockchain(config)) as (url, received):
        b = network.add("B", poll_interval=60)
        b.add_peer(url)
        # Once this message is through, the first poll is over.
        b.submit_transaction(alice.transfer(b.chain, bob.address, 1))
        wait_until(lambda: "/api/transactions" in [path for path, _ in received])
        b.sync_with(a.url)
        wait_until(lambda: "/api/blocks" in [path for path, _ in received])
    assert received[-1] == ("/api/blocks", {"block": long_chain.tip.to_dict(), "sender": b.url})


def test_a_long_branch_replaces_another_one(network, long_chain, bob):
    """The first fifty blocks of the better branch have less work than our own chain."""
    chain = copy_of(long_chain, 30)
    for _ in range(80):
        chain.mine_block(bob.address)
    a = network.add("A", chain=long_chain)
    b = network.add("B", chain=chain, start=False)
    assert (a.chain.height, b.chain.height) == (120, 110)
    assert b.sync_with(a.url) == 90
    assert b.chain.tip == a.chain.tip
    assert len(b.chain.side_blocks()) == 80


def test_an_interrupted_synchronisation_can_go_on(network, long_chain, bob):
    """The first batch is known already, and nothing in it is new."""
    chain = copy_of(long_chain, 30)
    for _ in range(80):
        chain.mine_block(bob.address)
    for block in long_chain.chain[31:85]:
        assert chain.add_block(block) is AddBlockResult.SIDE_BRANCH
    a = network.add("A", chain=long_chain)
    b = network.add("B", chain=chain, start=False)
    assert b.sync_with(a.url) == 120 - 84
    assert b.chain.tip == a.chain.tip


def test_a_block_with_an_unknown_parent_makes_the_node_ask_its_sender(network, long_chain):
    a = network.add("A", chain=long_chain)
    b = network.add("B")
    with pytest.raises(UnknownParentError):
        b.submit_block(long_chain.tip)
    assert NodeClient(b.url).submit_block(long_chain.tip, sender=a.url) is None
    wait_until(lambda: b.chain.tip == long_chain.tip, timeout=30)
    assert [peer.url for peer in b.peers()] == [a.url]


# -- peers -----------------------------------------------------------------------------


def test_the_link_works_in_both_directions(network):
    a = network.add("A")
    b = network.add("B")
    assert b.add_peer(a.url + "/") is True
    assert b.add_peer(a.url) is False
    wait_until(lambda: a.peers() and a.peers()[0].url == b.url)
    (peer,) = b.peers()
    assert (peer.url, peer.name, peer.height, peer.failures) == (a.url, "A", 0, 0)
    assert peer.tip_hash == a.chain.tip.hash
    assert abs(peer.last_seen - time.time() * 1_000) < 10_000
    assert b.remove_peer(a.url) is True
    assert b.remove_peer(a.url) is False
    assert b.peers() == []


def test_a_node_is_not_its_own_peer(network):
    a = network.add("A")
    for url in (a.url, a.url.replace("127.0.0.1", "localhost")):
        with pytest.raises(NetworkError, match="is this node itself"):
            a.add_peer(url)
    assert a.peers() == []


def test_an_unusual_name_does_not_put_the_peers_off(network):
    a = network.add("A")
    # Python stands for a byte that is not text in the command line with half a character.
    b = network.add("caf\udce9 " + "x" * 100)
    assert b.name == "caf? " + "x" * 59
    a.add_peer(b.url)
    assert [peer.name for peer in a.peers()] == [b.name]


def test_the_same_peer_under_another_address_is_not_added(network):
    a = network.add("A")
    b = network.add("B", a)
    assert b.add_peer(a.url.replace("127.0.0.1", "localhost")) is False
    assert len(b.peers()) == 1


def test_another_configuration_is_refused_and_named(network, config, alice, bob):
    a = network.add("A")
    changed = replace(config, leading_zeros=2, name="other")
    b = network.add("B", config=changed)
    with pytest.raises(NetworkError) as caught:
        b.add_peer(a.url)
    assert str(caught.value) == (
        f"{a.url} belongs to another network: the peer uses name 'test', this node uses 'other';"
        " the peer uses leading_zeros 1, this node uses 2"
    )
    c = network.add("C", config=replace(config, allocations={alice.address: 1}))
    with pytest.raises(NetworkError, match=r"another network: the peer has other allocations$"):
        c.add_peer(a.url)
    with pytest.raises(RemoteError, match="the peer uses leading_zeros 2, this node uses 1"):
        NodeClient(a.url).post("/peers", {"url": b.url})
    assert a.peers() == b.peers() == c.peers() == []


def test_the_number_of_peers_is_limited(network, monkeypatch):
    monkeypatch.setattr(node_module, "MAX_PEERS", 1)
    a, b, c = network.add("A"), network.add("B"), network.add("C")
    c.add_peer(a.url)
    with pytest.raises(NetworkError, match="already has 1 peers"):
        c.add_peer(b.url)


def test_only_chosen_peers_are_kept_while_they_fail(network, config):
    a = network.add("A")
    chosen = network.add("chosen")
    announced = network.add("announced")
    a.add_peer(chosen.url)
    a.add_peer(announced.url, permanent=False)
    for name in ("chosen", "announced"):
        network.servers[name].stop()
    wait_until(lambda: [peer.url for peer in a.peers()] == [chosen.url])
    wait_until(lambda: a.peers()[0].failures > node_module.MAX_FAILURES)

    # The operator starts it again on the same port, with an empty chain.
    chosen.stop()
    block = a.mine_once(Wallet.from_demo_name("bob").address)
    returned = Node(Blockchain(config), name="returned", poll_interval=0.05)
    server = NodeServer(returned, port=network.servers["chosen"].port)
    try:
        server.start()
        returned.start()
        wait_until(lambda: returned.chain.tip == block)
        wait_until(lambda: a.peers()[0].failures == 0)
        assert a.peers()[0].name == "returned"
    finally:
        returned.stop()
        server.stop()


def test_a_slow_peer_delays_nobody_else(network, config, alice, bob):
    """It says who it is and then never answers again."""
    honest = Blockchain(config)

    def behaviour(connection):
        _, path, _ = read_request(connection)
        if path == "/api/status" and not stuck.is_set():
            send_json(connection, status_of(honest))
        else:
            hang(connection)

    stuck = threading.Event()
    with fake_peer(behaviour) as url:
        a = network.add("A", timeout=60)
        a.add_peer(url)
        stuck.set()
        b = network.add("B", a)
        started = time.monotonic()
        payment = alice.transfer(a.chain, bob.address, 1)
        a.submit_transaction(payment)
        block = a.mine_once(alice.address)
        assert time.monotonic() - started < 2
        wait_until(lambda: b.chain.tip == block, timeout=5)
        started = time.monotonic()
        a.stop()
        assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"node_id": None}, "sent an unusable status: node_id must be a string"),
        ({"genesis_hash": "x"}, "genesis_hash must be 64 lowercase hex"),
        ({"height": 1.5}, "height must be an integer"),
        ({"total_work": -1}, "total_work must be between"),
        ({"tip_hash": "\ud800" * 64}, "tip_hash must be 64"),
        ({"name": "x" * 65}, "name must have at most 64"),
        ({"genesis_hash": "0" * 64}, "sent something unusable: chain configuration is missing"),
    ],
)
def test_a_peer_with_a_nonsensical_status_is_refused(network, chain, change, message):
    def behaviour(connection):
        read_request(connection)
        send_json(connection, status_of(chain, **change))

    a = network.add("A")
    with fake_peer(behaviour) as url, pytest.raises(NetworkError, match=message):
        a.add_peer(url)


def test_a_liar_is_found_out_and_forgotten(network, chain, alice, bob):
    """It claims to have enormous work, and backs it up with a stolen reward."""
    block = chain.mine_block(alice.address)
    forged = replace(block, header=replace(block.header, proposer=bob.address))

    def behaviour(connection):
        _, path, _ = read_request(connection)
        answers = {
            "/api/status": status_of(chain, total_work=2**255),
            "/api/sync": {"start": 1, "blocks": [forged.to_dict()]},
        }
        send_json(connection, answers.get(path, {"added": True}))

    a = network.add("A", poll_interval=60)
    b = network.add("B", a)
    with fake_peer(behaviour) as url:
        with pytest.raises(NetworkError, match=f"^{url} sent an invalid block: the block hash"):
            b.sync_with(url)
        assert b.add_peer(url, permanent=False) is True
        wait_until(lambda: [peer.url for peer in b.peers()] == [a.url])
    assert (a.chain.height, b.chain.height) == (0, 0)


def test_a_peer_that_repeats_itself_does_not_keep_us_busy(network, config, alice):
    honest = Blockchain(config)
    block = honest.mine_block(alice.address)
    questions = []

    def behaviour(connection):
        questions.append(read_request(connection)[2]["locator"])
        send_json(connection, {"start": 1, "blocks": [block.to_dict()]})

    a = network.add("A")
    with fake_peer(behaviour) as url:
        assert a.sync_with(url) == 1
    assert len(questions) == 2


def test_an_unexpected_error_does_not_end_the_conversation(network, alice, monkeypatch, caplog):
    a = network.add("A")
    b = network.add("B", a)
    compare, problems = b._compare, [ZeroDivisionError("bug")]

    def fragile(peer):
        if problems:
            raise problems.pop()
        compare(peer)

    monkeypatch.setattr(b, "_compare", fragile)
    with caplog.at_level(logging.ERROR):
        wait_until(lambda: not problems)
        block = a.mine_once(alice.address)
        wait_until(lambda: b.chain.tip == block)
    assert [record.message for record in caplog.records] == [
        f"Unexpected problem while talking to {a.url}"
    ]


def test_addresses_of_a_node_that_listens_everywhere(config):
    """It does not know its address, but each connection shows one that works."""
    with no_leaked_threads():
        a = Node(Blockchain(config), name="A")
        servers = [NodeServer(a, port=0)]
        b = Node(Blockchain(config), name="B")
        servers.append(NodeServer(b, "0.0.0.0", 0))
        assert b.url is None
        assert servers[1].url == f"http://127.0.0.1:{b.port}"
        for server in servers:
            server.start()
        a.start()
        b.start()
        b.add_peer(a.url)
        wait_until(lambda: [peer.url for peer in a.peers()] == [servers[1].url])
        for node in (a, b):
            node.stop()
        for server in servers:
            server.stop()


# -- production ------------------------------------------------------------------------


def test_mining_reports_its_progress(network, alice):
    a = network.add("A")
    idle = a.production
    assert (idle.active, idle.miner, idle.height, idle.attempts) == (False, None, None, 0)
    seen = []
    block = a.mine_once(alice.address, seen.append)
    assert seen[-1].found
    assert (seen[-1].nonce, seen[-1].attempts) == (block.nonce, block.nonce + 1)
    after = a.production
    assert (after.active, after.miner, after.height) == (False, alice.address, 1)
    assert after.attempts == block.nonce + 1


def test_a_search_is_abandoned_when_somebody_else_is_faster(config, clock, alice, bob):
    """With a clock that stands still, the search takes the same attempts in every run."""
    hard = replace(config, leading_zeros=5)
    rival = Blockchain(hard, clock=clock).mine_block(bob.address)
    node = Node(Blockchain(hard, clock=clock))
    progress = []

    def interfere(report):
        progress.append(report)
        if len(progress) == 1:
            node.submit_block(rival)

    assert node.mine_once(alice.address, interfere) is None
    assert [report.attempts for report in progress] == [20_000, 40_000]
    assert node.chain.tip == rival


def test_continuous_mining_can_be_switched_on_and_off(network, alice, bob):
    a = network.add("A")
    a.start_production(alice.address)
    assert a.production.active
    wait_until(lambda: a.chain.height >= 3)
    a.start_production(bob.address, pause=60)
    wait_until(lambda: a.chain.tip.proposer == bob.address)
    started = time.monotonic()
    a.stop_production()
    assert time.monotonic() - started < 2
    assert not a.production.active
    height = a.chain.height
    assert {block.proposer for block in a.chain.chain[1:height]} == {alice.address}
    a.stop_production()


@pytest.mark.parametrize("miner", [None, "", "alice"])
def test_mining_needs_an_address(network, miner):
    a = network.add("A")
    with pytest.raises(MiningError, match="needs the address of an account"):
        a.start_production(miner)
    assert not a.production.active


def test_validators_forge_when_it_is_their_turn(network, alice, bob, charlie):
    config = ChainConfig(
        name="fast",
        consensus=ConsensusType.PROOF_OF_STAKE,
        target_block_time=100,
        allocations={alice.address: 100},
        stakes={alice.address: 10, bob.address: 10},
    )
    a = network.add("A", config=config, wallets={"alice": alice})
    b = network.add("B", a, config=config, wallets={"bob": bob})
    for node in (a, b):
        node.start_production()
        with pytest.raises(MiningError, match="uses Proof of Stake"):
            node.mine_once(alice.address)
    wait_until(
        lambda: {block.proposer for block in a.chain.chain[1:]} == {alice.address, bob.address}
    )
    a.stop_production()
    b.stop_production()
    wait_until(lambda: len(tips(a, b)) == 1)
    assert a.chain.is_chain_valid()
    with pytest.raises(MiningError, match="needs the wallet of a validator"):
        network.add("C", config=config).start_production()


def test_a_problem_does_not_stop_the_production(network, alice, monkeypatch, caplog):
    a = network.add("A")
    mine, problems = a.chain.mine_block, [MiningError("no coffee")]

    def moody(*args, **options):
        if problems:
            raise problems.pop()
        return mine(*args, **options)

    monkeypatch.setattr(a.chain, "mine_block", moody)
    monkeypatch.setattr("blockchain_demo.network.production.ERROR_PAUSE", 0.01)
    with caplog.at_level(logging.WARNING):
        a.start_production(alice.address, pause=60)
        wait_until(lambda: a.chain.height == 1)
    assert "No block could be produced: no coffee" in caplog.text


# -- the end ---------------------------------------------------------------------------


def test_stopping_interrupts_everything(config, alice):
    """Mining, waiting for an answer and waiting for work: nothing outlives the node."""
    reached = threading.Event()
    results = []

    def behaviour(connection):
        reached.set()
        hang(connection)

    with fake_peer(behaviour) as url, no_leaked_threads():
        node = Node(Blockchain(replace(config, leading_zeros=12)), timeout=60)
        server = NodeServer(node, port=0)
        server.start()
        node.start()
        node.start_production(alice.address)

        def connect():
            with pytest.raises(NetworkError):
                node.add_peer(url)
            results.append("add_peer")

        threads = [
            threading.Thread(target=connect),
            threading.Thread(target=lambda: results.append(node.mine_once(alice.address))),
        ]
        for thread in threads:
            thread.start()
        assert reached.wait(5)
        wait_until(lambda: node.production.attempts > 0)
        started = time.monotonic()
        node.stop()
        server.stop()
        for thread in threads:
            thread.join()
        assert time.monotonic() - started < 2
        assert sorted(results, key=str) == [None, "add_peer"]
        assert node.chain.height == 0

    node.stop()  # again, which does nothing
    server.stop()
    with pytest.raises(NetworkError, match="the node was stopped"):
        node.start()
    with pytest.raises(NetworkError, match="the node was stopped"):
        node.add_peer("http://127.0.0.1:1")
    with pytest.raises(MiningError, match="the node was stopped"):
        node.start_production(alice.address)


def test_a_coinbase_cannot_be_gossiped(network, alice):
    a = network.add("A")
    reward = a.mine_once(alice.address).transactions[0]
    assert reward.type is TransactionType.COINBASE
    with pytest.raises(RemoteError, match="only the producer of a block can create coins"):
        NodeClient(a.url).submit_transaction(reward)
