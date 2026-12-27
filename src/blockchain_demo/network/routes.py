"""The table of routes: which address gives which answer.

Read :data:`NODE_ROUTES` and :data:`PLAYGROUND_ROUTES` to know the whole interface. A
request passes through a :class:`Router`, which turns whatever goes wrong on the way
into an error document with the fitting status code. It knows nothing about sockets.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, unquote

from blockchain_demo.errors import (
    BlockchainError,
    ContractError,
    InvalidBlockError,
    InvalidTransactionError,
    MiningError,
    NetworkError,
    SerializationError,
    StorageError,
)
from blockchain_demo.network import api, contract_api
from blockchain_demo.network.checks import RequestError, not_found
from blockchain_demo.network.node import DisconnectedError, Node
from blockchain_demo.utils import MAX_INT

if TYPE_CHECKING:
    from blockchain_demo.network.playground import Playground

logger = logging.getLogger(__name__)

API_PREFIX = "/api"
_MAX_QUERY_FIELDS = 10
_MAX_MESSAGE = 1_000


@dataclass(frozen=True, slots=True)
class Request:
    """A request without the details of HTTP.

    Attributes:
        node: The node that has to answer.
        key: The variable part of the path, such as a hash. Empty if there is none.
        query: What follows the question mark.
        body: Parsed JSON document of a POST request.
        sender: How the other side introduced itself, if it is a node.
    """

    node: Node
    key: str = ""
    query: Mapping[str, str] = field(default_factory=dict)
    body: Any = None
    sender: str | None = None

    def number(self, name: str) -> int | None:
        """Return a number of the query, or ``None`` if it is absent."""
        text = self.query.get(name)
        if text is None:
            return None
        if not (text.isascii() and text.isdecimal() and len(text) <= len(str(MAX_INT))):
            raise SerializationError(f"{name} must be a whole number")
        return int(text)


@dataclass(frozen=True, slots=True)
class Route:
    """One line of the table. A ``*`` in the path stands for the variable part."""

    method: str
    path: str
    answer: Callable[..., dict[str, Any]]
    status: int = 200


def _blocks(request: Request) -> dict[str, Any]:
    limit = request.number("limit")
    return api.blocks(
        request.node, request.number("start"), api.DEFAULT_BLOCKS if limit is None else limit
    )


NODE_ROUTES = (
    Route("GET", "/config", lambda r: r.node.chain.config.to_dict()),
    Route("GET", "/blocks", _blocks),
    Route("GET", "/blocks/*", lambda r: api.block(r.node, r.key)),
    Route("GET", "/forks", lambda r: api.forks(r.node)),
    Route("GET", "/transactions/*", lambda r: api.transaction(r.node, r.key)),
    Route("GET", "/transactions/*/proof", lambda r: api.proof(r.node, r.key)),
    Route("GET", "/mempool", lambda r: api.mempool(r.node)),
    Route("GET", "/accounts", lambda r: api.accounts(r.node)),
    Route("GET", "/accounts/*", lambda r: api.account(r.node, r.key)),
    Route("GET", "/contracts", lambda r: contract_api.contracts(r.node)),
    Route("GET", "/contracts/*", lambda r: contract_api.contract(r.node, r.key)),
    Route("GET", "/examples", lambda _: contract_api.examples()),
    Route("GET", "/validate", lambda r: api.validate(r.node)),
    Route("GET", "/peers", lambda r: api.peers(r.node)),
    # Changes, and questions that do not fit in a URL.
    Route(
        "POST",
        "/transactions",
        lambda r: api.submit_transaction(r.node, r.body, r.sender),
        status=202,  # accepted, but nothing is settled before a block includes it
    ),
    Route("POST", "/contracts/*/dry-run", lambda r: contract_api.dry_run(r.node, r.key, r.body)),
    Route("POST", "/peers", lambda r: api.announce(r.node, r.body)),
    Route("POST", "/sync", lambda r: api.sync(r.node, r.body)),
    Route("POST", "/blocks", lambda r: api.submit_block(r.node, r.body)),
)

PLAYGROUND_ROUTES = (
    Route("GET", "/playground", lambda p, _: p.overview()),
    Route("POST", "/playground/wallets", lambda p, r: p.create_wallet(r.body)),
    Route("POST", "/playground/transactions", lambda p, r: p.create_transaction(r.body)),
    Route("POST", "/playground/mine", lambda p, r: p.mine(r.body)),
    Route("POST", "/playground/production", lambda p, r: p.set_production(r.body)),
    Route("POST", "/playground/nodes/*", lambda p, r: p.set_connected(r.key, r.body)),
    Route("POST", "/playground/tamper", lambda p, r: p.tamper(r.body)),
)

_STATUS_CODES: tuple[tuple[type[BlockchainError], int, str], ...] = (
    # The first line that fits decides, so special cases come before general ones.
    (SerializationError, 400, "bad_request"),
    (DisconnectedError, 409, DisconnectedError.code),
    (MiningError, 409, "cannot_mine"),
    (InvalidTransactionError, 422, "invalid_transaction"),
    (ContractError, 422, "invalid_contract"),
    (NetworkError, 422, "peer_not_accepted"),
    (StorageError, 500, "storage"),
    (BlockchainError, 422, "not_acceptable"),
)


class Router:
    """Finds the function for a request and calls it.

    Args:
        node: The node that answers.
        playground: The playground that the node belongs to, if any.
    """

    def __init__(self, node: Node, playground: Playground | None = None) -> None:
        self.node = node
        self.playground = playground

    def answer(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        body: Any = None,
        sender: str | None = None,
        trusted_host: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        """Answer a request with a status code and a JSON document.

        Args:
            method: ``GET`` or ``POST``.
            path: Path below ``/api``, still percent-encoded.
            query: What follows the question mark.
            body: Parsed document of a POST request.
            sender: How the other side introduced itself, if it is a node.
            trusted_host: Whether the request was addressed to this computer by name.
                The playground, which signs for its wallets, insists on it.
        """
        try:
            if sender is not None:
                self.node.require_connection()
            route, key = self.find(method, path)
            request = Request(self.node, key, _parse_query(query), body, sender)
            if route in PLAYGROUND_ROUTES:
                if not trusted_host:
                    raise RequestError(400, "bad_host", "the playground only answers to localhost")
                return route.status, route.answer(self.playground, request)
            return route.status, route.answer(request)
        except Exception as error:
            return describe_error(error)

    def find(self, method: str, path: str) -> tuple[Route, str]:
        """Return the route for a path and the variable part of the path.

        Raises:
            RequestError: If there is none, or not with that method.
        """
        matches = self._matches(path)
        for route, key in matches:
            if route.method == method:
                return route, key
        if matches:
            accepted = " and ".join(self.methods(path))
            raise RequestError(
                405, "method_not_allowed", f"this address only accepts {accepted}, not {method}"
            )
        if path.startswith("/playground"):
            raise not_found("this node has no playground; `python main.py web` starts one")
        raise not_found("there is nothing at this address")

    def methods(self, path: str) -> list[str]:
        """Return the methods that a path accepts."""
        return [route.method for route, _ in self._matches(path)]

    def _matches(self, path: str) -> list[tuple[Route, str]]:
        routes = [Route("GET", "/status", self._status), *NODE_ROUTES]
        if self.playground is not None:
            routes.extend(PLAYGROUND_ROUTES)
        found = ((route, _match(route.path, path)) for route in routes)
        return [(route, unquote(key)) for route, key in found if key is not None]

    def _status(self, request: Request) -> dict[str, Any]:
        return api.status(request.node, playground=self.playground is not None)


def describe_error(error: Exception) -> tuple[int, dict[str, Any]]:
    """Return the status code and the document that explain an error.

    Problems that the package reports on purpose keep their message, since it is written
    for people. Anything else is a bug: the details go to the log and not to a stranger.
    """
    if isinstance(error, RequestError):
        return error_document(error.status, error.code, str(error))
    if isinstance(error, InvalidBlockError):
        return error_document(422, error.code, str(error))
    for kind, status, code in _STATUS_CODES:
        if isinstance(error, kind):
            if status == 500:
                logger.error("A request failed: %s", error)
            return error_document(status, code, str(error))
    logger.error("A request failed", exc_info=error)
    return error_document(500, "internal", "something went wrong in the node; see its log")


def error_document(status: int, code: str, message: str) -> tuple[int, dict[str, Any]]:
    """Return a status code and the JSON form of an error.

    A message can quote the request, so it is cut in case the request was enormous.
    """
    return status, {"error": {"code": code, "message": message[:_MAX_MESSAGE]}}


def _match(pattern: str, path: str) -> str | None:
    """Return the variable part if the path fits the pattern, or ``None`` if it does not."""
    expected_parts, parts = pattern.split("/"), path.split("/")
    if len(expected_parts) != len(parts):
        return None
    key = ""
    for expected, part in zip(expected_parts, parts, strict=True):
        if expected == "*" and part:
            key = part
        elif expected != part:
            return None
    return key


def _parse_query(query: str) -> dict[str, str]:
    try:
        fields = parse_qs(query, keep_blank_values=True, max_num_fields=_MAX_QUERY_FIELDS)
    except ValueError as error:
        raise SerializationError(f"the query is not valid: {error}") from error
    return {name: values[-1] for name, values in fields.items()}
