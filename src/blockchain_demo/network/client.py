"""A small client for the HTTP interface of a node.

Wallets and nodes use it alike. What comes back is never trusted: the other side may
be broken, hostile or not a node at all, so an answer has a maximum size and a
deadline, and its content is checked before anybody uses it.

It is written on ``http.client``, which connects exactly where it is told to: it
neither follows redirects nor uses the proxies of the environment.
"""

from __future__ import annotations

import http.client
import io
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Any, TypeVar
from urllib.parse import quote, urlsplit

from blockchain_demo.block import Block
from blockchain_demo.blockchain import AddBlockResult
from blockchain_demo.config import ChainConfig
from blockchain_demo.errors import BlockchainError, NetworkError, UnreachableError
from blockchain_demo.transaction import Transaction
from blockchain_demo.utils import parse_json, require_int, require_str

DEFAULT_TIMEOUT = 5.0
"""Seconds that a complete answer may take."""
MAX_RESPONSE_SIZE = 20_000_000
SYNC_LIMIT = 50
"""Most blocks in one answer to a synchronisation request."""
PEER_HEADER = "X-Blockchain-Peer"
"""Header with which nodes, unlike wallets and browsers, introduce themselves."""

_MAX_URL = 200
_MAX_MESSAGE = 500
_HOST = re.compile(r"[a-z0-9_.:-]+")
_T = TypeVar("_T")


class RemoteError(NetworkError):
    """The node was reached, understood the request and refused it.

    Attributes:
        status: HTTP status code.
        code: Short machine-readable reason, such as ``"invalid_transaction"``.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class NodeClient:
    """Talks to one node.

    It offers what a wallet needs to prepare transactions, so it can be used wherever a
    :class:`~blockchain_demo.wallet.Ledger` is expected. Private keys stay on this side.

    Args:
        url: Address of the node, such as ``http://127.0.0.1:8000``.
        timeout: Seconds that each request may take, from start to end.
        sender: Address of the node that uses this client, if it is a node.

    Raises:
        NetworkError: If the address is not acceptable. The other methods raise it
            when the node cannot be reached or gives an unusable answer.
    """

    def __init__(
        self, url: str, timeout: float = DEFAULT_TIMEOUT, *, sender: str | None = None
    ) -> None:
        self.url = normalise_url(url)
        self.timeout = timeout
        self.local_host: str | None = None
        """Address of this computer on the way to the node, once there was a request."""
        self._sender = sender
        self._chain_id: str | None = None
        self._lock = threading.Lock()
        self._sockets: set[socket.socket] = set()
        self._closed = False

    # -- the questions -----------------------------------------------------------------

    @property
    def chain_id(self) -> str:
        """Identifier of the network of the node. It never changes, so it is asked once."""
        if self._chain_id is None:
            status = self.status()
            self._chain_id = self._check(lambda: require_str(status.get("chain_id"), "id", 41))
        return self._chain_id

    def next_sequence(self, address: str) -> int:
        """Return the next free sequence number of an account."""
        account = self.account(address)
        return self._check(lambda: require_int(account.get("next_sequence"), "next_sequence"))

    def status(self) -> dict[str, Any]:
        """Return a summary of the node: height, tip, total work and so on."""
        return self.get("/status")

    def config(self) -> ChainConfig:
        """Return the rules of the chain."""
        raw = self.get("/config")
        return self._check(lambda: ChainConfig.from_dict(raw))

    def account(self, address: str) -> dict[str, Any]:
        """Return balance, sequence numbers and history of an address."""
        return self.get(f"/accounts/{quote(address, safe='')}")

    def submit_transaction(self, transaction: Transaction) -> bool:
        """Send a signed transaction. Returns ``False`` if the node already had it."""
        return self.post("/transactions", transaction.to_dict()).get("added") is True

    def submit_block(self, block: Block, sender: str | None = None) -> AddBlockResult | None:
        """Send a block.

        Args:
            block: The block.
            sender: Address of a node that has the blocks before it.

        Returns:
            What the node did with it, or ``None`` if it does not know the block before
            and is going to ask ``sender`` for the missing ones.
        """
        answer = self.post("/blocks", {"block": block.to_dict(), "sender": sender})
        result = answer.get("result")
        return None if result == "syncing" else self._check(lambda: AddBlockResult(str(result)))

    def sync(self, locator: Sequence[str]) -> list[Block]:
        """Ask for the blocks that follow the last one that both sides have.

        Args:
            locator: See :meth:`~blockchain_demo.blockchain.Blockchain.locator`.
        """
        raw = self.post("/sync", {"locator": list(locator)}).get("blocks")
        if not isinstance(raw, list) or len(raw) > SYNC_LIMIT:
            raise NetworkError(f"{self.url} sent something that is not a list of blocks")
        return self._check(lambda: [Block.from_dict(item) for item in raw])

    # -- the transport -----------------------------------------------------------------

    def get(self, path: str) -> dict[str, Any]:
        """Return the answer to a GET request.

        Args:
            path: Route of the API. ``/status`` and ``/api/status`` mean the same.
        """
        return self._request("GET", path, None)

    def post(self, path: str, body: Any) -> dict[str, Any]:
        """Send a JSON document and return the answer."""
        return self._request("POST", path, json.dumps(body, separators=(",", ":")).encode())

    def close(self) -> None:
        """Interrupt the requests of other threads and refuse new ones."""
        with self._lock:
            self._closed = True
            for sock in self._sockets:
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def _request(self, method: str, path: str, body: bytes | None) -> dict[str, Any]:
        try:
            status, content = self._exchange(method, path, body)
        except OSError as error:
            raise UnreachableError(self._explain(error)) from error
        except (http.client.HTTPException, ValueError) as error:
            raise NetworkError(self._explain(error)) from error
        if len(content) > MAX_RESPONSE_SIZE:
            raise NetworkError(f"{self.url} sent more than {MAX_RESPONSE_SIZE // 10**6} MB")
        if 300 <= status < 400:
            raise NetworkError(f"{self.url} answered with a redirect, which a node never does")
        try:
            document = parse_json(content)
        except BlockchainError:
            document = None
        if 200 <= status < 300 and isinstance(document, dict):
            return document
        raise self._refusal(status, document)

    def _exchange(self, method: str, path: str, body: bytes | None) -> tuple[int, bytes]:
        deadline = time.monotonic() + self.timeout
        target = path if path.startswith("/api/") else f"/api{path}"
        headers = {"Accept": "application/json", "Connection": "close"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self._sender is not None:
            headers[PEER_HEADER] = self._sender
        parts = urlsplit(self.url)
        kind = (
            http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        )
        connection = kind(str(parts.hostname), parts.port, timeout=self.timeout)
        try:
            connection.connect()
            sock: socket.socket = connection.sock
            self.local_host = str(sock.getsockname()[0])
            with self._lock:
                if self._closed:
                    raise OSError("the client was closed")
                self._sockets.add(sock)
            try:
                connection.request(method, target, body, headers)
                with _TimedResponse(sock, method, deadline) as response:
                    response.begin()
                    return response.status, response.read(MAX_RESPONSE_SIZE + 1)
            finally:
                with self._lock:
                    self._sockets.discard(sock)
        finally:
            connection.close()

    def _refusal(self, status: int, document: object) -> NetworkError:
        error = document.get("error") if isinstance(document, dict) else None
        if isinstance(error, dict):
            code, message = error.get("code"), error.get("message")
            if isinstance(code, str) and isinstance(message, str):
                return RemoteError(status, _printable(code), _printable(message))
        return NetworkError(f"{self.url} does not answer like a node of this project")

    def _explain(self, error: Exception) -> str:
        if isinstance(error, TimeoutError):
            return f"{self.url} did not answer within {self.timeout:g} seconds"
        if isinstance(error, ConnectionRefusedError):
            return f"there is no node at {self.url}; is it running?"
        if isinstance(error, socket.gaierror):
            return f"the computer of {self.url} cannot be found"
        if isinstance(error, http.client.HTTPException):
            return f"{self.url} does not answer like a node of this project"
        return f"the connection with {self.url} failed: {_printable(str(error))}"

    def _check(self, read: Callable[[], _T]) -> _T:
        try:
            return read()
        except (BlockchainError, ValueError) as error:
            reason = _printable(str(error))
            raise NetworkError(f"{self.url} sent something unusable: {reason}") from error


def normalise_url(url: str) -> str:
    """Return the address of a node in its shortest form, without a final slash.

    Raises:
        NetworkError: If it is not the address of a node.
    """
    problem = NetworkError(
        f"{url[:_MAX_URL]!r} is not the address of a node, such as http://127.0.0.1:8000"
    )
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise problem from None
    extras = parts.path.strip("/") or parts.query or parts.fragment or parts.username is not None
    if (
        extras
        or len(url) > _MAX_URL
        or not _HOST.fullmatch(host)
        or parts.scheme not in ("http", "https")
    ):
        raise problem
    name = f"[{host}]" if ":" in host else host
    default = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{name}" + ("" if port in (None, default) else f":{port}")


def url_of(host: str, port: int) -> str:
    """Return the URL of a server. IPv6 addresses need brackets around their colons."""
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


class _TimedResponse(http.client.HTTPResponse):
    """A response that has to arrive completely before a deadline.

    The timeout of a socket starts again with every byte. A peer that sends one byte
    per second would keep us waiting for years without ever exceeding it.
    """

    def __init__(self, sock: socket.socket, method: str, deadline: float) -> None:
        super().__init__(sock, method=method)
        self.fp = io.BufferedReader(_TimedReader(self.fp.detach(), sock, deadline))


class _TimedReader(io.RawIOBase):
    def __init__(self, raw: io.RawIOBase, sock: socket.socket, deadline: float) -> None:
        super().__init__()
        self._raw = raw
        self._socket = sock
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("the answer takes too long")
        self._socket.settimeout(remaining)
        count: int | None = self._raw.readinto(buffer)
        return count

    def close(self) -> None:
        self._raw.close()
        super().close()


def _printable(text: str) -> str:
    """Remove what could confuse a terminal: the text comes from a stranger."""
    return "".join(char if char.isprintable() else "?" for char in text[:_MAX_MESSAGE])
