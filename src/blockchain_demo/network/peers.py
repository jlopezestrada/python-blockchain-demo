"""One neighbour of a node, and the thread that talks to it.

Every peer has its own thread and its own queue of messages. A peer that is slow, or
that never answers, then only delays what is meant for itself: neither the other
peers nor whoever sent us a transaction has to wait for it.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from blockchain_demo.block import Block
from blockchain_demo.errors import NetworkError, SerializationError
from blockchain_demo.network.client import NodeClient
from blockchain_demo.transaction import Transaction
from blockchain_demo.utils import is_hex, now_ms, require_int, require_str

logger = logging.getLogger(__name__)

MAX_NAME_LENGTH = 64
"""Characters in the name of a node."""

MAX_QUEUE = 1_000
"""Messages that can wait for a peer. What is lost beyond that, it will ask for."""


@dataclass(frozen=True, slots=True)
class PeerInfo:
    """What a node knows about one of its peers.

    Attributes:
        url: Address of the peer.
        name: Name that the peer gave itself. Nothing guarantees that it is unique.
        height: Height of its chain when it last answered.
        tip_hash: Hash of the last block of that chain.
        total_work: Work of that chain, or so it says: only its blocks can prove it.
        last_seen: When it last answered, in milliseconds.
        failures: Consecutive attempts to talk to it that went wrong.
    """

    url: str
    name: str
    height: int
    tip_hash: str
    total_work: int
    last_seen: int
    failures: int


@dataclass(frozen=True, slots=True)
class PeerStatus:
    """The part of ``GET /api/status`` that matters to another node."""

    node_id: str
    name: str
    genesis_hash: str
    height: int
    tip_hash: str
    total_work: int

    @classmethod
    def ask(cls, client: NodeClient) -> PeerStatus:
        """Ask a node for its status.

        Raises:
            NetworkError: If it cannot be reached or its answer makes no sense.
        """
        raw = client.status()
        try:
            return cls(
                node_id=require_str(raw.get("node_id"), "node_id", 64),
                name=require_str(raw.get("name"), "name", MAX_NAME_LENGTH),
                genesis_hash=_require_hash(raw.get("genesis_hash"), "genesis_hash"),
                height=require_int(raw.get("height"), "height"),
                tip_hash=_require_hash(raw.get("tip_hash"), "tip_hash"),
                # Sums of difficulties can exceed what the protocol allows for a field.
                total_work=require_int(raw.get("total_work"), "total_work", 0, 2**256),
            )
        except SerializationError as error:
            raise NetworkError(f"{client.url} sent an unusable status: {error}") from error


class Synchronise:
    """Message for the thread of a peer: fetch the blocks that we lack from it."""


Message = Transaction | Block | Synchronise


class Peer:
    """A neighbour and the state of the conversation with it.

    Args:
        client: Connection to the peer.
        status: What it has just said about itself.
        permanent: Whether the operator chose it, so it is kept even while it fails.
        interval: Seconds between two polls.
        talk: Called in the thread of the peer with every message to deliver, and with
            ``None`` when it is time to poll.
    """

    def __init__(
        self,
        client: NodeClient,
        status: PeerStatus,
        *,
        permanent: bool,
        interval: float,
        talk: Callable[[Peer, Message | None], None],
    ) -> None:
        self.client = client
        self.url = client.url
        self.permanent = permanent
        self.failures = 0
        self.is_new = True
        """Whether the peer still has to be told who we are."""
        self.told_tip: str | None = None
        """Last block that it was told about when it was behind."""
        self.update(status)
        self._interval = interval
        self._talk = talk
        self._queue: queue.Queue[Message | None] = queue.Queue(MAX_QUEUE)
        self._next_poll = 0.0
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"peer {self.url}", daemon=True)

    def update(self, status: PeerStatus) -> None:
        """Remember what the peer has just said about itself."""
        self.status = status
        self.last_seen = now_ms()

    def info(self) -> PeerInfo:
        """Return a summary for people."""
        status = self.status
        return PeerInfo(
            url=self.url,
            name=status.name,
            height=status.height,
            tip_hash=status.tip_hash,
            total_work=status.total_work,
            last_seen=self.last_seen,
            failures=self.failures,
        )

    def send(self, message: Message | None) -> None:
        """Leave a message for the peer without waiting. ``None`` just wakes the thread."""
        try:
            self._queue.put_nowait(message)
        except queue.Full:
            logger.debug("Too many messages for %s, dropping one", self.url)

    def poll_now(self) -> None:
        """Do not wait for the next interval, and introduce ourselves again."""
        self.is_new = True
        self._next_poll = 0.0
        self.send(None)

    def start(self) -> None:
        """Start talking to the peer."""
        self._thread.start()

    def stop(self) -> None:
        """Stop talking, even in the middle of a request."""
        self._stopping.set()
        self.client.close()
        self.send(None)
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join()

    def _run(self) -> None:
        while not self._stopping.is_set():
            wait = self._next_poll - time.monotonic()
            if wait <= 0:
                self._next_poll = time.monotonic() + self._interval
                self._talk(self, None)
                continue
            try:
                message = self._queue.get(timeout=wait)
            except queue.Empty:
                continue
            if message is not None and not self._stopping.is_set():
                self._talk(self, message)


def _require_hash(value: Any, name: str) -> str:
    if not is_hex(value, 64):
        raise SerializationError(f"{name} must be 64 lowercase hex characters")
    return str(value)
