import threading
import time

import pytest

from blockchain_demo.block import Block
from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.errors import NetworkError, UnreachableError
from blockchain_demo.network import client as client_module
from blockchain_demo.network.client import NodeClient, RemoteError, normalise_url
from test.test_network_support import (
    Network,
    fake_peer,
    hang,
    no_leaked_threads,
    read_request,
    send_json,
)


@pytest.fixture
def network(config):
    with no_leaked_threads():
        network = Network(config)
        yield network
        network.stop()


# -- addresses -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "normalised"),
    [
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
        (" http://LocalHost:8000/ ", "http://localhost:8000"),
        ("https://node.example.org:443", "https://node.example.org"),
        ("http://node.example.org:80", "http://node.example.org"),
        ("http://[::1]:8000", "http://[::1]:8000"),
    ],
)
def test_addresses_have_one_form(written, normalised):
    assert normalise_url(written) == normalised


@pytest.mark.parametrize(
    "url",
    [
        "",
        "127.0.0.1:8000",
        "localhost",
        "ftp://127.0.0.1",
        "file:///etc/passwd",
        "http://",
        "http://127.0.0.1:port",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:8000/api",
        "http://127.0.0.1:8000/?a=b",
        "http://127.0.0.1:8000/#x",
        "http://user:secret@127.0.0.1:8000",
        "http://[::1",
        "http://a b",
        "http://a\r\nX-Header: 1",
        "http://\ud800",
        "http://" + "a" * 300,
    ],
)
def test_other_addresses_are_refused(url):
    with pytest.raises(NetworkError, match=r"is not the address of a node, such as http://127"):
        normalise_url(url)


# -- questions -------------------------------------------------------------------------


def test_a_wallet_can_use_it_as_its_ledger(network, alice, bob):
    node = network.add("A")
    client = NodeClient(node.url)
    payment = alice.transfer(client, bob.address, 30)
    assert payment.chain_id == node.chain.chain_id
    assert payment.sequence == 0
    assert client.submit_transaction(payment) is True
    assert client.submit_transaction(payment) is False
    assert client.next_sequence(alice.address) == 1
    assert client.account(alice.address)["next_sequence"] == 1
    assert client.status()["mempool_size"] == 1
    assert node.chain.pending_transactions() == [payment]


def test_the_configuration_survives_the_journey(network, config):
    assert NodeClient(network.add("A").url).config() == config


def test_blocks_can_be_sent_and_fetched(network, config, alice):
    node = network.add("A")
    other = Blockchain(config)
    blocks = [other.mine_block(alice.address) for _ in range(3)]
    client = NodeClient(node.url)
    assert client.submit_block(blocks[0]) is AddBlockResult.EXTENDED
    assert client.submit_block(blocks[0]) is AddBlockResult.ALREADY_KNOWN
    with pytest.raises(RemoteError, match="is not known") as caught:
        client.submit_block(blocks[2])
    assert (caught.value.status, caught.value.code) == (422, "unknown_parent")
    assert client.submit_block(blocks[1]) is AddBlockResult.EXTENDED
    assert client.sync([node.chain.genesis.hash]) == blocks[:2]
    assert client.sync(node.chain.locator()) == []


def test_the_chain_id_is_asked_only_once():
    questions = []

    def answer(connection):
        questions.append(read_request(connection))
        send_json(connection, {"chain_id": "test-1"})

    with fake_peer(answer) as url:
        client = NodeClient(url)
        assert [client.chain_id, client.chain_id] == ["test-1", "test-1"]
    assert questions == [("GET", "/api/status", None)]


def test_paths_work_with_and_without_the_prefix(network):
    client = NodeClient(network.add("A").url)
    assert client.get("/config") == client.get("/api/config")


def test_a_refusal_keeps_the_words_of_the_node(network, alice, bob):
    client = NodeClient(network.add("A").url)
    with pytest.raises(RemoteError) as caught:
        client.submit_transaction(alice.transfer(client, bob.address, 5_000))
    assert str(caught.value) == (
        "the sender has 1000 coins, 0 of them committed to pending transactions, and needs 5000"
    )
    assert (caught.value.status, caught.value.code) == (422, "invalid_transaction")


# -- trouble ---------------------------------------------------------------------------


def test_nobody_at_home():
    with fake_peer(hang) as url:
        pass
    with pytest.raises(UnreachableError, match=f"there is no node at {url}; is it running"):
        NodeClient(url).status()


def test_the_proxy_of_the_environment_is_not_used(network, monkeypatch):
    node = network.add("A")
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    assert NodeClient(node.url).status()["name"] == "A"


def test_a_peer_that_never_answers():
    with fake_peer(hang) as url:
        started = time.monotonic()
        with pytest.raises(UnreachableError, match=r"did not answer within 0\.2 seconds"):
            NodeClient(url, timeout=0.2).status()
        assert time.monotonic() - started < 2


@pytest.mark.parametrize("start", [b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n", b""])
def test_a_peer_that_answers_one_byte_at_a_time(start):
    """Each byte arrives in time, so the timeout of the socket alone would never end it."""

    def drip(connection):
        connection.sendall(start)
        while True:
            connection.sendall(b"1")
            time.sleep(0.02)

    with fake_peer(drip) as url:
        started = time.monotonic()
        with pytest.raises(NetworkError, match=r"did not answer within 0\.3 seconds"):
            NodeClient(url, timeout=0.3).status()
        assert time.monotonic() - started < 2


@pytest.mark.parametrize("head", [b"HTTP/1.1 200 OK\r\n\r\n", b"HTTP/1.1 500 Oops\r\n\r\n"])
def test_a_peer_that_never_stops_talking(monkeypatch, head):
    monkeypatch.setattr(client_module, "MAX_RESPONSE_SIZE", 1_000_000)
    sent = []

    def flood(connection):
        connection.sendall(head)
        while True:
            connection.sendall(b"0" * 65_536)
            sent.append(65_536)

    with fake_peer(flood) as url, pytest.raises(NetworkError, match="sent more than 1 MB"):
        NodeClient(url).status()
    assert sum(sent) < 20_000_000


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        b"\x00\xff" * 100,
        b"SSH-2.0-OpenSSH_9.6\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello",
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]",
        b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n" + b'{"cut": "off',
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n{}\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" + b"[" * 100_000,
        b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nnot found",
        b"HTTP/1.1 404 Not Found\r\nContent-Length: 11\r\n\r\n" + b'{"error":1}',
        b"HTTP/1.1 200 OK\r\n" + b"X-Header: 1\r\n" * 1_000 + b"\r\n",
        b"HTTP/1.1 200 OK\r\nX-Header: " + b"1" * 100_000,
    ],
)
def test_garbage_is_not_an_answer(answer):
    def reply(connection):
        read_request(connection)
        connection.sendall(answer)

    with fake_peer(reply) as url, pytest.raises(NetworkError) as caught:
        NodeClient(url, timeout=2).status()
    # Hanging up without a word is what a node does while it restarts.
    assert type(caught.value) is (NetworkError if answer else UnreachableError)
    assert str(caught.value).startswith((f"{url} does not answer like", "the connection with"))


def test_redirects_are_not_followed():
    visited = []
    with fake_peer(lambda connection: visited.append(connection)) as elsewhere:

        def redirect(connection):
            read_request(connection)
            head = f"HTTP/1.1 302 Found\r\nLocation: {elsewhere}/\r\nContent-Length: 0\r\n\r\n"
            connection.sendall(head.encode())

        with fake_peer(redirect) as url, pytest.raises(NetworkError, match="with a redirect"):
            NodeClient(url).status()
    assert visited == []


def test_a_message_cannot_control_the_terminal():
    def reply(connection):
        read_request(connection)
        error = {"code": "x\n", "message": "\x1b[2Jnice \ud800try" + "!" * 1_000}
        send_json(connection, {"error": error}, "422 No")

    with fake_peer(reply) as url, pytest.raises(RemoteError) as caught:
        NodeClient(url).status()
    assert str(caught.value) == "?[2Jnice ?try" + "!" * 487
    assert caught.value.code == "x?"


@pytest.mark.parametrize(
    ("ask", "answer"),
    [
        (lambda client: client.chain_id, {"chain_id": 7}),
        (lambda client: client.next_sequence("x"), {"next_sequence": 1.5}),
        (lambda client: client.next_sequence("x"), {}),
        (lambda client: client.config(), {"name": "incomplete"}),
        (lambda client: client.sync([]), {"blocks": "none"}),
        (lambda client: client.sync([]), {"blocks": [None] * 51}),
        (lambda client: client.sync([]), {"blocks": [{"header": {}, "transactions": []}]}),
        (lambda client: client.submit_block(Block.from_dict(BLOCK)), {"result": "eaten"}),
    ],
)
def test_the_content_of_an_answer_is_checked(ask, answer):
    def reply(connection):
        read_request(connection)
        send_json(connection, answer)

    with fake_peer(reply) as url, pytest.raises(NetworkError, match=rf"^{url} sent something"):
        ask(NodeClient(url))


BLOCK = {
    "header": {
        "height": 1,
        "previous_hash": "0" * 64,
        "timestamp": 1,
        "merkle_root": "0" * 64,
        "state_root": "0" * 64,
        "difficulty": 1,
        "proposer": "",
        "message": "",
        "nonce": 0,
        "public_key": "",
        "signature": "",
    },
    "transactions": [],
}


def test_closing_interrupts_a_request_in_another_thread():
    reached = threading.Event()
    problems = []

    def behaviour(connection):
        reached.set()
        hang(connection)

    with fake_peer(behaviour) as url:
        client = NodeClient(url, timeout=60)

        def ask():
            try:
                client.status()
            except NetworkError as error:
                problems.append(error)

        thread = threading.Thread(target=ask)
        thread.start()
        assert reached.wait(5)
        client.close()
        thread.join(5)
        assert not thread.is_alive()
        assert len(problems) == 1
        with pytest.raises(NetworkError, match="the client was closed"):
            client.status()
