import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import closing
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest

from blockchain_demo import Blockchain, ChainConfig, Wallet, demos
from blockchain_demo.cli import main, programs, tools, wallets
from blockchain_demo.demos.story import SimulatedClock
from blockchain_demo.errors import BlockchainError
from blockchain_demo.network.client import NodeClient
from blockchain_demo.network.node import Node
from blockchain_demo.network.server import NodeServer
from blockchain_demo.storage import BlockStore
from blockchain_demo.wallet import Keystore

SCRIPT = Path(__file__).resolve().parents[1] / "main.py"
ALICE, BOB, CHARLIE = (Wallet.from_demo_name(name) for name in ("alice", "bob", "charlie"))
PASSPHRASE = "open sesame"


@pytest.fixture
def call(capsys):
    """Run a command and return its exit code, its output and its errors."""

    def run(*arguments):
        capsys.readouterr()
        code = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


@pytest.fixture
def refuse(capsys):
    """Run a command line that makes no sense and return the last line of the errors."""

    def run(*arguments):
        with pytest.raises(SystemExit) as error:
            main(list(arguments))
        captured = capsys.readouterr()
        assert error.value.code == 2
        assert captured.out == ""
        return captured.err.splitlines()[-1]

    return run


# -- shared options --------------------------------------------------------------------


def test_the_basic_demo_is_the_default(call):
    code, output, errors = call("--difficulty", 1)
    assert (code, errors) == (0, "")
    assert "\nBLOCKCHAIN LEDGER EXPORT\n" in output
    assert "\n  -> Alice paid Bob 50 units\n  -> Bob paid Charlie 20 units\n" in output
    assert call("demo", "--difficulty", 1) == (0, output, "")


def test_the_difficulty_works_before_and_after_the_command(call):
    expected = call("--difficulty", 2)
    assert "2 leading zeros = 256 expected hashes" in expected[1].replace("\n", " ")
    assert call("--difficulty", 2, "demo") == expected
    assert call("demo", "--difficulty", 2) == expected
    # The one closer to the command wins.
    assert call("--difficulty", 0, "demo", "--difficulty", 2) == expected


def test_verbose_works_before_and_after_the_command(call):
    _, quiet_output, quiet_errors = call("--difficulty", 1)
    assert quiet_errors == ""
    for arguments in (("--verbose", "demo"), ("demo", "--verbose"), ("--verbose",)):
        code, output, errors = call("--difficulty", 1, *arguments)
        assert (code, output) == (0, quiet_output)
        assert " DEBUG     target          0fffffffffffffffffffffffffffffff" in errors
        assert " DEBUG     nonce 0 " in errors


def test_a_command_with_actions_takes_the_shared_options_everywhere(monkeypatch, call, tmp_path):
    levels = []
    logger = logging.getLogger("blockchain_demo")
    monkeypatch.setattr(Keystore, "list", lambda keystore: levels.append(logger.level))
    options = ("--difficulty", 2, "--verbose")
    where = ("--wallet-dir", tmp_path)
    call(*options, "wallet", "list", *where)
    call("wallet", *options, "list", *where)
    call("wallet", "list", *options, *where)
    call("wallet", "list", *where)
    assert levels == [logging.DEBUG] * 3 + [logging.WARNING]


@pytest.mark.parametrize("value", ["9", "-1", "three", "1.5", ""])
@pytest.mark.parametrize("command", [[], ["demo"], ["tamper"], ["wallet", "list"]])
def test_an_invalid_difficulty_is_refused(refuse, command, value):
    message = f"argument --difficulty: {value!r} is not a whole number from 0 to 8"
    assert refuse(*command, f"--difficulty={value}").endswith(message)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["nonsense"], "invalid choice: 'nonsense'"),
        (["wallet"], "the following arguments are required: ACTION"),
        (["send", "alice", "bob", "0"], "AMOUNT: '0' is not a whole number from 1 upwards"),
        (["send", "alice", "bob", "1", "--memo", "x" * 141], "it can have at most 140 characters"),
        (["web", "--port", "65536"], "--port: '65536' is not a whole number from 0 to 65535"),
        (["web", "--consensus", "poker"], "invalid choice: 'poker'"),
        (["node", "--block-time", "nan"], "'nan' is not a time in seconds, up to one day"),
        (["node", "--block-time", "soon"], "'soon' is not a time in seconds, up to one day"),
        (["node", "--allocate", "alice"], "'alice' does not look like alice=100"),
        (["node", "--stake", "alice=none"], "'none' is not a whole number from 1 upwards"),
    ],
)
def test_other_mistakes_are_explained(refuse, arguments, message):
    assert message in refuse(*arguments)


@pytest.mark.parametrize("name", ["tamper", "network", "contract", "stake"])
def test_every_demo_receives_the_difficulty(monkeypatch, call, name):
    received = []
    monkeypatch.setattr(demos, f"{name}_demo", received.append)
    assert call(name) == (0, "", "")
    assert call(name, "--difficulty", 0) == (0, "", "")
    assert call("--difficulty", 3, name)[0] == 0
    assert received == [4, 0, 3]


def test_a_slow_difficulty_is_announced_on_the_error_output(monkeypatch, call):
    monkeypatch.setattr(demos, "tamper_demo", lambda leading_zeros: None)
    code, output, errors = call("tamper", "--difficulty", 6)
    assert (code, output) == (0, "")
    assert errors.startswith("6 leading zeros = 16,777,216 expected hashes per block.\n")
    # Proof of Stake does not mine, so there is nothing to wait for.
    monkeypatch.setattr(demos, "stake_demo", lambda leading_zeros: None)
    assert call("stake", "--difficulty", 6) == (0, "", "")


def test_the_version(capsys):
    with pytest.raises(SystemExit) as error:
        main(["--version"])
    assert (error.value.code, capsys.readouterr().out) == (0, "1.0.0\n")


# -- how a program ends ----------------------------------------------------------------


def test_a_failed_audit_is_a_failure(monkeypatch, call):
    monkeypatch.setattr(demos, "ledger_demo", lambda leading_zeros: False)
    assert call("demo") == (1, "", "")


def test_ctrl_c_gives_one_line(monkeypatch, call):
    def interrupt(leading_zeros):
        raise KeyboardInterrupt

    monkeypatch.setattr(demos, "ledger_demo", interrupt)
    assert call() == (130, "", "Interrupted.\n")


def test_errors_take_one_line_without_control_characters(monkeypatch, call):
    def fail(leading_zeros):
        raise BlockchainError("a peer says\n\x1b[2Jboo")

    monkeypatch.setattr(demos, "ledger_demo", fail)
    assert call() == (1, "", "Error: a peer says??[2Jboo\n")


def test_the_logging_setup_is_undone(monkeypatch, call):
    logger = logging.getLogger("blockchain_demo")
    before = (list(logger.handlers), logger.level)
    levels = []
    monkeypatch.setattr(demos, "ledger_demo", lambda leading_zeros: levels.append(logger.level))
    call()
    call("--verbose")
    assert levels == [logging.WARNING, logging.DEBUG]
    assert (list(logger.handlers), logger.level) == before


def test_colours_depend_on_the_terminal_and_on_no_color(monkeypatch, call):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    assert "\x1b" not in call("--difficulty", 0)[1]
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert "  \x1b[32mVALID\x1b[0m  Every hash" in call("--difficulty", 0)[1]
    monkeypatch.setenv("NO_COLOR", "1")
    assert "\x1b" not in call("--difficulty", 0)[1]


def start(*arguments, **environment):
    return subprocess.Popen(
        [sys.executable, *arguments],
        env={**os.environ, **environment},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


@pytest.mark.parametrize("encoding", ["ascii", "cp1252"])
def test_a_limited_terminal_does_not_crash_the_program(encoding):
    process = start(SCRIPT, "--difficulty", "0", PYTHONIOENCODING=encoding)
    output, errors = process.communicate(timeout=60)
    assert (process.returncode, errors) == (0, b"")
    lines = output.decode(encoding).splitlines()
    mark = {"ascii": "~", "cp1252": "…"}[encoding]
    assert f"  Alice    BJr8Cd{mark}WshwD    100" in lines
    assert "BLOCKCHAIN LEDGER EXPORT" in lines


@pytest.mark.skipif(sys.platform == "win32", reason="signals work differently there")
def test_a_real_ctrl_c_during_a_long_search():
    # A shell may start background jobs, such as this test, with the signal turned off.
    launcher = (
        "import runpy, signal, sys;"
        "signal.signal(signal.SIGINT, signal.default_int_handler);"
        "sys.argv = sys.argv[1:];"
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    process = start("-c", launcher, SCRIPT, "--difficulty", "8")
    assert process.stderr is not None
    assert process.stderr.readline().startswith(b"8 leading zeros = 4,294,967,296 expected")
    process.send_signal(signal.SIGINT)
    _, errors = process.communicate(timeout=60)
    assert process.returncode == 130
    assert errors.splitlines()[-1] == b"Interrupted."
    assert b"Traceback" not in errors


@pytest.mark.skipif(sys.platform == "win32", reason="pipes work differently there")
def test_a_closed_pipe_is_not_worth_a_traceback():
    process = start(SCRIPT, "--difficulty", "3")
    assert process.stdout is not None
    process.stdout.close()
    assert process.stderr is not None
    assert process.stderr.read() == b""
    process.stderr.close()
    assert process.wait(timeout=60) == 1


# -- wallets ---------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv(wallets.PASSPHRASE_VARIABLE, PASSPHRASE)
    return tmp_path / "wallets"


@pytest.fixture
def stored(folder):
    """Store the wallets of Alice and Bob."""
    keystore = Keystore(folder)
    for name, wallet in (("alice", ALICE), ("bob", BOB)):
        keystore.save(name, wallet, PASSPHRASE)
    return folder


def test_a_new_wallet_is_stored_and_listed(call, folder):
    code, output, errors = call("wallet", "new", "carol", "--wallet-dir", folder)
    assert (code, errors) == (0, "")
    address = Keystore(folder).address_of("carol")
    assert Keystore(folder).load("carol", PASSPHRASE).address == address
    assert output.splitlines()[:4] == [
        "Created the wallet 'carol'.",
        "",
        f"  address    {address}",
        f"  stored in  {folder}",
    ]
    assert call("wallet", "list", "--wallet-dir", folder)[1].splitlines() == [
        "  name   address",
        f"  -----  {'-' * 34}",
        f"  carol  {address}",
    ]
    assert call("wallet", "show", "carol", "--wallet-dir", folder)[1].splitlines() == [
        "  name     carol",
        f"  address  {address}",
    ]


def test_an_empty_list_says_how_to_begin(call, folder):
    code, output, _ = call("wallet", "list", "--wallet-dir", folder)
    assert code == 0
    assert output.splitlines() == [
        f"There are no wallets in {folder}.",
        "Create one with: python main.py wallet new alice",
    ]


def test_a_wallet_is_never_replaced(monkeypatch, call, stored):
    monkeypatch.delenv(wallets.PASSPHRASE_VARIABLE)
    monkeypatch.setattr("getpass.getpass", lambda prompt: pytest.fail("it should not ask"))
    result = call("wallet", "new", "alice", "--wallet-dir", stored)
    assert result == (1, "", "Error: there is already a wallet called 'alice'\n")
    assert Keystore(stored).address_of("alice") == ALICE.address


@pytest.mark.parametrize(
    ("answers", "code", "errors"),
    [
        (["secret", "secret"], 0, ""),
        (["secret", "secrte"], 1, "Error: the two passphrases are different\n"),
        (["", ""], 1, "Error: the passphrase cannot be empty\n"),
    ],
)
def test_a_new_passphrase_is_asked_twice(monkeypatch, call, folder, answers, code, errors):
    monkeypatch.delenv(wallets.PASSPHRASE_VARIABLE)
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return answers[len(prompts) - 1]

    monkeypatch.setattr("getpass.getpass", ask)
    result = call("wallet", "new", "carol", "--wallet-dir", folder)
    assert (result[0], result[2]) == (code, errors)
    assert prompts == ["New passphrase for the wallet 'carol': ", "The same again: "]
    assert folder.exists() is (code == 0)


def test_unknown_wallets_and_mistyped_addresses(call, stored):
    result = call("wallet", "show", "eve", "--wallet-dir", stored)
    assert result == (1, "", "Error: there is no wallet called 'eve'\n")
    mistyped = ALICE.address[:-1] + "x"
    result = call("balance", mistyped, "--wallet-dir", stored)
    message = f"Error: '{mistyped}' is not an address: a character is wrong or missing\n"
    assert result == (1, "", message)


# -- payments through a node -----------------------------------------------------------


@pytest.fixture
def node():
    config = ChainConfig(leading_zeros=1, allocations={ALICE.address: 100, BOB.address: 5})
    node = Node(Blockchain(config), name="first")
    server = NodeServer(node, port=0)
    node.start()
    server.start()
    yield node
    node.stop()
    server.stop()


def test_a_payment_from_the_wallet_to_the_ledger(call, node, stored):
    options = ("--wallet-dir", stored, "--node", node.url)
    code, output, errors = call("send", "alice", "bob", 30, "--fee", 2, "--memo", "hi", *options)
    (payment,) = node.chain.pending_transactions()
    assert (code, errors) == (0, "")
    assert output.splitlines()[:5] == [
        "Sent 30 coins with a fee of 2.",
        "",
        f"  from         alice, {ALICE.address}",
        f"  to           {BOB.address}",
        f"  transaction  {payment.hash}",
    ]
    assert (payment.amount, payment.fee, payment.data["memo"]) == (30, 2, "hi")

    assert call("balance", "bob", *options)[1].splitlines()[1] == "  balance  5 coins"
    node.mine_once(CHARLIE.address)
    assert call("balance", "bob", *options)[1].splitlines()[1] == "  balance  35 coins"
    assert call("balance", ALICE.address, *options) == (
        0,
        f"  address  {ALICE.address}\n  balance  68 coins\n  sent     1 transaction\n",
        "",
    )


def test_the_reason_of_the_node_is_shown(call, node, stored):
    options = ("--wallet-dir", stored, "--node", node.url)
    code, output, errors = call("send", "alice", CHARLIE.address, 101, *options)
    assert (code, output) == (1, "")
    assert errors.startswith("Error: the sender has 100 coins")
    assert errors.count("\n") == 1


def test_the_private_key_stays_here(monkeypatch, call, node, stored):
    sent = []
    post = NodeClient.post

    def spy(client, path, body):
        sent.append(json.dumps(body))
        return post(client, path, body)

    monkeypatch.setattr(NodeClient, "post", spy)
    call("send", "alice", "bob", 1, "--wallet-dir", stored, "--node", node.url)
    assert len(sent) == 1
    assert ALICE.public_key in sent[0]
    assert ALICE.private_key.hex() not in sent[0]


def test_the_passphrase_is_asked_once_to_pay(monkeypatch, call, node, stored):
    monkeypatch.delenv(wallets.PASSPHRASE_VARIABLE)
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return "wrong"

    monkeypatch.setattr("getpass.getpass", ask)
    result = call("send", "alice", "bob", 1, "--wallet-dir", stored, "--node", node.url)
    assert result == (1, "", "Error: wrong passphrase, or the wallet file was altered\n")
    assert prompts == ["Passphrase of the wallet 'alice': "]


def test_a_node_that_is_not_there(call):
    # Nothing listens on port 1, and nobody without privileges can change that.
    result = call("balance", ALICE.address, "--node", "http://127.0.0.1:1")
    assert result == (1, "", "Error: there is no node at http://127.0.0.1:1; is it running?\n")


def test_staked_coins_are_part_of_the_balance(monkeypatch, call, folder):
    account = {"balance": 1, "stake": 60, "sequence": 0}
    monkeypatch.setattr(NodeClient, "account", lambda client, address: account)
    output = call("balance", ALICE.address, "--wallet-dir", folder)[1]
    assert output.splitlines()[1:3] == ["  balance  1 coin", "  staked   60 coins"]


# -- validate --------------------------------------------------------------------------


@pytest.fixture
def chain_file(tmp_path):
    """Store a chain with a payment in block 2, and three blocks in all."""
    path = tmp_path / "chain.jsonl"
    clock = SimulatedClock()
    config = ChainConfig(leading_zeros=1, allocations={ALICE.address: 100})
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store, clock=clock)
        for height in range(1, 4):
            clock.advance(10)
            if height == 2:
                payment = ALICE.transfer(chain, BOB.address, 50, timestamp=clock())
                chain.add_transaction(payment)
            chain.mine_block(BOB.address)
    return path


def edit(path, line, change):
    """Edit the block in a line of the file, like somebody with a text editor."""
    lines = path.read_text().splitlines()
    block = json.loads(lines[line])
    change(block)
    lines[line] = json.dumps(block, sort_keys=True, separators=(",", ":"))
    path.write_text("\n".join(lines) + "\n")


def test_a_valid_file(call, chain_file):
    content = chain_file.read_bytes()
    code, output, errors = call("validate", chain_file)
    assert (code, errors) == (0, "")
    lines = output.splitlines()
    assert lines[0] == "VALID  Every hash, link, signature and balance is right."
    details = dict(line.split(maxsplit=1) for line in lines[2:9] if "side" not in line)
    with BlockStore(chain_file) as store:
        *_, tip = store.load(store.read_config())
    assert details == {
        "file": str(chain_file),
        "network": "blockchain-demo, Proof of Work",
        "height": "3",
        "tip": tip.hash,
        "transactions": "1, without the block rewards",
        "coins": "250",
    }
    assert "  side blocks   0" in lines
    assert chain_file.read_bytes() == content


def test_a_file_that_a_node_is_using(call, chain_file):
    with BlockStore(chain_file):
        assert call("validate", chain_file)[0] == 0


def test_an_edited_payment_is_found(call, chain_file):
    def pay_less(block):
        block["transactions"][1]["amount"] = 5

    edit(chain_file, 2, pay_less)
    code, output, errors = call("validate", chain_file)
    assert (code, errors) == (1, "")
    lines = output.splitlines()
    assert lines[0] == f"NOT VALID  {chain_file} breaks 3 rules."
    assert [line.split()[:2] for line in lines[4:]] == [
        ["2", "bad_merkle_root"],
        ["2", "bad_transaction"],
        ["3", "unknown_state"],
    ]
    assert lines[5].endswith("transaction 1: the signature does not match the transaction")


def test_a_long_list_of_problems_is_cut(monkeypatch, call, chain_file):
    monkeypatch.setattr(tools, "MAX_ISSUES", 1)
    edit(chain_file, 1, lambda block: block["header"].update(message="edited"))
    code, output, _ = call("validate", chain_file)
    count = int(output.split(" breaks ")[1].split()[0])
    assert code == 1
    assert count > 1
    assert output.splitlines()[-1] == f"  and {count - 1} more"


def test_the_message_of_a_block_cannot_control_the_terminal(call, chain_file):
    edit(chain_file, 1, lambda block: block["header"].update(proposer="\x1b[2J"))
    code, output, errors = call("validate", chain_file)
    assert code == 1
    assert "\x1b" not in output + errors


def test_a_missing_block_is_an_error_with_the_name_of_the_file(call, chain_file):
    lines = chain_file.read_text().splitlines(keepends=True)
    chain_file.write_text("".join(lines[:2] + lines[3:]))
    code, output, errors = call("validate", chain_file)
    assert (code, output) == (1, "")
    assert errors.startswith(f"Error: {chain_file} is damaged: block 2 is not valid (block ")


def test_side_branches_are_no_problem(call, tmp_path):
    config = ChainConfig(leading_zeros=0)
    path = tmp_path / "chain.jsonl"
    twin = Blockchain(config)
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store)
        chain.mine_block(ALICE.address)
        chain.add_block(twin.mine_block(BOB.address))
        chain.mine_block(ALICE.address)
    code, output, _ = call("validate", path)
    assert code == 0
    assert "  height        2" in output.splitlines()
    assert "  side blocks   1" in output.splitlines()


def test_an_incomplete_last_line_is_ignored_and_kept(call, chain_file):
    content = chain_file.read_bytes()[:-20]
    chain_file.write_bytes(content)
    code, output, errors = call("validate", chain_file)
    assert (code, errors) == (0, "")
    assert output.startswith("The last line is incomplete, ")
    assert "  height        2" in output.splitlines()
    assert chain_file.read_bytes() == content


@pytest.mark.parametrize("content", ["", "hello", "hello\n", "{}\n"])
def test_other_files_are_refused_and_not_touched(call, tmp_path, content):
    path = tmp_path / "notes.txt"
    path.write_text(content)
    code, output, errors = call("validate", path)
    assert (code, output) == (1, "")
    assert errors.startswith(f"Error: {path} ")
    assert path.read_text() == content
    assert list(tmp_path.iterdir()) == [path]


# -- benchmark -------------------------------------------------------------------------


@pytest.mark.parametrize("processes", [1, 2])
def test_the_benchmark(call, processes):
    code, output, errors = call("benchmark", "--processes", processes, "--seconds", 0.01)
    assert (code, errors) == (0, "")
    lines = output.splitlines()
    start = lines.index("Time to mine a block") + 4
    rows = [line.split()[:2] for line in lines[start : start + 9]]
    assert rows == [[str(zeros), f"{16**zeros:,}"] for zeros in range(9)]
    header = lines[start - 2].split("  ")
    assert header[-1].strip() == ("1 process" if processes == 1 else "2 processes")
    names = [line[2:17].strip() for line in lines[-2:]]
    assert names == ["sign a payment", "check a payment"]
    assert all(int(line.split()[-1].replace(",", "")) > 0 for line in lines[-2:])


# -- node ------------------------------------------------------------------------------


@pytest.fixture
def watch(monkeypatch, call):
    """Run a node until a condition is met, and then press Ctrl+C."""

    def run(*arguments, until):
        started = []
        start = NodeServer.start

        def spy(server):
            started.append(server)
            start(server)

        deadline = time.monotonic() + 20

        def look(seconds):
            if until(started[0].node):
                raise KeyboardInterrupt
            assert time.monotonic() < deadline, "it takes too long"
            time.sleep(0.01)

        monkeypatch.setattr(NodeServer, "start", spy)
        monkeypatch.setattr(programs, "time", SimpleNamespace(sleep=look))
        code, output, errors = call("node", "--port", 0, *arguments)
        monkeypatch.setattr(NodeServer, "start", start)
        assert (code, errors.splitlines()[-1]) == (130, "Interrupted.")
        return output.splitlines()

    return run


def two_free_ports():
    with closing(socket.socket()) as first, closing(socket.socket()) as second:
        for sock in (first, second):
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in (first, second)]


def details(lines):
    """Return the table at the start of the output of a node."""
    return dict(line.split(maxsplit=1) for line in lines[2:6])


def new_blocks(lines):
    return [line.split() for line in lines[lines.index("New blocks:") + 1 :]]


def test_a_mining_node_keeps_its_chain(call, watch, stored, tmp_path):
    options = ("--data-dir", tmp_path / "data", "--wallet-dir", stored, "--mine", "alice")
    lines = watch(*options, "--difficulty", 2, until=lambda node: node.chain.height >= 3)
    assert lines[0] == "The node 'node-0' is running. Press Ctrl+C to stop it."
    assert details(lines) == {
        "address": details(lines)["address"],
        "rules": "Proof of Work, 2 leading zeros = 256 expected hashes",
        "chain": "0 blocks after the genesis block",
        "peers": "none yet",
    }
    assert lines[6].split() == ["blocks", "by", ALICE.address]
    blocks = new_blocks(lines)
    assert [row[0] for row in blocks[:2]] == ["1", "2"]
    assert blocks[0][1].startswith("00")
    assert blocks[0][2:] == ["by", "BJr8Cd…WshwD", "0", "transactions"]

    path = tmp_path / "data" / "chain.jsonl"
    summary = call("validate", path)[1].splitlines()
    height = int(next(line.split()[1] for line in summary if line.startswith("  height")))
    assert height >= 3

    # The rules come from the file, and an option that contradicts them is an error.
    looks = iter([False, False, True])
    lines = watch("--data-dir", tmp_path / "data", until=lambda node: next(looks))
    assert details(lines)["chain"] == f"{height} blocks after the genesis block"
    assert details(lines)["rules"].startswith("Proof of Work, 2 leading zeros")
    assert new_blocks(lines) == []
    code, _, errors = call("node", "--port", 0, "--data-dir", tmp_path / "data", "--difficulty", 3)
    assert code == 1
    assert errors == (
        f"Error: the chain in {path} already has its rules, and --difficulty differs from them."
        " Leave that option out\n"
    )


def test_a_second_node_copies_the_rules_and_the_blocks(watch, node):
    for _ in range(3):
        node.mine_once(CHARLIE.address)
    lines = watch(
        *("--peer", node.url, "--name", "second", "--difficulty", 1),
        until=lambda second: second.chain.tip == node.chain.tip and len(node.peers()) == 1,
    )
    assert lines[0] == "The node 'second' is running. Press Ctrl+C to stop it."
    assert details(lines)["rules"] == "Proof of Work, 1 leading zero = 16 expected hashes"
    assert details(lines)["peers"] == node.url
    assert lines[6].split(maxsplit=2) == ["blocks", "by", "the other nodes"]


def test_a_node_that_knows_the_rules_does_not_need_its_peers_to_start(
    call, watch, config, tmp_path, monkeypatch
):
    """The network may start in any order, for instance after a power cut."""
    with BlockStore(tmp_path / "chain.jsonl") as store:
        Blockchain(config, store=store)
    monkeypatch.setattr(programs, "RETRY_LOOKS", 1)
    friend, stranger = (Node(Blockchain(rules)) for rules in (config, ChainConfig(leading_zeros=2)))
    ports, servers = two_free_ports(), []
    urls = [f"http://127.0.0.1:{port}" for port in ports]
    looks = count()

    def met(node):
        if next(looks) == 2:
            for neighbour, port in zip((stranger, friend), reversed(ports), strict=True):
                servers.append(NodeServer(neighbour, port=port))
                servers[-1].start()
        return bool(node.peers()) and next(looks) > 10

    try:
        lines = watch("--data-dir", tmp_path, "--peer", urls[0], "--peer", urls[1], until=met)
    finally:
        for server in servers:
            server.stop()
    assert details(lines)["peers"] == "none yet"
    waiting = [line for line in lines if "does not answer" in line]
    assert waiting == [f"{url} does not answer. The node will keep trying." for url in urls]
    assert f"  {urls[0]} answers now" in lines
    assert any(f"  {urls[1]} is left out: " in line and "another network" in line for line in lines)

    # Without the rules, there is nothing to start with.
    code, _, errors = call("node", "--port", 0, "--peer", urls[0])
    assert (code, errors.startswith(f"Error: there is no node at {urls[0]}")) == (1, True)


def test_rules_that_differ_from_those_of_the_peer(call, node):
    options = ("--peer", node.url, "--allocate", f"{BOB.address}=5")
    code, output, errors = call("node", "--port", 0, *options)
    assert (code, output) == (1, "")
    assert errors.splitlines()[-1] == (
        f"Error: the network of {node.url} already has its rules, and --allocate differs from"
        " them. Leave that option out"
    )


def test_a_validator_forges_with_its_own_stake(watch, stored):
    lines = watch(
        *("--consensus", "pos", "--validator", "alice", "--wallet-dir", stored),
        *("--block-time", 0.1, "--allocate", "bob=7"),
        until=lambda node: node.chain.height >= 2 and node.chain.balance_of(BOB.address) == 7,
    )
    assert details(lines)["rules"] == "Proof of Stake, one slot every 0.1 s"
    assert lines[6].split() == ["blocks", "by", "alice"]
    assert new_blocks(lines)[0][0] == "1"


def test_a_block_time_turns_on_the_adjustment(watch):
    configs = []

    def look(node):
        configs.append(node.chain.config)
        return True

    lines = watch("--block-time", 2, "--difficulty", 1, until=look)
    assert (configs[0].target_block_time, configs[0].retarget_interval) == (2_000, 10)
    assert details(lines)["rules"] == (
        "Proof of Work, 1 leading zero = 16 expected hashes at first,"
        " adjusted to one block every 2 s"
    )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            ["--consensus", "pos", "--stake", "alice=5", "--mine", "alice"],
            "this chain uses Proof of Stake: use --validator instead of --mine",
        ),
        (
            ["--validator", "alice"],
            "this chain uses Proof of Work: use --mine instead of --validator",
        ),
        (["--consensus", "pos"], "a Proof of Stake chain needs at least one initial stake"),
        (["--mine", "eve"], "there is no wallet called 'eve'"),
        (["--peer", "nonsense"], "'nonsense' is not the address of a node"),
    ],
)
def test_impossible_nodes_are_refused(call, stored, options, message):
    code, output, errors = call("node", "--port", 0, "--wallet-dir", stored, *options)
    assert (code, output) == (1, "")
    assert errors.startswith(f"Error: {message}")
    assert errors.count("\n") == 1


def test_a_port_that_is_taken(call, node):
    port = node.url.rsplit(":", 1)[1]
    code, output, errors = call("node", "--port", port)
    assert (code, output) == (1, "")
    assert errors.startswith(f"Error: cannot listen on 127.0.0.1, port {port}")


def test_the_blocks_of_a_reorganisation_are_printed_again(monkeypatch, capsys):
    config = ChainConfig(leading_zeros=0)
    clock = SimulatedClock()
    ours, theirs = Blockchain(config, clock=clock), Blockchain(config, clock=clock)
    genesis = ours.tip

    def look(seconds):
        if ours.height == 0:
            ours.mine_block(ALICE.address)
        elif theirs.height == 0:
            theirs.mine_block(BOB.address)
            theirs.mine_block(BOB.address)
            for block in theirs.chain[1:]:
                ours.add_block(block)
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(programs, "time", SimpleNamespace(sleep=look))
    with pytest.raises(KeyboardInterrupt):
        programs._follow(Node(ours), genesis, [])
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("  by ")[-1] for line in lines] == [
        "BJr8Cd…WshwD  0 transactions",
        "  reorganised from height 1 on:",
        "BJLRyu…dAKxu  0 transactions",
        "BJLRyu…dAKxu  0 transactions",
    ]


# -- web -------------------------------------------------------------------------------


@pytest.fixture
def play(monkeypatch, call):
    """Run the playground for a moment and return what happened."""

    def run(*arguments):
        seen = SimpleNamespace(opened=[])

        def look(playground):
            seen.status = NodeClient(playground.url).status()
            seen.config = playground.config
            seen.url = playground.url
            raise KeyboardInterrupt

        monkeypatch.setattr(programs.Playground, "serve_forever", look)
        monkeypatch.setattr("webbrowser.open", seen.opened.append)
        seen.code, output, seen.errors = call("web", "--port", 0, *arguments)
        seen.lines = output.splitlines()
        return seen

    return run


def test_the_playground_opens_in_the_browser(play):
    seen = play("--difficulty", 1)
    assert (seen.code, seen.errors) == (130, "Interrupted.\n")
    assert seen.opened == [seen.url]
    assert seen.status["playground"] is True
    assert seen.lines[:6] == [
        "The playground is running. Press Ctrl+C to stop it.",
        "",
        f"  open     {seen.url}",
        "  nodes    A, B, C",
        "  rules    Proof of Work, 1 leading zero = 16 expected hashes",
        "  wallets  alice, bob, charlie",
    ]
    assert "public knowledge" in seen.lines[7]


def test_the_playground_without_a_browser_and_without_miners(play):
    seen = play("--no-browser", "--consensus", "pos", "--block-time", 0.5)
    assert seen.opened == []
    assert seen.status["consensus"] == "pos"
    assert seen.config.target_block_time == 500
    assert "  rules    Proof of Stake, one slot every 0.5 s" in seen.lines


def test_the_playground_adjusts_to_a_block_time(play):
    seen = play("--no-browser", "--difficulty", 1, "--block-time", 2)
    assert seen.status["retargeting"] is True
    assert seen.config.target_block_time == 2_000
