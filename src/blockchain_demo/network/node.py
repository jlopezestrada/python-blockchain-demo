"""A node: a copy of the chain that stays in agreement with others.

Nodes *gossip*. Whoever learns something new, a transaction or a block, checks it and
passes it on to its peers, which do the same, so it reaches everybody without a
central server. Nobody has to believe anybody, because every node checks everything.

Messages get lost, and nodes join late or lose their connection for a while. So each
node also asks its peers from time to time how much work their chain has. If it is
more than its own, it fetches the blocks that it lacks. That is the whole protocol:
there is no special code here for forks and reorganisations, because the block tree
of :class:`~blockchain_demo.blockchain.Blockchain` accepts blocks of any branch and
always follows the one with the most work. Two nodes that have seen the same blocks
have therefore the same chain, in whatever order the blocks arrived.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from blockchain_demo.block import Block
from blockchain_demo.blockchain import AddBlockResult, Blockchain
from blockchain_demo.errors import NetworkError, UnknownParentError
from blockchain_demo.mining import ProgressCallback
from blockchain_demo.network.client import (
    DEFAULT_TIMEOUT,
    NodeClient,
    RemoteError,
    normalise_url,
    url_of,
)
from blockchain_demo.network.peers import (
    MAX_NAME_LENGTH,
    Message,
    Peer,
    PeerInfo,
    PeerStatus,
    Synchronise,
)
from blockchain_demo.network.production import Producer, ProductionStatus
from blockchain_demo.network.sync import fetch_blocks
from blockchain_demo.transaction import Transaction
from blockchain_demo.wallet import Wallet

logger = logging.getLogger(__name__)

MAX_PEERS = 32
MAX_FAILURES = 5
"""Consecutive failures after which a peer that announced itself is forgotten."""
POLL_INTERVAL = 3.0


class DisconnectedError(NetworkError):
    """The node was cut off from the others on purpose."""

    code = "disconnected"
    """How the refusals of such a node are recognised."""

    def __init__(self) -> None:
        super().__init__("this node is disconnected from the network")


class Node:
    """A participant of the network. All public methods can be called from any thread.

    A new node only has a chain. :meth:`start` starts the threads that talk to the
    peers, and a :class:`~blockchain_demo.network.server.NodeServer` lets them talk
    to this node. The node cannot be started again once it is stopped.

    Args:
        chain: Its copy of the ledger.
        name: Name to show to people. The peers accept up to 64 characters, so the rest
            of a longer one is left out.
        url: Address at which other nodes reach this one. Without it, the address of its
            server is used.
        wallets: Wallets whose owners forge blocks here, in Proof of Stake.
        poll_interval: Seconds between two questions to the same peer.
        timeout: Seconds that a peer has to answer.
    """

    def __init__(
        self,
        chain: Blockchain,
        *,
        name: str = "node",
        url: str | None = None,
        wallets: Mapping[str, Wallet] | None = None,
        poll_interval: float = POLL_INTERVAL,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.chain = chain
        # A name that comes from the command line can contain bytes that are not text.
        self.name = name.encode("utf-8", "replace").decode()[:MAX_NAME_LENGTH]
        self.url = None if url is None else normalise_url(url)
        self.port: int | None = None
        """Port of a server that listens on all addresses, which has no single URL."""
        self.id = secrets.token_hex(8)
        """Random identifier. A node recognises itself by it, whatever the address."""
        self.wallets = dict(wallets or {})
        self._poll_interval = poll_interval
        self._timeout = timeout
        self._producer = Producer(chain, self.wallets, self._relay)
        self._lock = threading.Lock()
        self._peers: dict[str, Peer] = {}
        self._clients: set[NodeClient] = set()
        self._connected = True
        self._started = False
        self._stopped = False

    # -- life cycle --------------------------------------------------------------------

    def start(self) -> None:
        """Start to exchange blocks and transactions with the peers."""
        with self._lock:
            if self._stopped:
                raise NetworkError("the node was stopped")
            if self._started:
                return
            self._started = True
            for peer in self._peers.values():
                peer.start()

    def stop(self) -> None:
        """Stop every thread of the node, interrupting whatever it is doing."""
        with self._lock:
            self._stopped = True
            peers, clients = list(self._peers.values()), list(self._clients)
        for client in clients:
            client.close()
        self._producer.close()
        for peer in peers:
            peer.stop()

    @property
    def connected(self) -> bool:
        """Whether the node talks to others. Set it to simulate a network partition."""
        return self._connected

    @connected.setter
    def connected(self, value: bool) -> None:
        self._connected = value
        if value:
            for peer in self._peer_list():
                peer.poll_now()

    def require_connection(self) -> None:
        """Raise an error if the node was cut off from the others.

        Raises:
            DisconnectedError: If it was.
        """
        if not self._connected:
            raise DisconnectedError

    # -- transactions and blocks -------------------------------------------------------

    def submit_transaction(self, transaction: Transaction, sender: str | None = None) -> bool:
        """Accept a transaction into the mempool and tell the peers about it.

        Args:
            transaction: The transaction.
            sender: Address of the peer it comes from, which need not hear it again.

        Returns:
            ``False`` if it was already known.

        Raises:
            InvalidTransactionError: If it could not be executed.
        """
        added = self.chain.add_transaction(transaction)
        if added:
            self._relay(transaction, sender)
        return added

    def submit_block(self, block: Block, sender: str | None = None) -> AddBlockResult | None:
        """Accept a block and tell the peers about it.

        Args:
            block: The block.
            sender: Address of the peer it comes from.

        Returns:
            What happened, or ``None`` if the block before it is unknown. In that case
            the missing blocks are being fetched from ``sender`` in the background.

        Raises:
            InvalidBlockError: If the block breaks a rule, or its parent is unknown and
                there is no ``sender`` to ask.
        """
        try:
            result = self.chain.add_block(block)
        except UnknownParentError:
            if sender is None:
                raise
            self._fetch_missing_blocks(normalise_url(sender))
            return None
        if result is not AddBlockResult.ALREADY_KNOWN:
            self._relay(block, sender)
        return result

    def _fetch_missing_blocks(self, url: str) -> None:
        if url not in self._peers:
            self.add_peer(url, permanent=False)
        peer = self._peers.get(url)
        if peer is not None:
            peer.send(Synchronise())

    def _relay(self, message: Message, sender: str | None = None) -> None:
        if self._connected:
            for peer in self._peer_list():
                if peer.url != sender:
                    peer.send(message)

    # -- peers -------------------------------------------------------------------------

    def peers(self) -> list[PeerInfo]:
        """Return what is known about the peers."""
        return [peer.info() for peer in self._peer_list()]

    def add_peer(self, url: str, *, permanent: bool = True) -> bool:
        """Connect to another node, if it follows the same rules.

        Args:
            url: Address of the other node.
            permanent: Keep the peer even if it stops answering. Nodes that announced
                themselves are dropped after a few failures, but not those that the
                operator of this node has chosen.

        Returns:
            ``False`` if it already was a peer.

        Raises:
            NetworkError: If it cannot be reached, is this same node, or belongs to
                another network. The message names the rules that differ.
        """
        self.require_connection()
        url = normalise_url(url)
        if self._is_peer(url, None, permanent):
            return False
        with self._session(url) as client:
            status = PeerStatus.ask(client)
            if status.node_id == self.id:
                raise NetworkError(f"{url} is this node itself")
            self._check_network(status, client)
        peer = Peer(
            NodeClient(url, self._timeout, sender=self.url or self.id),
            status,
            permanent=permanent,
            interval=self._poll_interval,
            talk=self._talk,
        )
        if self._is_peer(url, status.node_id, permanent):
            return False
        with self._lock:
            if self._stopped:
                raise NetworkError("the node was stopped")
            if len(self._peers) >= MAX_PEERS:
                raise NetworkError(f"this node already has {MAX_PEERS} peers")
            if url in self._peers:
                return False
            self._peers[url] = peer
            if self._started:
                peer.start()
        logger.info("%s is now a peer of %s", url, self.name)
        return True

    def remove_peer(self, url: str) -> bool:
        """Stop talking to a peer. Returns ``False`` if there is no such peer."""
        with self._lock:
            peer = self._peers.pop(normalise_url(url), None)
        if peer is None:
            return False
        peer.stop()
        return True

    def _is_peer(self, url: str, node_id: str | None, permanent: bool) -> bool:
        """Tell whether a node is a peer already, maybe under another address."""
        for peer in self._peer_list():
            if peer.url == url or peer.status.node_id == node_id:
                peer.permanent = peer.permanent or permanent
                return True
        return False

    def _peer_list(self) -> list[Peer]:
        with self._lock:
            return list(self._peers.values())

    def _address_for(self, client: NodeClient) -> str | None:
        """Return the address at which the other side of a connection can reach us.

        A computer has several addresses. The one that a connection comes from is one
        that works for that peer.
        """
        host = client.local_host
        if self.url is not None or self.port is None or host is None or "%" in host:
            return self.url
        return normalise_url(url_of(host, self.port))

    @contextmanager
    def _session(self, url: str) -> Iterator[NodeClient]:
        """Open a connection that :meth:`stop` can interrupt."""
        client = NodeClient(url, self._timeout, sender=self.url or self.id)
        with self._lock:
            if self._stopped:
                raise NetworkError("the node was stopped")
            self._clients.add(client)
        try:
            yield client
        finally:
            with self._lock:
                self._clients.discard(client)

    def _check_network(self, status: PeerStatus, client: NodeClient) -> None:
        """Compare the genesis blocks, which contain the hash of the configuration."""
        if status.genesis_hash == self.chain.genesis.hash:
            return
        theirs, ours = client.config().to_dict(), self.chain.config.to_dict()
        differences = [
            _describe_difference(name, theirs[name], ours[name])
            for name in ours
            if theirs[name] != ours[name]
        ]
        reason = "; ".join(differences) or "it runs another version of the protocol"
        raise NetworkError(f"{client.url} belongs to another network: {reason}")

    # -- conversations, in the thread of each peer -------------------------------------

    def _talk(self, peer: Peer, message: Message | None) -> None:
        """Deliver a message to a peer, or compare our chains if there is none."""
        if not self._connected or (peer.failures and message is not None):
            # Sending to a peer that is failing would only make the queue slower. When it
            # answers again, it is introduced to everything that it has missed.
            return
        try:
            if message is None:
                self._compare(peer)
            else:
                self._deliver(peer, message)
            peer.failures = 0
        except NetworkError as error:
            self._note_failure(peer, error)
        except Exception as error:
            # The answers of a stranger must never be able to stop the conversation.
            logger.exception("Unexpected problem while talking to %s", peer.url)
            self._note_failure(peer, error)

    def _note_failure(self, peer: Peer, error: Exception) -> None:
        peer.failures += 1
        logger.debug("%s failed %d times: %s", peer.url, peer.failures, error)
        if peer.failures >= MAX_FAILURES and not peer.permanent:
            logger.info("%s forgets the peer %s: %s", self.name, peer.url, error)
            self.remove_peer(peer.url)

    def _compare(self, peer: Peer) -> None:
        """Ask a peer how much work its chain has, and help whoever is behind."""
        status = PeerStatus.ask(peer.client)
        self._check_network(status, peer.client)
        restarted = status.node_id != peer.status.node_id
        peer.update(status)
        if peer.is_new or peer.failures or restarted:
            self._introduce(peer)
        work, tip = self.chain.total_work, self.chain.tip
        if status.total_work > work:
            self._sync(peer.client)
        elif status.total_work < work and peer.told_tip != tip.hash:
            self._deliver(peer, tip)
            peer.told_tip = tip.hash

    def _introduce(self, peer: Peer) -> None:
        """Announce ourselves, and pass on what the peer may have missed.

        From then on the peer sends us its news without being asked.
        """
        peer.is_new = False
        peer.told_tip = None
        address = self._address_for(peer.client)
        if address is not None:
            try:
                peer.client.post("/peers", {"url": address})
            except RemoteError as error:
                logger.debug("%s does not want us as a peer: %s", peer.url, error)
        for transaction in self.chain.pending_transactions():
            peer.send(transaction)

    def _deliver(self, peer: Peer, message: Message) -> None:
        try:
            if isinstance(message, Transaction):
                peer.client.submit_transaction(message)
            elif isinstance(message, Block):
                peer.client.submit_block(message, self._address_for(peer.client))
            else:
                self._sync(peer.client)
        except RemoteError as error:
            if error.code == DisconnectedError.code:
                raise
            # Two honest nodes can disagree, for instance when each of them has already
            # seen another transaction with the same sequence number.
            logger.debug("%s did not accept what we sent: %s", peer.url, error)

    # -- synchronisation ---------------------------------------------------------------

    def sync_with(self, url: str) -> int:
        """Fetch the blocks of another node that are missing here.

        Returns:
            Number of new blocks.

        Raises:
            NetworkError: If the other node cannot be reached or sends invalid blocks.
        """
        self.require_connection()
        with self._session(url) as client:
            return self._sync(client)

    def _sync(self, client: NodeClient) -> int:
        before = self.chain.tip
        try:
            added = fetch_blocks(self.chain, client, lambda: self._connected)
        finally:
            tip = self.chain.tip
            if tip != before:
                logger.info("%s now follows block %d of %s", self.name, tip.height, client.url)
                # Whoever does not know the blocks before it will ask us for them.
                self._relay(tip, client.url)
        return added

    # -- producing blocks --------------------------------------------------------------

    @property
    def production(self) -> ProductionStatus:
        """How the production of blocks is going."""
        return self._producer.status()

    def mine_once(self, miner: str, on_progress: ProgressCallback | None = None) -> Block | None:
        """Mine one block and send it to the peers.

        Args:
            miner: Address that receives the reward and the fees.
            on_progress: Called regularly during the search.

        Returns:
            The block, or ``None`` if a block arrived from somebody else in the meantime.

        Raises:
            MiningError: If the chain uses Proof of Stake.
            InvalidBlockError: If ``miner`` is not a valid address.
        """
        return self._producer.mine_once(miner, on_progress)

    def start_production(self, miner: str | None = None, *, pause: float = 0.0) -> None:
        """Produce blocks in the background.

        With Proof of Work it mines one block after another. With Proof of Stake it
        forges a block whenever it is the turn of one of :attr:`wallets`.

        Args:
            miner: Address that receives the rewards, for Proof of Work.
            pause: Seconds to rest after each mined block.

        Raises:
            MiningError: If there is no valid miner, or no wallet to forge with.
        """
        self._producer.start(miner, pause=pause)

    def stop_production(self) -> None:
        """Stop what :meth:`start_production` started."""
        self._producer.stop()


def _describe_difference(name: str, theirs: Any, ours: Any) -> str:
    if isinstance(ours, dict):
        return f"the peer has other {name}"
    return f"the peer uses {name} {theirs!r}, this node uses {ours!r}"
