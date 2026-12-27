"""Scripted demonstrations: five short stories, each about one idea.

They only use the public interface of the package, so they are also sample code.
``ledger_demo`` is the one to start with. All of them print to the terminal, which
nothing else in the package does except for the command line.
"""

from blockchain_demo.demos.contracts import contract_demo
from blockchain_demo.demos.ledger import ledger_demo
from blockchain_demo.demos.network import network_demo
from blockchain_demo.demos.staking import stake_demo
from blockchain_demo.demos.tampering import tamper_demo

__all__ = ["contract_demo", "ledger_demo", "network_demo", "stake_demo", "tamper_demo"]
