"""The HTTP server of a node.

It serves the web interface and the JSON interface, which people, wallets and other
nodes use alike. ``http.server`` of the standard library is enough for that, with some
care, because anybody may connect: requests have a maximum size, slow clients are cut
off, and files are looked up in a list that is made at the start, so no request can
name a file outside of it.

Web pages of other sites must not be able to use a node that runs on your computer. The
browser helps, as long as the server insists on the right things: a page of another site
can only send ``Content-Type: application/json`` after asking for permission, which is
never given here.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import socketserver
import sys
import threading
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from importlib.resources.abc import Traversable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import blockchain_demo
from blockchain_demo.errors import NetworkError, SerializationError
from blockchain_demo.network.checks import RequestError
from blockchain_demo.network.client import PEER_HEADER, url_of
from blockchain_demo.network.node import Node
from blockchain_demo.network.routes import API_PREFIX, Router, describe_error, error_document
from blockchain_demo.utils import parse_json

if TYPE_CHECKING:
    from blockchain_demo.network.playground import Playground

logger = logging.getLogger(__name__)

MAX_BODY_SIZE = 2_000_000
_MAX_DISCARDED = 8 * MAX_BODY_SIZE
"""An oversized body is read up to here, or its sender would not listen to our answer."""
MAX_CONNECTIONS = 200
SOCKET_TIMEOUT = 10.0
"""Seconds of silence after which a connection is closed."""
BODY_TIMEOUT = 20.0
"""Seconds that a whole request body may take."""

_WEB_PACKAGE = "blockchain_demo"
_CONTENT_TYPES = {
    # Not taken from the ``mimetypes`` module, which believes the registry of Windows.
    "html": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "json": "application/json",
    "svg": "image/svg+xml",
    "png": "image/png",
    "ico": "image/x-icon",
    "txt": "text/plain; charset=utf-8",
}
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class NodeServer:
    """Serves one node over HTTP.

    The port is taken as soon as the object exists, so :attr:`url` can be told to others
    before the server starts. The node itself has to be started separately.

    Args:
        node: The node.
        host: Address to listen on. The default is only reachable from this computer;
            ``0.0.0.0`` stands for every address that the computer has.
        port: Port to listen on; 0 picks a free one.
        playground: The playground that the node belongs to, if any.

    Raises:
        NetworkError: If the port is not available.
    """

    def __init__(
        self,
        node: Node,
        host: str = "127.0.0.1",
        port: int = 8000,
        playground: Playground | None = None,
    ) -> None:
        self.node = node
        self.host = host
        self.router = Router(node, playground)
        self.files = web_files()
        try:
            self._http = _HttpServer(self, host, port)
        except (OSError, OverflowError) as error:
            raise NetworkError(
                f"cannot listen on {host}, port {port}: {error}."
                " Maybe another program uses that port; try a different one"
            ) from error
        self.port: int = self._http.server_address[1]
        self._thread: threading.Thread | None = None
        self._stopped = threading.Event()
        if node.url is None:
            if self._listens_everywhere:
                node.port = self.port
            else:
                node.url = self.url

    @property
    def url(self) -> str:
        """Address to open in a browser on this computer."""
        host = self.host
        if self._listens_everywhere:
            host = "::1" if ":" in host else "127.0.0.1"
        return url_of(host, self.port)

    @property
    def _listens_everywhere(self) -> bool:
        return self.host in ("", "0.0.0.0", "::")  # noqa: S104 - recognised, not used

    def start(self) -> None:
        """Serve in a background thread."""
        if self._thread is None:
            self._thread = threading.Thread(
                target=self.serve_forever, name=f"server {self.port}", daemon=True
            )
            self._thread.start()

    def serve_forever(self) -> None:
        """Serve in this thread until :meth:`stop` is called from another one."""
        logger.info("Node %s listens on %s", self.node.name, self.url)
        self._http.serve_forever(poll_interval=0.05)

    def stop(self) -> None:
        """Close every connection and wait for the threads that serve them."""
        if self._stopped.is_set():
            return
        self._stopped.set()
        self._http.close()
        if self._thread is not None:
            self._thread.join()

    def accepts_host(self, header: str | None) -> bool:
        """Tell whether a request was addressed to this computer by a local name.

        A hostile web page can make its own domain name point to 127.0.0.1, and the
        browser then believes that our server belongs to that site (DNS rebinding). The
        name is still in the ``Host`` header, which gives it away. A server that listens
        on other addresses has no way to know its own names, so it accepts all.
        """
        return not _is_loopback(self.host) or (header is not None and _is_loopback_name(header))


def web_files() -> dict[str, Traversable]:
    """Return the files of the web interface by the path under which they are served."""
    folder = resources.files(_WEB_PACKAGE) / "web"
    if not folder.is_dir():
        return {}
    files = {f"/{item.name}": item for item in folder.iterdir() if item.is_file()}
    if "/index.html" in files:
        files["/"] = files["/index.html"]
    return files


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_loopback_name(header: str) -> bool:
    try:
        return _is_loopback(urlsplit(f"//{header}").hostname or "")
    except ValueError:
        return False


class _HttpServer(ThreadingHTTPServer):
    """A threading server that can also stop the threads that it has started."""

    daemon_threads = True
    request_queue_size = 64
    # On Windows this option would let two programs share the port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, owner: NodeServer, host: str, port: int) -> None:
        self.owner = owner
        self._lock = threading.Lock()
        self._active: dict[threading.Thread, socket.socket] = {}
        self._serving = False
        self._closed = False
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), _Handler)

    def server_bind(self) -> None:
        # The inherited method looks up the name of the computer, which can take
        # seconds without a network and is of no use here.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.socket.getsockname()[1]

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        with self._lock:
            if self._closed:
                return
            self._serving = True
        super().serve_forever(poll_interval)

    def process_request(self, request: Any, client_address: Any) -> None:
        thread = threading.Thread(
            target=self.process_request_thread,
            args=(request, client_address),
            name=f"request {self.server_port}",
            daemon=True,
        )
        with self._lock:
            crowded = len(self._active) >= MAX_CONNECTIONS
            if not crowded:
                self._active[thread] = request
        if crowded:
            self.shutdown_request(request)
        else:
            thread.start()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._lock:
                self._active.pop(threading.current_thread(), None)

    def handle_error(self, request: Any, client_address: Any) -> None:
        del request
        error = sys.exception()
        if isinstance(error, OSError):
            logger.debug("Lost the connection with %s: %s", client_address, error)
        else:
            logger.error("A connection failed", exc_info=error)

    def close(self) -> None:
        """Stop serving, cut the open connections and wait for their threads."""
        with self._lock:
            self._closed = True
            serving = self._serving
        if serving:
            self.shutdown()  # would wait for ever if nobody ever served
        self.server_close()
        with self._lock:
            active = dict(self._active)
        for connection in active.values():
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
        for thread in active:
            thread.join(SOCKET_TIMEOUT)


class _Handler(BaseHTTPRequestHandler):
    """Translates between HTTP and the router."""

    server: _HttpServer
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT
    # Headers and body are two writes. Waiting to join them would only add a delay.
    disable_nagle_algorithm = True

    def version_string(self) -> str:
        """Return the header ``Server``, without the version of Python: that is private."""
        return f"blockchain-demo/{blockchain_demo.__version__}"

    def parse_request(self) -> bool:
        """Read the head of a request, except in the HTTP of 1991, which has no headers."""
        if not super().parse_request():
            return False
        if self.request_version == "HTTP/0.9":
            self.send_error(400, "the version of HTTP is missing")
            return False
        return True

    def _handle(self) -> None:
        path, _, query = self.path.partition("?")
        try:
            # First of all, or a body that nobody wants would pass for the next request.
            body = self._read_body()
            if path.startswith(f"{API_PREFIX}/"):
                status, document = self._call(path.removeprefix(API_PREFIX), query, body)
            else:
                self._send_file(path)
                return
        except (RequestError, SerializationError) as error:
            status, document = describe_error(error)
        self._send_json(status, document)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _handle

    def _call(self, path: str, query: str, content: bytes) -> tuple[int, dict[str, Any]]:
        router = self.server.owner.router
        method = "GET" if self.command == "HEAD" else self.command
        router.find(method, path)  # complain about the address before the content
        body = None
        if method == "POST":
            if self.headers.get_content_type() != "application/json":
                raise RequestError(
                    415, "not_json", "the request needs the header Content-Type: application/json"
                )
            body = parse_json(content)
        return router.answer(
            method,
            path,
            query=query,
            body=body,
            sender=self.headers.get(PEER_HEADER),
            trusted_host=self.server.owner.accepts_host(self.headers.get("Host")),
        )

    def _read_body(self) -> bytes:
        lengths = set(self.headers.get_all("Content-Length", []))
        text = lengths.pop() if lengths else "0"
        if lengths or "Transfer-Encoding" in self.headers or not _is_number(text):
            self.close_connection = True
            raise RequestError(
                400, "bad_request", "the size of the request has to be in Content-Length"
            )
        length = int(text)
        if length > _MAX_DISCARDED:
            self.close_connection = True
            raise _too_large()
        deadline = time.monotonic() + BODY_TIMEOUT
        chunks = []
        remaining = length
        while remaining:
            chunk = self.rfile.read1(min(remaining, 65_536))
            if not chunk:
                raise ConnectionError("the request ended too early")
            if time.monotonic() > deadline:
                raise TimeoutError("the request took too long")
            remaining -= len(chunk)
            if length <= MAX_BODY_SIZE:
                chunks.append(chunk)
        if length > MAX_BODY_SIZE:
            raise _too_large()
        return b"".join(chunks)

    def _send_file(self, path: str) -> None:
        file = self.server.owner.files.get(path)
        if file is None:
            raise RequestError(404, "not_found", "there is no page at this address")
        if self.command not in ("GET", "HEAD"):
            raise RequestError(405, "method_not_allowed", "files can only be read")
        kind = _CONTENT_TYPES.get(file.name.rpartition(".")[2], "application/octet-stream")
        # Read again every time, so that an edited file only needs a reload of the page.
        self._send(200, kind, file.read_bytes(), "no-cache")

    def _send_json(self, status: int, document: dict[str, Any]) -> None:
        content = json.dumps(document, separators=(",", ":")).encode("ascii")
        self._send(status, "application/json", content, "no-store")

    def _send(self, status: int, kind: str, content: bytes, cache: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", cache)
        for name, value in _SECURITY_HEADERS.items():
            self.send_header(name, value)
        if status == 405:
            self.send_header("Allow", self._allowed_methods())
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _allowed_methods(self) -> str:
        path = self.path.partition("?")[0]
        allowed = self.server.owner.router.methods(path.removeprefix(API_PREFIX))
        return ", ".join(allowed or ["GET"])

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Answer in our own format to what the base class cannot understand."""
        del explain
        self.close_connection = True
        if self.request_version == "HTTP/0.9":
            # Also the default until a version was read. The answer would lack its headers.
            self.request_version = "HTTP/1.0"
        if code == 501:
            answer = error_document(405, "method_not_allowed", "this method means nothing here")
        else:
            answer = error_document(400, "bad_request", message or "this is not an HTTP request")
        self._send_json(*answer)

    def log_message(self, format: str, *args: Any) -> None:
        """Send the access log through ``logging``. The text comes from a stranger."""
        logger.debug("%s %s", self.address_string(), ascii(format % args))


def _is_number(text: str) -> bool:
    return text.isascii() and text.isdecimal() and len(text) < 16


def _too_large() -> RequestError:
    limit = MAX_BODY_SIZE // 1_000_000
    return RequestError(413, "too_large", f"a request can have at most {limit} MB")
