"""Smart contracts: programs that live on the chain and hold coins.

A smart contract is ordinary code with two unusual properties: once deployed
nobody can change it, and *every* node runs it and must get the same answer. The
three modules of this package follow from that:

* :mod:`~blockchain_demo.contracts.vm` is the tiny computer that runs contracts,
  designed so that two nodes can never disagree about a result.
* :mod:`~blockchain_demo.contracts.assembler` turns readable text into code for
  that computer, and back.
* :mod:`~blockchain_demo.contracts.library` holds commented example contracts.
"""
