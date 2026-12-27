"""The documents make promises about the program. Here they are kept."""

import re
import shlex
from pathlib import Path

import pytest

from blockchain_demo import Wallet
from blockchain_demo.cli import main
from blockchain_demo.cli.parser import build_parser

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").iterdir())


def read(path):
    return path.read_text(encoding="utf-8")


def blocks(path, language):
    return re.findall(rf"^```{language}\n(.*?)^```", read(path), re.MULTILINE | re.DOTALL)


def anchors(path):
    """Return the names that GitHub gives to the headings of a document."""
    headings = re.findall(r"^#+ (.+)$", read(path), re.MULTILINE)
    return {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}


COMMANDS = [
    line.removeprefix("python main.py")
    for path in DOCUMENTS
    for block in blocks(path, "bash")
    for line in block.splitlines()
    if line.startswith("python main.py")
]


def test_there_are_commands_to_check():
    assert len(COMMANDS) > 20


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_exists(command):
    build_parser().parse_args(shlex.split(command, comments=True))


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda path: path.name)
def test_commands_within_the_text_exist(path):
    known = {"tamper", "network", "stake", "contract", "web", "benchmark", "node", "wallet"}
    known |= {"send", "balance", "validate", "demo"}
    for name in re.findall(r"`python main\.py ([a-z]+)", read(path)):
        assert name in known


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda path: path.name)
def test_links_lead_somewhere(path):
    links = re.findall(r"\]\(([^)\s]+)\)|(?:src|srcset)=\"([^\"]+)\"", read(path))
    for link in (first or second for first, second in links):
        if link.startswith("https://"):
            continue
        name, _, anchor = link.partition("#")
        target = path.parent / name if name else path
        assert target.exists(), link
        assert not anchor or anchor in anchors(target), link


def test_the_example_in_the_readme_tells_the_truth(capsys):
    (code,) = blocks(ROOT / "README.md", "python")
    exec(compile(code, "README.md", "exec"), {})
    promised = re.findall(r"^print\(.*\)  # (\w+)", code, re.MULTILINE)
    assert capsys.readouterr().out.split() == promised == ["69", "51", "True"]


def test_the_output_in_the_readme_is_real(capsys):
    (excerpt,) = blocks(ROOT / "README.md", "text")
    assert main([]) == 0
    assert excerpt in capsys.readouterr().out


def test_the_examples_of_the_guide_work():
    for code in blocks(ROOT / "docs" / "guide.md", "python"):
        exec(compile(code, "guide.md", "exec"), {})


def test_the_containers_start_real_commands():
    compose = read(ROOT / "compose.yaml")
    commands = re.findall(r"command:(?: >-)?((?:\s+(?!ports).*)+?)\n\s+ports:", compose)
    assert len(commands) == 3
    miners = []
    for command in commands:
        arguments = build_parser().parse_args(command.split())
        assert arguments.host == "0.0.0.0"
        miners.append(arguments.mine)
    assert miners == [
        Wallet.from_demo_name("alice").address,
        Wallet.from_demo_name("bob").address,
        None,
    ]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_workflows_only_run_when_somebody_starts_them(path):
    """The owner of the repository decides when to spend time on a server."""
    triggers = re.search(r"^on:\n((?:[ #].*\n)*)", read(path), re.MULTILINE)
    assert triggers is not None
    assert triggers.group(1).split() == ["workflow_dispatch:"]
