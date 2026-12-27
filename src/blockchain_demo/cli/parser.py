"""The commands, their options and their help texts."""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Callable
from pathlib import Path

from blockchain_demo import __version__, demos
from blockchain_demo.cli import programs, tools, wallets
from blockchain_demo.config import ChainConfig, ConsensusType
from blockchain_demo.demos.console import program_name
from blockchain_demo.demos.mining import announce_difficulty
from blockchain_demo.transaction import MAX_MEMO
from blockchain_demo.utils import MAX_INT

DEFAULT_DIFFICULTY = ChainConfig.leading_zeros
MAX_DIFFICULTY = 8
"""Most leading zeros that a personal computer finds in a bearable time."""
DEFAULT_PORT = 8000
DEFAULT_NODE = f"http://127.0.0.1:{DEFAULT_PORT}"
DEFAULT_WALLET_DIR = "~/.blockchain-demo/wallets"


def build_parser() -> argparse.ArgumentParser:
    """Return the parser of the whole command line.

    Every command leaves the function that runs it in ``run``.
    """
    parser = argparse.ArgumentParser(
        prog=program_name(),
        description="A blockchain to look into. Without a command, it runs the basic demo.",
        epilog='Every command explains its options, for example with "web --help".',
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.set_defaults(run=_run_ledger_demo, log_level=logging.WARNING)
    _add_shared_options(parser, is_main=True)
    commands = parser.add_subparsers(title="commands", metavar="COMMAND")
    _add_demos(commands)
    _add_programs(commands)
    _add_wallet_commands(commands)
    _add_tools(commands)
    return parser


def _add_shared_options(
    parser: argparse.ArgumentParser, *, is_main: bool = False, mines: bool = True
) -> None:
    """Add the options that work before and after the name of the command.

    After the command they have no default value. Otherwise that default would replace
    what was written before the command. A command that does not mine accepts the
    difficulty like all the others, but its help does not mention it.
    """
    parser.add_argument(
        "--difficulty",
        type=whole_number(0, MAX_DIFFICULTY),
        default=None if is_main else argparse.SUPPRESS,
        metavar="N",
        help=f"zeros at the start of the hash of a block, from 0 to {MAX_DIFFICULTY}; each one"
        f" makes mining 16 times harder (default: {DEFAULT_DIFFICULTY})"
        if mines
        else argparse.SUPPRESS,
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False if is_main else argparse.SUPPRESS,
        help="show log messages and the attempts of the miner",
    )


def _add_command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    help_text: str,
    run: Callable[[argparse.Namespace], int],
    *,
    mines: bool = False,
) -> argparse.ArgumentParser:
    description = help_text[0].upper() + help_text[1:] + "."
    parser: argparse.ArgumentParser = commands.add_parser(
        name, help=help_text, description=description
    )
    parser.set_defaults(run=run)
    _add_shared_options(parser, mines=mines)
    return parser


# -- demonstrations --------------------------------------------------------------------


def _add_demos(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    _add_command(
        commands, "demo", "three payments, two blocks (the default)", _run_ledger_demo, mines=True
    )
    stories = {
        "tamper": ("edit a payment of the past and see what gives you away", demos.tamper_demo),
        "network": ("three nodes, a cut link and a double spend", demos.network_demo),
        "contract": ("a crowdfunding campaign as a smart contract", demos.contract_demo),
        "stake": ("blocks without miners: Proof of Stake", demos.stake_demo),
    }
    for name, (help_text, demo) in stories.items():
        _add_command(commands, name, help_text, _demo_runner(demo), mines=True)


def _run_ledger_demo(arguments: argparse.Namespace) -> int:
    leading_zeros = _difficulty(arguments)
    announce_difficulty(leading_zeros)
    return 0 if demos.ledger_demo(leading_zeros) else 1


def _demo_runner(demo: Callable[[int], None]) -> Callable[[argparse.Namespace], int]:
    def run(arguments: argparse.Namespace) -> int:
        leading_zeros = _difficulty(arguments)
        if demo is not demos.stake_demo:  # it only computes with the number
            announce_difficulty(leading_zeros)
        demo(leading_zeros)
        return 0

    return run


def _difficulty(arguments: argparse.Namespace) -> int:
    given: int | None = arguments.difficulty
    return DEFAULT_DIFFICULTY if given is None else given


# -- nodes -----------------------------------------------------------------------------


def _add_programs(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    web = _add_command(
        commands,
        "web",
        "three nodes and a web page to play with them",
        programs.run_web,
        mines=True,
    )
    web.add_argument("--no-browser", action="store_true", help="only print the address of the page")
    _add_server_options(web)

    node = _add_command(
        commands,
        "node",
        "a single node, to build a network with others",
        programs.run_node,
        mines=True,
    )
    node.set_defaults(log_level=logging.INFO)
    node.add_argument(
        "--peer",
        action="append",
        default=[],
        metavar="URL",
        help="another node of the network; the rules of the chain are copied from the first one"
        " (can be repeated)",
    )
    node.add_argument(
        "--name", type=_text(64), help="how other nodes list this one (default: node-PORT)"
    )
    node.add_argument("--data-dir", type=_path, metavar="DIR", help="keep the chain in a file here")
    node.add_argument("--mine", metavar="WHO", help="mine for this address or wallet")
    node.add_argument("--validator", metavar="WALLET", help="forge blocks with this wallet")
    node.add_argument(
        "--allocate",
        action="append",
        type=_amount_of,
        default=[],
        metavar="WHO=COINS",
        help="coins that an address or wallet has from the start (can be repeated)",
    )
    node.add_argument(
        "--stake",
        action="append",
        type=_amount_of,
        default=[],
        metavar="WHO=COINS",
        help="coins that are staked from the start, for Proof of Stake (can be repeated)",
    )
    node.add_argument(
        "--url",
        metavar="URL",
        help="address at which others reach this node, when it is not on the same computer",
    )
    _add_wallet_dir(node)
    _add_server_options(node)


def _add_server_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--port",
        type=whole_number(0, 65_535),
        default=DEFAULT_PORT,
        help="port to listen on, or 0 for any free one (default: %(default)s)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to listen on. The default is only reachable from this computer; 0.0.0.0 lets"
        " everybody in your network connect",
    )
    parser.add_argument(
        "--consensus",
        choices=[str(kind) for kind in ConsensusType],
        help="pow for Proof of Work, pos for Proof of Stake (default: pow)",
    )
    parser.add_argument(
        "--block-time",
        type=_milliseconds,
        metavar="SECONDS",
        help="intended time between two blocks. Miners adjust the difficulty to it, and for"
        " validators it is the length of a slot",
    )


# -- wallets ---------------------------------------------------------------------------


def _add_wallet_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    wallet = commands.add_parser(
        "wallet", help="create and list wallets", description="Create and list wallets."
    )
    _add_shared_options(wallet, mines=False)
    actions = wallet.add_subparsers(title="actions", metavar="ACTION", required=True)
    new = _add_command(actions, "new", "create a wallet with a random key", wallets.run_wallet_new)
    show = _add_command(actions, "show", "show the address of a wallet", wallets.run_wallet_show)
    listing = _add_command(actions, "list", "list the stored wallets", wallets.run_wallet_list)
    for parser in (new, show):
        parser.add_argument("name", metavar="NAME", help="such as alice")
    for parser in (new, show, listing):
        _add_wallet_dir(parser)

    send = _add_command(commands, "send", "sign a payment and hand it to a node", wallets.run_send)
    send.add_argument("sender", metavar="FROM", help="name of a stored wallet")
    send.add_argument("recipient", metavar="TO", help="address, or name of a stored wallet")
    send.add_argument("amount", metavar="AMOUNT", type=whole_number(1), help="coins to send")
    send.add_argument(
        "--fee", type=whole_number(0), default=0, help="coins for the miner (default: 0)"
    )
    send.add_argument("--memo", type=_text(MAX_MEMO), default="", help="short public note")

    balance = _add_command(commands, "balance", "ask a node who has what", wallets.run_balance)
    balance.add_argument("who", metavar="WHO", help="address, or name of a stored wallet")
    for parser in (send, balance):
        parser.add_argument(
            "--node", metavar="URL", default=DEFAULT_NODE, help="node to ask (default: %(default)s)"
        )
        _add_wallet_dir(parser)


def _add_wallet_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wallet-dir",
        type=_path,
        default=DEFAULT_WALLET_DIR,
        metavar="DIR",
        help="where the wallets are stored (default: %(default)s)",
    )


# -- tools -----------------------------------------------------------------------------


def _add_tools(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    validate = _add_command(
        commands, "validate", "audit the chain file of a node", tools.run_validate
    )
    validate.add_argument("file", type=_path, metavar="FILE", help="such as DIR/chain.jsonl")
    benchmark = _add_command(
        commands, "benchmark", "how fast this computer mines and signs", tools.run_benchmark
    )
    benchmark.add_argument(
        "--processes",
        type=whole_number(1, 256),
        default=os.cpu_count() or 1,
        metavar="N",
        help="processes that mine at the same time (default: %(default)s)",
    )
    benchmark.add_argument(
        "--seconds",
        type=_seconds,
        default=1.0,
        metavar="S",
        help="time for each measurement (default: 1)",
    )


# -- values ----------------------------------------------------------------------------


def whole_number(lowest: int, highest: int = MAX_INT) -> Callable[[str], int]:
    """Return a converter for argparse that only accepts integers within bounds."""

    def convert(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            value = -1
        if not lowest <= value <= highest:
            limits = f"{lowest} to {highest}" if highest < MAX_INT else f"{lowest} upwards"
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number from {limits}")
        return value

    return convert


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if not 0.001 <= value <= 86_400:  # also refuses "nan"
        raise argparse.ArgumentTypeError(f"{text!r} is not a time in seconds, up to one day")
    return value


def _milliseconds(text: str) -> int:
    return round(_seconds(text) * 1000)


def _text(max_length: int) -> Callable[[str], str]:
    def convert(text: str) -> str:
        if len(text) > max_length:
            raise argparse.ArgumentTypeError(f"it can have at most {max_length} characters")
        return text

    return convert


def _amount_of(text: str) -> tuple[str, int]:
    who, separator, amount = text.partition("=")
    if not who or not separator:
        raise argparse.ArgumentTypeError(f"{text!r} does not look like alice=100")
    return who, whole_number(1)(amount)


def _path(text: str) -> Path:
    return Path(text).expanduser()
