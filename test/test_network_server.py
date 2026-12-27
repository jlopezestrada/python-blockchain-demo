import json
import logging
import socket
import threading
import time
from contextlib import suppress
from http.client import HTTPConnection

import pytest

import blockchain_demo
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.errors import NetworkError
from blockchain_demo.network import api
from blockchain_demo.network import server as server_module
from blockchain_demo.network.node import Node
from blockchain_demo.network.playground import Playground
from blockchain_demo.network.server import NodeServer, web_files
from test.test_network_support import Network, no_leaked_threads, request, request_json, wait_until

JSON = {"Content-Type": "application/json"}


@pytest.fixture(scope="module")
def url(config, alice):
    """One server for all the hostile requests: it has to survive every one of them."""
    with no_leaked_threads():
        network = Network(config)
        node = network.add("A")
        node.mine_once(alice.address)
        contract = alice.deploy(node.chain, "c", (("STOP",),))
        node.submit_transaction(contract)
        node.mine_once(alice.address)
        yield node.url
        assert request_json(node.url, "GET", "/api/status")[1]["height"] == 2
        network.stop()


@pytest.fixture(scope="module")
def playground_url():
    with no_leaked_threads(), Playground(difficulty=1, port=0) as playground:
        yield playground.url
        assert request_json(playground.url, "GET", "/api/status")[1]["height"] == 3


def raw(url, data, *, close=True):
    """Send bytes as they are and return everything that comes back."""
    host, _, port = url.removeprefix("http://").partition(":")
    with socket.create_connection((host, int(port)), timeout=10) as connection:
        connection.sendall(data)
        if close:
            connection.shutdown(socket.SHUT_WR)
        answer = b""
        while chunk := connection.recv(65_536):
            answer += chunk
        return answer


# -- hostile bodies --------------------------------------------------------------------

NODE_POSTS = ["/api/transactions", "/api/peers", "/api/sync", "/api/blocks"]
PLAYGROUND_POSTS = [
    "/api/playground/wallets",
    "/api/playground/transactions",
    "/api/playground/mine",
    "/api/playground/production",
    "/api/playground/nodes/A",
    "/api/playground/tamper",
]


@pytest.fixture(params=[*NODE_POSTS, "dry-run", *PLAYGROUND_POSTS])
def post_route(request, url, playground_url):
    """The server and the path of every route that accepts a document."""
    if request.param == "dry-run":
        contracts = request_json(url, "GET", "/api/contracts")[1]["contracts"]
        return url, f"/api/contracts/{contracts[0]['address']}/dry-run"
    return (playground_url if "playground" in request.param else url), request.param


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "",
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/jsonp",
        "text/plain; application/json",
    ],
)
def test_only_json_is_accepted(post_route, content_type):
    server, path = post_route
    headers = {} if content_type is None else {"Content-Type": content_type}
    status, _, content = request(server, "POST", path, b"{}", headers)
    assert status == 415
    assert json.loads(content)["error"]["code"] == "not_json"


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b"\x00\xff\xfe",
        b"NaN",
        b"null",
        b"7",
        b"1.5",
        b'"text"',
        b"[]",
        b"[" * 100_000,
        b'{"a":' * 100_000,
        b"[" * 1_000_000 + b"]" * 1_000_000,
        b'{"surprise": 1}',
        b'{"\\ud800": "\\udfff"}',
        b"9" * 10_000,
        json.dumps({f"key {i}": i for i in range(50_000)}).encode(),
    ],
    ids=lambda body: f"{body[:12]!r}x{len(body)}",
)
def test_nonsense_is_a_bad_request(post_route, body):
    server, path = post_route
    status, document = request_json(server, "POST", path, body)
    assert status == 400
    assert document["error"]["code"] == "bad_request"
    assert 0 < len(document["error"]["message"]) <= 1_000


def test_an_oversized_body_is_refused(post_route):
    server, path = post_route
    for size in (server_module.MAX_BODY_SIZE + 1, 3 * server_module.MAX_BODY_SIZE):
        status, document = request_json(server, "POST", path, b" " * size)
        assert (status, document["error"]["code"]) == (413, "too_large")
        assert document["error"]["message"] == "a request can have at most 2 MB"


ADDRESS = "BJr8CdtjSn4wvAAoFNF9ukAapAXgiWshwD"
HASH = "0" * 64
TRANSACTION = {
    "type": "transfer",
    "chain_id": "test",
    "sender": ADDRESS,
    "recipient": ADDRESS,
    "amount": 1,
    "fee": 0,
    "sequence": 0,
    "timestamp": 0,
    "data": {},
    "public_key": "",
    "signature": "",
}
HEADER = {
    "height": 1,
    "previous_hash": HASH,
    "timestamp": 1,
    "merkle_root": HASH,
    "state_root": HASH,
    "difficulty": 1,
    "proposer": ADDRESS,
    "message": "",
    "nonce": 0,
    "public_key": "",
    "signature": "",
}


def nested(depth):
    return {} if depth == 0 else {"x": nested(depth - 1)}


WRONG_TRANSACTIONS = [
    {"amount": 1.0},
    {"amount": -1},
    {"amount": True},
    {"amount": "1"},
    {"amount": 2**53},
    {"amount": None},
    {"fee": 0.5},
    {"sequence": [0]},
    {"sender": 5},
    {"sender": "\ud800"},
    {"recipient": "x" * 10_000},
    {"type": "gift"},
    {"type": ["transfer"]},
    {"data": []},
    {"data": {"memo": 1.5}},
    {"data": nested(500)},
    {"data": {"memo": "x" * 20_000}},
    {"chain_id": "x" * 100},
    {"signature": 1},
    {"extra": 1},
]
WRONG_HEADERS = [
    {"height": 1.0},
    {"height": -1},
    {"difficulty": 0},
    {"nonce": 2**64},
    {"previous_hash": "0" * 63},
    {"previous_hash": "G" * 64},
    {"merkle_root": None},
    {"message": "\udfff"},
    {"message": "x" * 101},
    {"proposer": 1},
    {"signature": "xyz"},
    {"extra": 1},
]
WRONG_BODIES = [
    *(("/api/transactions", TRANSACTION | change) for change in WRONG_TRANSACTIONS),
    *(
        ("/api/blocks", {"block": {"header": HEADER | change, "transactions": []}})
        for change in WRONG_HEADERS
    ),
    *(
        ("/api/blocks", {"block": {"header": HEADER, "transactions": [TRANSACTION | change]}})
        for change in WRONG_TRANSACTIONS
    ),
    ("/api/blocks", {"block": None}),
    ("/api/blocks", {"block": []}),
    ("/api/blocks", {"block": {"header": HEADER, "transactions": {}}}),
    ("/api/blocks", {"block": {"header": HEADER, "transactions": []}, "sender": 5}),
    ("/api/blocks", {"block": {"header": HEADER, "transactions": []}, "sender": "\ud800"}),
    ("/api/sync", {"locator": HASH}),
    ("/api/sync", {"locator": [1]}),
    ("/api/sync", {"locator": [HASH] * 201}),
    ("/api/sync", {"locator": ["\ud800" * 64]}),
    ("/api/sync", {"locator": [[[]]]}),
    ("/api/peers", {"url": 1}),
    ("/api/peers", {"url": "\ud800"}),
    ("/api/peers", {"url": "x" * 201}),
    ("/api/peers", {"url": None}),
]


@pytest.mark.parametrize(("path", "body"), WRONG_BODIES)
def test_wrong_types_are_a_bad_request(url, path, body):
    status, document = request_json(url, "POST", path, body)
    assert (status, document["error"]["code"]) == (400, "bad_request")


@pytest.mark.parametrize(
    ("path", "body", "code"),
    [
        ("/api/transactions", TRANSACTION, "invalid_transaction"),
        ("/api/transactions", TRANSACTION | {"data": {"memo": "\ud800"}}, "invalid_transaction"),
        ("/api/blocks", {"block": {"header": HEADER, "transactions": []}}, "unknown_parent"),
        ("/api/peers", {"url": "file:///etc/passwd"}, "peer_not_accepted"),
        ("/api/peers", {"url": "http://127.0.0.1:1"}, "peer_not_accepted"),
        (
            "/api/blocks",
            {"block": {"header": HEADER, "transactions": []}, "sender": "http://127.0.0.1:1"},
            "peer_not_accepted",
        ),
    ],
)
def test_well_formed_but_unacceptable(url, path, body, code):
    status, document = request_json(url, "POST", path, body)
    assert (status, document["error"]["code"]) == (422, code)


def test_a_locator_of_another_chain(url):
    status, document = request_json(url, "POST", "/api/sync", {"locator": [HASH]})
    assert (status, document["error"]["code"]) == (409, "no_common_block")


# -- hostile HTTP ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "head",
    [
        "Content-Length: -1",
        "Content-Length: +2",
        "Content-Length: 0x2",
        "Content-Length: two",
        "Content-Length: 99999999999999999999",
        "Content-Length: 2\r\nContent-Length: 3",
        "Transfer-Encoding: chunked",
        "Content-Length: 2\r\nTransfer-Encoding: chunked",
    ],
)
def test_ambiguous_sizes_end_the_connection(url, head):
    """Two readers that disagree about the size would see different requests."""
    lines = (
        f"POST /api/sync HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n{head}\r\n\r\n"
    )
    answer = raw(url, lines.encode() + b"{}" + b"GET /api/status HTTP/1.1\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 400 ")
    assert answer.count(b"HTTP/1.1") == 1
    assert b"\r\nConnection: close\r\n" in answer


def test_a_gigantic_body_is_not_even_read(url):
    head = "POST /api/sync HTTP/1.1\r\nHost: x\r\nContent-Length: 999999999999\r\n\r\n"
    assert raw(url, head.encode(), close=False).startswith(b"HTTP/1.1 413 ")


@pytest.mark.parametrize(
    "data",
    [
        b"nonsense\r\n\r\n",
        b"GET /api/status\r\n\r\n",
        b"GET /api/status HTTP/9.9\r\n\r\n",
        b"GET /api/status HTTP/1.1 extra\r\n\r\n",
        b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n",
        b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n",
        b"GET / HTTP/1.1\r\n" + b"X-Header: 1\r\n" * 200 + b"\r\n",
        b"GET / HTTP/1.1\r\nX-Header: " + b"a" * 70_000 + b"\r\n\r\n",
    ],
)
def test_what_is_not_http_gets_a_json_error(url, data):
    head, _, content = raw(url, data).partition(b"\r\n\r\n")
    assert b"400" in head.splitlines()[0]
    assert b"Content-Type: application/json" in head
    assert json.loads(content)["error"]["code"] == "bad_request"


def test_a_request_that_breaks_off_is_ignored(url):
    head = b"POST /api/sync HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n"
    assert raw(url, head + b"{") == b""


def test_silent_clients_are_cut_off(config, monkeypatch):
    monkeypatch.setattr(server_module._Handler, "timeout", 0.1)
    monkeypatch.setattr(server_module, "BODY_TIMEOUT", 0.3)
    with no_leaked_threads():
        network = Network(config)
        url = network.add("A").url
        started = time.monotonic()
        assert raw(url, b"", close=False) == b""
        assert raw(url, b"GET /api/st", close=False) == b""
        assert raw(url, b"POST / HTTP/1.1\r\nContent-Length: 9\r\n\r\n", close=False) == b""

        host, port = url.removeprefix("http://").split(":")
        with socket.create_connection((host, int(port)), timeout=5) as connection:
            connection.sendall(b"POST /api/sync HTTP/1.1\r\nContent-Length: 1000\r\n\r\n")
            with suppress(OSError):  # when the server has had enough
                while time.monotonic() - started < 5:
                    connection.sendall(b" ")  # never silent for long, but never done either
                    time.sleep(0.02)
        assert time.monotonic() - started < 5
        network.stop()


def test_there_is_a_limit_of_connections(config, monkeypatch):
    monkeypatch.setattr(server_module, "MAX_CONNECTIONS", 2)
    with no_leaked_threads():
        network = Network(config)
        url = network.add("A").url
        host, port = url.removeprefix("http://").split(":")
        idle = [socket.create_connection((host, int(port))) for _ in range(2)]
        http = network.servers["A"]._http
        wait_until(lambda: len(http._active) == 2)
        assert raw(url, b"", close=False) == b""
        for connection in idle:
            connection.close()
        wait_until(lambda: not http._active)
        assert request_json(url, "GET", "/api/status")[0] == 200
        network.stop()


# -- addresses and methods -------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api",
        "/api/",
        "/api/nothing",
        "/api/status/",
        "/api//status",
        "/api/blocks/1/2",
        "/api/transactions/x/y",
        "/nothing",
        "/api/playground",
        f"/api/transactions/{HASH}",
        f"/api/transactions/{HASH}/proof",
        f"/api/blocks/{HASH}",
        "/api/blocks/99",
        f"/api/contracts/{ADDRESS}",
    ],
)
def test_unknown_addresses(url, path):
    status, document = request_json(url, "GET", path)
    assert (status, document["error"]["code"]) == (404, "not_found")


@pytest.mark.parametrize("path", ["/api/blocks/-1", "/api/blocks/x", "/api/blocks/%E2%85%A7"])
def test_what_cannot_be_a_block(url, path):
    status, document = request_json(url, "GET", path)
    assert (status, document["error"]["code"]) == (400, "bad_request")


def test_the_missing_playground_is_explained(url):
    status, document = request_json(url, "POST", "/api/playground/mine", {})
    assert status == 404
    assert document["error"]["message"] == (
        "this node has no playground; `python main.py web` starts one"
    )


@pytest.mark.parametrize(
    ("method", "path", "allowed"),
    [
        ("POST", "/api/status", "GET"),
        ("GET", "/api/sync", "POST"),
        ("DELETE", "/api/blocks", "GET, POST"),
        ("PUT", "/api/transactions", "POST"),
        ("PATCH", "/api/peers", "GET, POST"),
        ("OPTIONS", "/api/transactions", "POST"),
        ("HEAD", "/api/transactions", "POST"),
        ("BREW", "/api/transactions", "POST"),
        ("POST", "/", "GET"),
        ("DELETE", "/index.html", "GET"),
    ],
)
def test_wrong_methods(url, method, path, allowed):
    status, headers, content = request(url, method, path)
    assert status == 405
    assert headers["Allow"] == allowed
    if method != "HEAD":
        assert json.loads(content)["error"]["code"] == "method_not_allowed"


@pytest.mark.parametrize(
    "query", ["limit=0", "limit=101", "limit=x", "limit=1.5", "start=-1", "limit=", "start=%C2%B2"]
)
def test_wrong_queries(url, query):
    status, document = request_json(url, "GET", f"/api/blocks?{query}")
    assert (status, document["error"]["code"]) == (400, "bad_request")


def test_too_many_query_fields(url):
    status, _ = request_json(url, "GET", "/api/blocks?" + "&".join("a=1" for _ in range(20)))
    assert status == 400


# -- files -----------------------------------------------------------------------------


def test_the_web_files_are_served(url):
    files = web_files()
    assert {"/", "/index.html", "/app.js", "/styles.css"} <= files.keys()
    types = {
        "html": "text/html; charset=utf-8",
        "js": "text/javascript; charset=utf-8",
        "css": "text/css; charset=utf-8",
    }
    for path, file in files.items():
        status, headers, content = request(url, "GET", path)
        assert (status, content) == (200, file.read_bytes())
        suffix = file.name.rpartition(".")[2]
        assert headers["Content-Type"] == types.get(suffix, headers["Content-Type"])
        assert headers["Content-Security-Policy"].startswith("default-src 'self';")
        assert headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    "path",
    [
        "/../server.py",
        "/../../../../../../etc/passwd",
        "/%2e%2e/config.py",
        "/..%2fconfig.py",
        "/..%5cconfig.py",
        "/..\\config.py",
        "/./index.html",
        "/index.html/",
        "/index.html%00.js",
        "/web/index.html",
        "//etc/passwd",
        "/etc/passwd",
        "/C:/Windows/win.ini",
        "/__init__.py",
        "/py.typed",
        "file:///etc/passwd",
        "http://127.0.0.1/../config.py",
        "/api/../index.html",
        "*",
        "",
    ],
)
def test_no_request_can_name_another_file(url, path):
    answer = raw(url, f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
    status = answer.split()[1]
    assert status in (b"404", b"400")
    assert b"root:" not in answer
    assert b"import" not in answer


# -- headers ---------------------------------------------------------------------------


def test_headers_of_the_json_interface(url):
    status, headers, _ = request(url, "GET", "/api/status", headers={"Origin": "http://evil.test"})
    assert status == 200
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Server"] == f"blockchain-demo/{blockchain_demo.__version__}"
    # Without these headers, browsers keep the answers from the pages of other sites.
    assert not [name for name in headers if name.lower().startswith("access-control")]


def test_one_connection_serves_many_requests(url):
    """Also after errors: the rest of a refused request must not pass for the next one."""
    connection = HTTPConnection(url.removeprefix("http://"), timeout=10)
    connection.connect()
    sock = connection.sock
    for method, path, body, expected in [
        ("GET", "/api/status", None, 200),
        ("GET", "/api/status", b"GET /api/x HTTP/1.1\r\n\r\n", 200),
        ("POST", "/api/nothing", b"{}", 404),
        ("DELETE", "/api/status", b"{}", 405),
        ("POST", "/api/sync", b"x" * 2_000_001, 413),
        ("HEAD", "/api/status", None, 200),
        ("HEAD", "/", None, 200),
        ("GET", "/api/config", None, 200),
    ]:
        connection.request(method, path, body, JSON)
        response = connection.getresponse()
        content = response.read()
        assert response.status == expected
        assert (content == b"") == (method == "HEAD")
        assert connection.sock is sock
    connection.close()


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1:8000", 200),
        ("localhost", 200),
        ("LOCALHOST:80", 200),
        ("[::1]:8000", 200),
        ("127.8.8.8", 200),
        ("evil.test:8000", 400),
        ("127.0.0.1.evil.test", 400),
        ("localhost.evil.test", 400),
        ("192.168.1.5:8000", 400),
        ("[", 400),
        ("", 400),
    ],
)
def test_the_playground_checks_the_host(playground_url, host, expected):
    for method, path in (("GET", "/api/playground"), ("POST", "/api/playground/production")):
        status, document = request_json(
            playground_url,
            method,
            path,
            {"active": False} if method == "POST" else None,
            {"Host": host},
        )
        assert status == expected
        if expected == 400:
            assert document["error"]["code"] == "bad_host"
    assert request(playground_url, "GET", "/api/status", headers={"Host": host})[0] == 200


def test_a_public_server_accepts_any_host(config):
    server = NodeServer(Node(Blockchain(config)), "0.0.0.0", 0)
    assert server.accepts_host("node.example.org")
    assert server.accepts_host(None)
    server.stop()


# -- life cycle ------------------------------------------------------------------------


def test_unexpected_errors_stay_in_the_log(url, monkeypatch, caplog):
    def broken(node):
        raise RuntimeError("the password is 1234")

    monkeypatch.setattr(api, "accounts", broken)
    with caplog.at_level(logging.ERROR):
        status, document = request_json(url, "GET", "/api/accounts")
    assert status == 500
    assert document == {
        "error": {"code": "internal", "message": "something went wrong in the node; see its log"}
    }
    assert "the password is 1234" in caplog.text


def test_requests_are_logged_without_control_characters(url, caplog):
    with caplog.at_level(logging.DEBUG, logger="blockchain_demo.network.server"):
        raw(url, b"GET /\x1b[2J HTTP/1.1\r\n\r\n")
        wait_until(lambda: "404" in caplog.text)
    assert "GET /" in caplog.text
    assert "\x1b" not in caplog.text


def test_a_port_in_use_is_explained(config):
    server = NodeServer(Node(Blockchain(config)), port=0)
    with pytest.raises(
        NetworkError, match=f"cannot listen on 127.0.0.1, port {server.port}: .*use"
    ):
        NodeServer(Node(Blockchain(config)), port=server.port)
    with pytest.raises(NetworkError, match=r"cannot listen on .*, port 70000"):
        NodeServer(Node(Blockchain(config)), port=70_000)
    server.stop()
    NodeServer(Node(Blockchain(config)), port=server.port).stop()


def test_stopping_does_not_wait_for_idle_connections(config):
    with no_leaked_threads():
        node = Node(Blockchain(config))
        server = NodeServer(node, port=0)
        server.start()
        server.start()
        idle = HTTPConnection("127.0.0.1", server.port)
        idle.request("GET", "/api/status")
        idle.getresponse().read()
        started = time.monotonic()
        server.stop()
        server.stop()
        assert time.monotonic() - started < 2
        idle.close()


def test_serving_in_the_main_thread_until_somebody_stops_it(config):
    server = NodeServer(Node(Blockchain(config)), port=0)
    answers = []

    def visit():
        answers.append(request(server.url, "GET", "/api/status")[0])
        server.stop()

    visitor = threading.Thread(target=visit)
    visitor.start()
    server.serve_forever()
    visitor.join()
    assert answers == [200]


def test_a_server_that_never_served_can_be_stopped(config):
    server = NodeServer(Node(Blockchain(config)), port=0)
    server.stop()
    server.serve_forever()  # returns at once
