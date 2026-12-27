r"""Translate between readable contract source code and machine code.

An *assembler* is the thinnest possible programming language: one line of source
is one instruction of the machine. It only adds conveniences for humans, namely
comments and names for the places a program jumps to::

    .name "doorbell"            ; optional: a name for the contract

        VALUE                   ; the coins sent with the call
        JUMPI thanks            ; jump to the label when it is not 0
        REVERT "ring with coins"
    thanks:                     # a label marks the instruction that follows
        CALLER
        LOG "ding dong"

* Comments start with ``;`` or ``#`` and run to the end of the line.
* Mnemonics may be written in lower case. Labels are case-sensitive.
* Integers are decimal. Texts are in double quotes, where ``\"``, ``\\``, ``\n``
  and ``\uXXXX`` (four hexadecimal digits) stand for a quote, a backslash, the end
  of a line and any other character.

Labels do not exist in machine code, only positions do. As a label can be used
before the line that defines it, the assembler works in two passes: the first
one reads the lines and notes where each label ends up, the second one replaces
the labels by those positions.

The chain stores machine code only, so everybody can check what a contract does:
:func:`disassemble` turns it back into source, without the comments and names.
"""

import re
from dataclasses import dataclass
from typing import NamedTuple

from blockchain_demo.contracts.vm import (
    MAX_CODE_LENGTH,
    OPCODES,
    Code,
    Instruction,
    Operand,
    Value,
    is_value,
    validate_code,
    validate_instruction,
)
from blockchain_demo.errors import AssemblerError, ContractError

MAX_NAME = 40
"""Longest contract name, in characters. A deployment transaction takes no more."""

# A quoted text, or a run of characters up to a space, a quote or a comment.
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[^\s;#"]+')
_LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_INTEGER = re.compile(r"[0-9]{1,16}")  # MAX_INT has 16 digits
_ESCAPE = re.compile(r"\\(u[0-9A-Fa-f]{4}|.)")
_SIMPLE_ESCAPES = {'"': '"', "\\": "\\", "n": "\n"}


@dataclass(frozen=True, slots=True)
class AssembledContract:
    """The result of assembling a source file.

    Attributes:
        name: The text of the ``.name`` directive, or an empty text without one.
        code: The program, ready to be deployed.
    """

    name: str
    code: Code


class _Statement(NamedTuple):
    """An instruction as written in the source, before its label is resolved."""

    line: int
    mnemonic: str
    operand: str | None


def assemble(source: str) -> Code:
    """Translate source code into machine code.

    Raises:
        AssemblerError: If the source has a mistake; it names the line.
    """
    return parse(source).code


def parse(source: str) -> AssembledContract:
    """Translate source code, keeping the name that it gives to the contract.

    Raises:
        AssemblerError: If the source has a mistake; it names the line.
    """
    name = ""
    statements: list[_Statement] = []
    labels: dict[str, int] = {}

    # First pass: split the lines and note the position of every label.
    for line, text in enumerate(source.split("\n"), start=1):
        tokens = _tokenize(text, line)
        if not tokens:
            continue
        word, operands = tokens[0], tokens[1:]
        if len(operands) > (0 if word.endswith(":") else 1):
            raise AssemblerError(f"unexpected {operands[-1][:20]!r} at the end of the line", line)
        operand = operands[0] if operands else None

        if word.endswith(":"):
            label = word[:-1]
            if not _LABEL.fullmatch(label):
                raise AssemblerError("a label is made of letters, digits and _", line)
            if label in labels:
                raise AssemblerError(f"the label {label[:20]} is already defined", line)
            labels[label] = len(statements)
        elif word.lower() == ".name":
            if name:
                raise AssemblerError("the contract already has a name", line)
            name = _parse_name(operand, line)
        else:
            # Python also turns a few exotic letters into A to Z. Those stay unknown.
            mnemonic = word.upper() if word.isascii() else word
            statements.append(_Statement(line, mnemonic, operand))
            if len(statements) > MAX_CODE_LENGTH:
                raise AssemblerError(f"more than {MAX_CODE_LENGTH} instructions", line)
    if not statements:
        raise AssemblerError("there are no instructions")

    # Second pass: now that every label is known, build the instructions.
    code = tuple(_build(statement, labels, len(statements)) for statement in statements)
    return AssembledContract(name, code)


def _tokenize(text: str, line: int) -> list[str]:
    """Split one line into words and quoted texts, without its comment."""
    tokens = []
    position = 0
    while position < len(text) and text[position] not in ";#":
        if text[position].isspace():
            position += 1
            continue
        match = _TOKEN.match(text, position)
        if match is None:  # only a quote that is never closed gets here
            raise AssemblerError("the text has no closing quote", line)
        tokens.append(match.group())
        position = match.end()
    return tokens


def _build(statement: _Statement, labels: dict[str, int], code_length: int) -> Instruction:
    line, mnemonic, written = statement
    raw: list[Value] = [mnemonic]
    if written is not None:
        if mnemonic in OPCODES and OPCODES[mnemonic].operand is Operand.TARGET:
            raw.append(_resolve(written, labels, code_length, line))
        else:
            raw.append(_parse_value(written, line))
    # The machine has the last word on what is a valid instruction.
    try:
        return validate_instruction(raw, code_length)
    except ContractError as error:
        raise AssemblerError(str(error), line) from None


def _resolve(label: str, labels: dict[str, int], code_length: int, line: int) -> int:
    if label not in labels:
        raise AssemblerError(f"there is no label {label[:20]!r}", line)
    if labels[label] == code_length:
        raise AssemblerError(f"no instruction follows the label {label[:20]}; add a STOP", line)
    return labels[label]


def _parse_name(operand: str | None, line: int) -> str:
    name = _parse_value(operand, line) if operand else None
    if not is_value(name) or not isinstance(name, str) or not name.strip():
        raise AssemblerError('.name needs a text, as in .name "x"', line)
    if len(name) > MAX_NAME:
        raise AssemblerError(f"the name has more than {MAX_NAME} characters", line)
    return name


def _parse_value(written: str, line: int) -> Value:
    if _INTEGER.fullmatch(written):
        return int(written)
    if not written.startswith('"'):
        # Written as Python would, so that characters that cannot be seen are visible.
        raise AssemblerError(f"expected an integer or a quoted text, found {written[:20]!r}", line)

    def unescape(match: re.Match[str]) -> str:
        escape = match[1]
        if len(escape) == 5:
            return chr(int(escape[1:], 16))
        if escape not in _SIMPLE_ESCAPES:
            allowed = r'", \, n or uXXXX'
            raise AssemblerError(f"a backslash needs {allowed} after it, not {escape!r}", line)
        return _SIMPLE_ESCAPES[escape]

    return _ESCAPE.sub(unescape, written[1:-1])


# --- And back ------------------------------------------------------------------------


def disassemble(code: Code) -> str:
    """Translate machine code into source that assembles to the same code.

    The names of the labels are lost for ever, so new ones are made up from the
    position of the instruction they mark.

    Raises:
        ContractError: If the code is malformed.
    """
    code = validate_code(code)
    targets = {
        instruction[1]
        for instruction in code
        if len(instruction) == 2 and OPCODES[instruction[0]].operand is Operand.TARGET
    }
    lines = []
    for position, instruction in enumerate(code):
        if position in targets:
            lines.append(f"label_{position}:")
        name = instruction[0]
        if len(instruction) == 1:
            lines.append(f"    {name}")
        elif OPCODES[name].operand is Operand.TARGET:
            lines.append(f"    {name} label_{instruction[1]}")
        else:
            lines.append(f"    {name} {_format_value(instruction[1])}")
    return "\n".join(lines) + "\n"


def _format_value(value: Value) -> str:
    if isinstance(value, int):
        return str(value)
    return '"' + "".join(_escape(char) for char in value) + '"'


def _escape(char: str) -> str:
    if char in '"\\':
        return "\\" + char
    if char == "\n":
        return "\\n"
    if not char.isprintable() and ord(char) <= 0xFFFF:
        return f"\\u{ord(char):04x}"
    return char
