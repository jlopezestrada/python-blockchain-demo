"""Nodes that keep the same ledger without anybody in charge.

One computer with a chain of blocks is only a file with extra steps. The point of a
blockchain is that many nodes, which do not trust each other, end up with the same
one. The modules build on each other:

* :mod:`~blockchain_demo.network.client` sends questions to a node over HTTP.
* :mod:`~blockchain_demo.network.peers` keeps in touch with one neighbour.
* :mod:`~blockchain_demo.network.production` mines or forges blocks.
* :mod:`~blockchain_demo.network.sync` fetches the blocks that a node has missed.
* :mod:`~blockchain_demo.network.node` joins a chain, its peers and a producer.
* :mod:`~blockchain_demo.network.api` and
  :mod:`~blockchain_demo.network.contract_api` turn what a node knows into JSON, with
  the help of :mod:`~blockchain_demo.network.checks`.
* :mod:`~blockchain_demo.network.routes` says which address gives which answer.
* :mod:`~blockchain_demo.network.server` serves all that over HTTP.
* :mod:`~blockchain_demo.network.playground` runs three nodes in one process, and
  :mod:`~blockchain_demo.network.signing` signs for the people who play with them.
"""

from blockchain_demo.network.client import NodeClient
from blockchain_demo.network.node import Node
from blockchain_demo.network.server import NodeServer

__all__ = ["Node", "NodeClient", "NodeServer"]
