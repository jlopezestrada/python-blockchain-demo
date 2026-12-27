"""The command line: ``python main.py``, ``python -m blockchain_demo``, ``blockchain-demo``.

Without a command it runs the basic demonstration. What a command has to show goes to
the standard output; log messages and progress go to the standard error output. So
``python main.py > ledger.txt`` saves the ledger and nothing else.

Exit codes: 0 when all went well, 1 for an error or a chain that is not valid, 2 for a
command line that makes no sense and 130 when the user presses Ctrl+C.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from blockchain_demo.cli.parser import build_parser
from blockchain_demo.demos.console import prepare_streams, printable
from blockchain_demo.errors import BlockchainError

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return the exit code for the shell.

    Args:
        argv: The arguments. By default, those of the program.
    """
    prepare_streams()
    arguments = build_parser().parse_args(argv)
    with _logging_to_stderr(logging.DEBUG if arguments.verbose else arguments.log_level):
        try:
            code: int = arguments.run(arguments)
            sys.stdout.flush()
        except KeyboardInterrupt:
            print("Interrupted.", file=sys.stderr)
            return 130
        except BrokenPipeError:
            # Somebody closed the other end, like "python main.py | head" does. Without
            # this, Python would complain once more when it closes the output.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            return 1
        except BlockchainError as error:
            # Part of the message may come from another computer, so it is cleaned.
            print(f"Error: {printable(str(error))}", file=sys.stderr)
            return 1
    return code


@contextmanager
def _logging_to_stderr(level: int) -> Iterator[None]:
    """Show the messages of this package, and leave no trace of the setting afterwards."""
    logger = logging.getLogger("blockchain_demo")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    )
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(level)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)
