"""Example contracts that are ready to deploy.

The programs are in ``contracts/examples/*.asm``, commented line by line: read
them in the order of :data:`EXAMPLES`, from the simplest to the most elaborate.
This module loads them and adds what a user interface needs to know in order to
offer them: a title, a description and the list of methods.

The machine itself knows nothing about methods. Two conventions are used here:

* The first argument of a call is the name of the method and the parameters
  follow, for example ``("transfer", "B...", 5)``.
* A deployment runs no code. A contract that has to be set up has a method
  ``init``, which works only once and only for whoever deployed the contract.
"""

from dataclasses import dataclass
from enum import StrEnum
from importlib import resources

from blockchain_demo.contracts.assembler import parse
from blockchain_demo.contracts.vm import Code


class ParameterType(StrEnum):
    """What kind of value a parameter is, so that a form knows what to ask for."""

    INTEGER = "integer"
    TEXT = "text"
    ADDRESS = "address"  # a text for the machine, the address of an account


@dataclass(frozen=True, slots=True)
class ContractParameter:
    """One parameter of a contract method."""

    name: str
    type: ParameterType


@dataclass(frozen=True, slots=True)
class ContractMethod:
    """Something a contract can be asked to do.

    Attributes:
        name: The first argument of the call.
        params: The arguments that follow, in order.
        payable: Whether coins can be sent along. The other methods refuse them.
        view: Whether the method only reads. Any node can answer such a call for
            free, without a transaction.
        description: One line for humans.
    """

    name: str
    params: tuple[ContractParameter, ...]
    payable: bool
    view: bool
    description: str


@dataclass(frozen=True, slots=True)
class ContractExample:
    """An example contract with everything needed to present and deploy it."""

    name: str
    title: str
    description: str
    source: str
    code: Code
    methods: tuple[ContractMethod, ...]


def _integer(name: str) -> ContractParameter:
    return ContractParameter(name, ParameterType.INTEGER)


def _text(name: str) -> ContractParameter:
    return ContractParameter(name, ParameterType.TEXT)


def _address(name: str) -> ContractParameter:
    return ContractParameter(name, ParameterType.ADDRESS)


def _action(
    name: str, *params: ContractParameter, description: str, payable: bool = False
) -> ContractMethod:
    return ContractMethod(name, params, payable, view=False, description=description)


def _view(name: str, *params: ContractParameter, description: str) -> ContractMethod:
    return ContractMethod(name, params, payable=False, view=True, description=description)


def _load(name: str, title: str, description: str, *methods: ContractMethod) -> ContractExample:
    """Read and assemble ``examples/<name>.asm``."""
    file = resources.files(__package__) / "examples" / f"{name}.asm"
    source = file.read_text(encoding="utf-8")
    return ContractExample(name, title, description, source, parse(source).code, methods)


_ALL = (
    _load(
        "counter",
        "Counter",
        "A number that anybody can increase and nobody can reset.",
        _action("increment", description="Add one and return the new count."),
        _view("get", description="The count."),
    ),
    _load(
        "token",
        "Token",
        "A currency of its own. Whoever deploys it is the owner, the only one who can "
        "create more of it.",
        _action(
            "mint",
            _address("to"),
            _integer("amount"),
            description="Create tokens (owner only).",
        ),
        _action(
            "transfer",
            _address("to"),
            _integer("amount"),
            description="Give away some of your tokens.",
        ),
        _view("balance_of", _address("address"), description="Tokens of an address."),
        _view("total_supply", description="Tokens in existence."),
        _view("owner", description="Who can mint: whoever deployed the contract."),
    ),
    _load(
        "crowdfund",
        "Crowdfunding",
        "Collects coins for a project. The owner, who deploys it, gets them only if the goal "
        "is reached; otherwise everybody can take theirs back after the deadline.",
        _action(
            "init",
            _integer("goal"),
            _integer("deadline"),
            description="Start the campaign (owner only). The deadline is a block height.",
        ),
        _action("contribute", payable=True, description="Contribute the coins you send along."),
        _action("claim", description="Take the coins once the goal is reached (owner only)."),
        _action(
            "refund",
            description="Take your coins back, once the deadline has passed without success.",
        ),
        _view("status", description="open or claimed, or 0 before init."),
        _view("owner", description="Who will receive the coins: whoever deployed the contract."),
        _view("goal", description="Coins needed."),
        _view("deadline", description="Height of the first block that is too late."),
        _view("raised", description="Coins contributed so far."),
        _view(
            "contribution_of",
            _address("address"),
            description="Coins contributed by an address and not refunded.",
        ),
    ),
    _load(
        "escrow",
        "Escrow",
        "Holds the price of a purchase until the buyer has received the goods. An arbiter "
        "chosen by the buyer settles disputes.",
        _action(
            "deposit",
            _address("seller"),
            _address("arbiter"),
            _integer("deadline"),
            payable=True,
            description="Pay the price into the contract, as the buyer. After the deadline, a "
            "block height, you can take it back alone.",
        ),
        _action("release", description="Pay the seller (buyer or arbiter only)."),
        _action(
            "refund",
            description="Pay the buyer back (seller or arbiter; the buyer after the deadline).",
        ),
        _view("status", description="funded, released or refunded, or 0 before the deposit."),
        _view("buyer", description="Who paid."),
        _view("seller", description="Who will be paid."),
        _view("arbiter", description="Who settles disputes."),
        _view("deadline", description="Height from which the buyer can refund alone."),
        _view("amount", description="The price."),
    ),
    _load(
        "name_registry",
        "Name registry",
        "Sells names that point to an address, first come first served. The price goes to "
        "the operator, who deploys it.",
        _action(
            "init",
            _integer("price"),
            description="Open the registry and set the price of a name (operator only).",
        ),
        _action(
            "register",
            _text("name"),
            payable=True,
            description="Buy a free name. What you send above the price is returned.",
        ),
        _action(
            "transfer_name",
            _text("name"),
            _address("new_owner"),
            description="Give one of your names to somebody else.",
        ),
        _view("lookup", _text("name"), description="Owner of a name, or 0 when it is free."),
        _view("price", description="Price of a name, or 0 before init."),
        _view("operator", description="Who receives the price: whoever deployed the contract."),
    ),
    _load(
        "voting",
        "Voting",
        "A ballot in which every address has one vote until the deadline.",
        _action(
            "init",
            _text("question"),
            _integer("options"),
            _integer("deadline"),
            description="Open the ballot with 2 to 10 options (only whoever deployed the "
            "contract). The deadline is a block height.",
        ),
        _action("vote", _integer("option"), description="Vote for an option, counted from 1."),
        _view("tally", _integer("option"), description="Votes for an option."),
        _view("leader", description="Option with most votes, or 0 when there are no votes."),
        _view("vote_of", _address("address"), description="What an address voted for, or 0."),
        _view("question", description="What the ballot is about."),
        _view("options", description="Number of options."),
        _view("deadline", description="Height of the first block that is too late."),
    ),
)

EXAMPLES: dict[str, ContractExample] = {example.name: example for example in _ALL}
"""The example contracts by name, the simplest ones first."""
