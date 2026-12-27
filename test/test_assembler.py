"""The assembler and the disassembler."""

import random

import pytest

from blockchain_demo.contracts.assembler import (
    MAX_NAME,
    AssembledContract,
    assemble,
    disassemble,
    parse,
)
from blockchain_demo.contracts.vm import MAX_CODE_LENGTH, MAX_STRING, OPCODES, validate_code
from blockchain_demo.errors import AssemblerError, ContractError
from blockchain_demo.utils import MAX_INT


def test_a_small_program() -> None:
    source = """
    .name "doorbell"            ; a name for the contract

        VALUE                   ; the coins sent with the call
        JUMPI thanks            ; forwards
    again:
        revert "no coins, no bell; #1"
    thanks:                     # another kind of comment
        push 5
        LOG "ding dong"
        JuMp again              ; backwards
    """
    code = (
        ("VALUE",),
        ("JUMPI", 3),
        ("REVERT", "no coins, no bell; #1"),
        ("PUSH", 5),
        ("LOG", "ding dong"),
        ("JUMP", 2),
    )
    assert parse(source) == AssembledContract("doorbell", code)
    assert assemble(source) == code


def test_the_name_is_optional() -> None:
    assert parse("STOP") == AssembledContract("", (("STOP",),))
    assert parse(f'.NAME "{"x" * MAX_NAME}"\nSTOP').name == "x" * MAX_NAME


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ("0", 0),
        ("007", 7),
        (str(MAX_INT), MAX_INT),
        ('""', ""),
        ('"5"', "5"),
        ('"; # not a comment"', "; # not a comment"),
        (r'"say \"hi\""', 'say "hi"'),
        (r'"C:\\new"', "C:\\new"),
        (r'"two\nlines"', "two\nlines"),
        (r'"\u20ac5"', "\u20ac5"),
        (r'"\\u20ac"', "\\u20ac"),
        ('"ñandú 😀"', "ñandú 😀"),
        ('"a:"', "a:"),
    ],
)
def test_operands(written: str, value: int | str) -> None:
    assert assemble(f"PUSH {written}") == (("PUSH", value),)
    assert assemble(f"\tPUSH\t{written}\t;comment\r\n") == (("PUSH", value),)


def test_several_labels_can_mark_one_instruction_and_go_unused() -> None:
    assert assemble("JUMP b\na:\nb:\nSTOP\nend:") == (("JUMP", 1), ("STOP",))


@pytest.mark.parametrize(
    ("source", "line", "reason"),
    [
        ("", 0, "there are no instructions"),
        ("; nothing\nlabel:", 0, "there are no instructions"),
        ("STOP\nFLY", 2, "unknown instruction 'FLY'"),
        ("STOP\n\n  PUSH ; what?", 3, "PUSH needs an operand"),
        ("ADD 1", 1, "ADD takes no operand"),
        ("PUSH 1 2", 1, "unexpected '2' at the end of the line"),
        ("PUSH 1 ADD", 1, "unexpected 'ADD' at the end of the line"),
        ("loop: STOP", 1, "unexpected 'STOP' at the end of the line"),
        ("PUSH -1", 1, "expected an integer or a quoted text, found '-1'$"),
        ("PUSH 1.5", 1, "found '1.5'"),
        ("PUSH 0x10", 1, "found '0x10'"),
        ("PUSH ٣", 1, "found '٣'"),
        ("PUSH hello", 1, "found 'hello'"),
        ("PUSH 5\u200b", 1, r"found '5\\u200b'$"),  # an invisible character is shown
        ("PUSH \ud800", 1, r"found '\\ud800'$"),  # and one that could not be printed
        ("\u017fTOP", 1, "unknown instruction '\u017fTOP'"),  # upper() would make it STOP
        (f"PUSH {MAX_INT + 1}", 1, "must be an integer from 0"),
        ("PUSH " + "9" * 10_000, 1, "found '9{20}'$"),
        ('PUSH "abc', 1, "no closing quote"),
        ('PUSH "abc\\"', 1, "no closing quote"),
        ('PUSH "abc\ndef"', 1, "no closing quote"),
        (r'PUSH "\x41"', 1, r"a backslash needs .* after it, not 'x'"),
        (r'PUSH "\u12"', 1, r"a backslash needs .* uXXXX after it, not 'u'"),
        (r'PUSH "\ud800"', 1, "operand of PUSH must be"),
        (f'PUSH "{"x" * (MAX_STRING + 1)}"', 1, "at most 256 characters"),
        ("LOG 5", 1, "operand of LOG must be a text"),
        ("DUP 999", 1, "depth of DUP"),
        ("SWAP 0", 1, "depth of SWAP"),
        ("JUMP", 1, "JUMP needs an operand"),
        ("STOP\nJUMP nowhere", 2, "there is no label 'nowhere'"),
        ("STOP\nJUMP 0", 2, "there is no label '0'"),
        ("loop:\nJUMP LOOP", 2, "there is no label 'LOOP'"),
        ("JUMP end\nend:", 1, "no instruction follows the label end; add a STOP"),
        ("a:\nSTOP\na:", 3, "the label a is already defined"),
        ("1st:\nSTOP", 1, "a label is made of letters"),
        (":\nSTOP", 1, "a label is made of letters"),
        ('"quoted"', 1, "unknown instruction"),
        (".name\nSTOP", 1, ".name needs a text"),
        (".name 5\nSTOP", 1, ".name needs a text"),
        ('.name ""\nSTOP', 1, ".name needs a text"),
        ('.name "  "\nSTOP', 1, ".name needs a text"),  # the chain would refuse it
        (f'.name "{"x" * (MAX_NAME + 1)}"\nSTOP', 1, "the name has more than 40 characters"),
        ('.name "\\ud800"\nSTOP', 1, ".name needs a text"),
        ('.name "a"\n.name "b"\nSTOP', 2, "already has a name"),
        ('.title "a"\nSTOP', 1, "unknown instruction '.TITLE'"),
        ("STOP\n" * (MAX_CODE_LENGTH + 1), MAX_CODE_LENGTH + 1, "more than 1024 instructions"),
    ],
)
def test_mistakes_are_reported_with_their_line(source: str, line: int, reason: str) -> None:
    with pytest.raises(AssemblerError, match=reason) as caught:
        parse(source)
    assert caught.value.line == line
    assert str(caught.value).startswith(f"line {line}: " if line else "there")


def test_disassemble() -> None:
    code = validate_code(
        [["PUSH", 'a "quote"\n\\'], ["JUMPI", 3], ["JUMP", 0], ["PUSH", 5], ["STOP"]]
    )
    assert disassemble(code) == (
        "label_0:\n"
        '    PUSH "a \\"quote\\"\\n\\\\"\n'
        "    JUMPI label_3\n"
        "    JUMP label_0\n"
        "label_3:\n"
        "    PUSH 5\n"
        "    STOP\n"
    )
    assert assemble(disassemble(code)) == code


def test_disassemble_refuses_malformed_code() -> None:
    with pytest.raises(ContractError, match="unknown instruction"):
        disassemble((("FLY",),))


def test_any_text_survives_the_round_trip() -> None:
    awkward = '"\\\n\r\t\0\x0b\x1c\x85\u2028\u2029\u200b\u00a0;# \\u0041\\n\U0001f600\U000e0001'
    code = (("PUSH", awkward), ("LOG", awkward), ("REVERT", awkward))
    source = disassemble(code)
    assert assemble(source) == code
    assert len(source.splitlines()) == 3  # nothing in a text can be mistaken for a line end


def test_random_programs_survive_the_round_trip() -> None:
    rng = random.Random(1984)
    for _ in range(300):
        length = rng.randint(1, 30)
        raw: list[list[int | str]] = []
        for _ in range(length):
            name = rng.choice(list(OPCODES))
            text = "".join(chr(rng.randrange(0xD800)) for _ in range(rng.randint(0, 9)))
            operands: dict[str | None, list[int | str]] = {
                None: [],
                "value": [text if rng.random() < 0.5 else rng.randint(0, MAX_INT)],
                "text": [text],
                "depth": [rng.randint(1, 9)],
                "index": [rng.randint(1, 9)],
                "target": [rng.randrange(length)],
            }
            raw.append([name, *operands[OPCODES[name].operand]])
        code = validate_code(raw)
        assert assemble(disassemble(code)) == code


def test_random_text_never_breaks_the_assembler() -> None:
    rng = random.Random(1815)
    words = ["PUSH", "JUMP", "STOP", ".name", "a", "5", "é"]
    pieces = [*words, " ", " ", "\n", "\n", ":", '"', "\\", ";"]
    assembled = 0
    for _ in range(5000):
        source = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 12)))
        try:
            assert validate_code(assemble(source))
            assembled += 1
        except AssemblerError:
            pass
    assert assembled > 50


def test_long_lines_are_no_problem() -> None:
    """A careless regular expression would need years for these."""
    for line in ('PUSH "' + "\\" * 100_001, " " * 100_000 + "!", 'PUSH "' + "a" * 100_000):
        with pytest.raises(AssemblerError):
            assemble(line)
