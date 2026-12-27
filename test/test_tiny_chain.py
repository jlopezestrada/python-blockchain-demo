from dataclasses import replace
from pathlib import Path

from examples import tiny_chain

SOURCE = Path(tiny_chain.__file__).read_text(encoding="utf-8")


def test_the_whole_story(capsys):
    tiny_chain.main()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("0  0000ecac2975baed4752e4782cca8752")
    assert lines[1].startswith("1  000068e9f1ec220c5f34beb3421e1942")
    assert lines[1].endswith("  nonce  25343  Alice pays Bob 50  Bob pays Charlie 20")
    assert lines[2].endswith("  nonce  19622  Charlie pays Alice 10")
    assert lines[3:9] == [
        "The chain is valid",
        "",
        "Now somebody changes a payment of block 1:",
        "  Found: block 1 has no proof of work",
        "They mine block 1 again:",
        "  Found: block 2 does not point to the block before it",
    ]


def test_mining_every_later_block_again_hides_the_edit(monkeypatch):
    monkeypatch.setattr(tiny_chain, "DIFFICULTY", 1)
    first = tiny_chain.mine(tiny_chain.Block(0, "0" * 64, ("Genesis",)))
    second = tiny_chain.mine(tiny_chain.Block(1, first.hash, ("Alice pays Bob 50",)))
    assert tiny_chain.find_problem([first, second]) == ""

    forged = tiny_chain.mine(replace(first, payments=("Forged",)))
    assert tiny_chain.find_problem([forged, second]).startswith("block 1 does not point")
    again = tiny_chain.mine(replace(second, previous_hash=forged.hash))
    assert tiny_chain.find_problem([forged, again]) == ""


def test_it_is_one_short_file_without_the_package():
    assert len(SOURCE.splitlines()) <= 80
    assert "import blockchain_demo" not in SOURCE
    assert "from blockchain_demo" not in SOURCE


def test_the_modules_that_its_docstring_names_exist():
    package = Path(tiny_chain.__file__).parents[1] / "src" / "blockchain_demo"
    named = ["crypto.py", "wallet.py", "state.py", "merkle.py", "blockchain.py", "network"]
    for name in named:
        assert name in str(tiny_chain.__doc__)
        assert (package / name).exists()
