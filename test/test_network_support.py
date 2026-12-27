"""Helpers for the network tests: a network that cleans up, and peers that misbehave."""

import json
import socket
import threading
import time
from contextlib import contextmanager, suppress
from http.client import HTTPConnection

from blockchain_demo.blockchain import Blockchain
from blockchain_demo.network.node import Node
from blockchain_demo.network.server import NodeServer


def wait_until(condition, timeout=10.0):
    """Wait for something that other threads bring about."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.005)


class Network:
    """Nodes with servers on free ports, for one test."""

    def __init__(self, config):
        self.config = config
        self.nodes = []
        self.servers = {}

    def add(self, name, *peers, config=None, chain=None, start=True, **options):
        chain = chain or Blockchain(config or self.config)
        node = Node(chain, name=name, **{"poll_interval": 0.05, "timeout": 2.0} | options)
        server = NodeServer(node, port=0)
        self.nodes.append(node)
        self.servers[name] = server
        if start:
            server.start()
            node.start()
        for peer in peers:
            node.add_peer(peer.url)
        return node

    def stop(self):
        for node in self.nodes:
            node.stop()
        for server in self.servers.values():
            server.stop()


@contextmanager
def no_leaked_threads():
    """Fail if threads that were started inside are still there at the end."""
    before = set(threading.enumerate())
    yield
    wait_until(lambda: set(threading.enumerate()) <= before, timeout=5)


@contextmanager
def fake_peer(behaviour):
    """Accept connections and let ``behaviour(connection)`` handle each one."""
    listener = socket.create_server(("127.0.0.1", 0))
    connections, threads = [], []

    def run(connection):
        with connection, suppress(OSError):  # the other side may have had enough
            behaviour(connection)

    def accept():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            connections.append(connection)
            threads.append(threading.Thread(target=run, args=(connection,)))
            threads[-1].start()

    acceptor = threading.Thread(target=accept)
    acceptor.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        with suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        acceptor.join()
        for connection in connections:
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
        for thread in threads:
            thread.join()


def read_request(connection):
    """Read an HTTP request and return its method, path and JSON body."""
    with connection.makefile("rb") as stream:
        method, path, _ = stream.readline().decode().split()
        length = 0
        while (line := stream.readline()) not in (b"\r\n", b""):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        return method, path, json.loads(stream.read(length) or "null")


def send_json(connection, document, status="200 OK"):
    content = json.dumps(document).encode()
    head = f"HTTP/1.1 {status}\r\nContent-Length: {len(content)}\r\nConnection: close\r\n\r\n"
    connection.sendall(head.encode() + content)


def hang(connection):
    """Read everything and never answer."""
    while connection.recv(65_536):
        pass


def request(url, method, path, body=None, headers=None):
    """Send any request, however strange, and return status, headers and content."""
    host = url.removeprefix("http://")
    connection = HTTPConnection(host, timeout=10)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


def request_json(url, method, path, body=None, headers=None):
    """Send a request to the JSON interface and return status and document."""
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"} | (headers or {})
    status, answer_headers, content = request(url, method, path, body, headers)
    assert answer_headers["Content-Type"] == "application/json"
    return status, json.loads(content)
