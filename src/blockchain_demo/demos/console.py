"""How the programs of this package write on a terminal.

Everything that has to do with the look of the output is here: short forms of long
hashes, tables with aligned columns, and colours that are only used when somebody
is looking at a terminal. A file or a pipe always gets plain text.
"""

from __future__ import annotations

import codecs
import os
import sys
import textwrap
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

RULE_WIDTH = 60
"""Length of the ruled lines."""
TEXT_WIDTH = 92
"""Length of the longest lines of text."""

_STYLES = {"bold": "1", "red": "31", "green": "32"}
_ELLIPSIS = "…"


def prepare_streams() -> None:
    """Make sure that no character can crash the program.

    Some terminals, mostly on Windows, can only show a few hundred characters. What
    they cannot show is replaced by something similar of the same width, so that the
    columns stay aligned.
    """
    codecs.register_error("blockchain-demo", _replace_unknown)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="blockchain-demo")


def _replace_unknown(error: UnicodeError) -> tuple[str, int]:
    if not isinstance(error, UnicodeEncodeError):
        raise error
    failed = error.object[error.start : error.end]
    return "".join("~" if character == _ELLIPSIS else "?" for character in failed), error.end


def style(text: str, name: str) -> str:
    """Return the text in ``"bold"``, ``"red"`` or ``"green"``, if colours are welcome.

    Pad the text first: the invisible codes would confuse the alignment.
    """
    # https://no-color.org is the convention to ask programs for plain text.
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb" or not sys.stdout.isatty():
        return text
    return f"\x1b[{_STYLES[name]}m{text}\x1b[0m"


def program_name() -> str:
    """Return how the user started the program, to suggest commands that work."""
    path = Path(sys.argv[0])
    if path.name == "__main__.py" and path.parent.name == "blockchain_demo":
        return "python -m blockchain_demo"
    if path.name.startswith("blockchain-demo"):
        return "blockchain-demo"
    return "python main.py"


def printable(text: str) -> str:
    """Return text of unknown origin without the characters that control a terminal.

    A memo or the name of a node is written by a stranger, and an escape sequence in
    it could move the cursor and rewrite what is on the screen.
    """
    return "".join(character if character.isprintable() else "?" for character in text)


def short_address(address: str) -> str:
    """Return the ends of an address, which are enough to recognise it."""
    return f"{address[:6]}{_ELLIPSIS}{address[-5:]}"


def short_hash(value: str, length: int = 12) -> str:
    """Return the beginning of a hash."""
    return f"{value[:length]}{_ELLIPSIS}"


def plural(count: int, noun: str) -> str:
    """Return a count with its noun, such as ``"1 block"`` or ``"2,000 hashes"``."""
    ending = "es" if noun.endswith(("h", "s")) else "s"
    return f"{count:,} {noun}{'' if count == 1 else ending}"


def duration(seconds: float) -> str:
    """Return a time span in the unit that suits it best."""
    for size, unit in ((86_400, "day"), (3_600, "hour"), (60, "minute")):
        if seconds >= size:
            return f"{seconds / size:,.1f} {unit}s"
    if seconds >= 0.1:
        return f"{seconds:.1f} seconds"
    return f"{seconds * 1000:.1f} ms" if seconds >= 0.0001 else "less than 0.1 ms"


def title(text: str) -> None:
    """Print the title of a program between two ruled lines."""
    print("=" * RULE_WIDTH)
    print(style(text, "bold"))
    print("=" * RULE_WIDTH)


def heading(text: str) -> None:
    """Print the heading of a section, after an empty line."""
    print()
    print(style(text, "bold"))
    print("-" * len(text))


def paragraph(text: str, *, gap: bool = True) -> None:
    """Print some prose, wrapped, after an empty line unless there is no need for a gap.

    Line breaks and indentation in the source do not matter.
    """
    if gap:
        print()
    print(textwrap.fill(" ".join(text.split()), TEXT_WIDTH, break_on_hyphens=False))


def table(
    header: Sequence[str],
    rows: Iterable[Sequence[object]],
    *,
    right: Iterable[int] = (),
    styles: Mapping[str, str] | None = None,
) -> None:
    """Print rows in aligned columns.

    Args:
        header: Titles of the columns. Without them, the table starts with the rows.
        rows: The cells. Integers get a thousands separator.
        right: Columns that are aligned to the right, as numbers should be.
        styles: Style of the cells that have exactly one of these texts.
    """
    body = [[f"{cell:,}" if isinstance(cell, int) else str(cell) for cell in row] for row in rows]
    everything = [list(header), *body] if header else body
    if not everything:
        return
    widths = [max(map(len, column)) for column in zip(*everything, strict=True)]
    to_the_right = set(right)

    def line(cells: Sequence[str]) -> str:
        parts = []
        for column, (cell, width) in enumerate(zip(cells, widths, strict=True)):
            padded = cell.rjust(width) if column in to_the_right else cell.ljust(width)
            name = (styles or {}).get(cell)
            parts.append(style(padded, name) if name else padded)
        return "  " + "  ".join(parts).rstrip()

    for number, cells in enumerate(everything):
        print(line(cells))
        if header and number == 0:
            print("  " + "  ".join("-" * width for width in widths))


def try_next(suggestions: Mapping[str, str]) -> None:
    """Print what to do after a demonstration: arguments and the reason to try them."""
    heading("What to try next")
    commands = {f"{program_name()} {arguments}": why for arguments, why in suggestions.items()}
    width = max(map(len, commands))
    for command, why in commands.items():
        print(f"  {command.ljust(width)}  {why}")
