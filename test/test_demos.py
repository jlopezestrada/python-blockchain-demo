import io
import logging
import re
import sys
import threading
from contextlib import redirect_stdout

import pytest

from blockchain_demo import Blockchain, ChainConfig, Wallet, demos
from blockchain_demo.demos import console, mining, network
from blockchain_demo.demos.story import People, SimulatedClock
from blockchain_demo.errors import NetworkError
from blockchain_demo.mining import MiningProgress
from blockchain_demo.validation import BlockReport, Issue, ValidationReport

# Every run of the basic demo prints these hashes. If they change, the bytes that are
# hashed have changed, and with them the protocol.
GOLDEN_GENESIS = "0feca9115b3ee963fa16b9c1bdecf162d5dc798ed014f912221bab4059ba5793"
GOLDEN_BLOCK_1 = "00005286e7ac7a834fb8df4d5f0da0d08cad5f807e302c6bd2074546c1fc4024"
GOLDEN_TIP = "0000f54a7f87460bbb64151dcada66831decfea0d0c9929c6fcdb1d7896b660d"


def run(demo, *args):
    """Run a demo and return its lines."""
    output = io.StringIO()
    with redirect_stdout(output):
        demo(*args)
    return output.getvalue().splitlines()


def section(lines, heading):
    """Return the lines between a heading and the next one, without empty lines."""
    start = lines.index(heading) + 2
    found = []
    for number, line in enumerate(lines[start:], start):
        ruled = lines[number + 1 : number + 2]
        if line and ruled and ruled[0] in ("-" * len(line), "=" * 60):
            break
        found.append(line)
    return [line for line in found if line]


@pytest.fixture(scope="module")
def ledger():
    return run(demos.ledger_demo)


@pytest.fixture(scope="module")
def tamper():
    return run(demos.tamper_demo)


@pytest.fixture(scope="module")
def partition():
    return run(demos.network_demo, 2)


@pytest.fixture(scope="module")
def stake():
    return run(demos.stake_demo)


@pytest.fixture(scope="module")
def contract():
    return run(demos.contract_demo, 2)


# -- the basic demo --------------------------------------------------------------------


def test_the_ledger_export_is_the_same_in_every_run(ledger):
    start = ledger.index("BLOCKCHAIN LEDGER EXPORT")
    line = "-" * 60
    assert ledger[start - 1 : start + 27] == [
        "=" * 60,
        "BLOCKCHAIN LEDGER EXPORT",
        "=" * 60,
        "BLOCK 0",
        f"Hash:          {GOLDEN_GENESIS}",
        f"Previous Hash: {'0' * 64}",
        "Nonce:         0",
        "Data:          Genesis Block"
        " 61c8c970c0f6e013c63ba123721bf816f8906c6a293eb8320d0b498972644ae9",
        line,
        "BLOCK 1",
        f"Hash:          {GOLDEN_BLOCK_1}",
        f"Previous Hash: {GOLDEN_GENESIS}",
        "Nonce:         67977",
        "Transactions:  3",
        "  -> Miner earned 52 units (50 new, 2 in fees)",
        "  -> Alice paid Bob 50 units",
        "  -> Bob paid Charlie 20 units",
        line,
        "BLOCK 2",
        f"Hash:          {GOLDEN_TIP}",
        f"Previous Hash: {GOLDEN_BLOCK_1}",
        "Nonce:         11931",
        "Transactions:  2",
        "  -> Miner earned 51 units (50 new, 1 in fees)",
        "  -> Charlie paid Alice 10 units",
        line,
        "",
        "Compare the previous hash of each block with the hash of the block above it. They are the",
    ]


def test_the_basic_demo_repeats_itself_exactly(ledger):
    assert run(demos.ledger_demo) == ledger


def test_another_difficulty_changes_every_hash(ledger):
    other = run(demos.ledger_demo, 3)

    def hashes(lines):
        return [line.split()[1] for line in lines if line.startswith("Hash:")]

    assert hashes(ledger) == [GOLDEN_GENESIS, GOLDEN_BLOCK_1, GOLDEN_TIP]
    assert not set(hashes(ledger)) & set(hashes(other))
    assert [value[:3] for value in hashes(other)[1:]] == ["000", "000"]


def test_the_balances_of_the_basic_demo(ledger):
    assert section(ledger, "The people")[:6] == [
        "  name     address       coins",
        "  -------  ------------  -----",
        "  Alice    BJr8Cd…WshwD    100",
        "  Bob      BJLRyu…dAKxu    100",
        "  Charlie  B9rkYK…dT7Qq    100",
        "  Miner    BMdHSV…gArmu      0",
    ]
    assert section(ledger, "Balances")[:7] == [
        "  name     coins",
        "  -------  -----",
        "  Alice       59",
        "  Bob        129",
        "  Charlie    109",
        "  Miner      103",
        "  total      400",
    ]


def test_the_basic_demo_shows_difficulty_as_zeros_and_as_work(ledger):
    assert "4 leading zeros = 65,536 expected hashes" in " ".join(ledger)
    assert "  Block 1 was found after 67,978 attempts. Its hash is 00005286e7ac…" in ledger


def test_the_audit_of_the_basic_demo(ledger):
    assert section(ledger, "Audit")[0] == (
        "  VALID  Every hash, link, signature and balance is right."
    )
    assert "tamper-evident, and expensive to rewrite" in " ".join(ledger)


@pytest.mark.parametrize(
    ("leading_zeros", "suggestion"),
    [
        (0, "--difficulty 3  the same story with 4,096 times more work"),
        (3, "--difficulty 5  the same story with 256 times more work"),
        (4, "--difficulty 3  the same story with 16 times less work"),
    ],
)
def test_the_basic_demo_suggests_another_difficulty(leading_zeros, suggestion):
    lines = run(demos.ledger_demo, leading_zeros)
    assert section(lines, "What to try next")[0] == f"  python main.py {suggestion}"
    assert f"try {suggestion[:14]}" in " ".join(lines)


def test_the_basic_demo_reports_a_failed_audit(monkeypatch):
    broken = ValidationReport((BlockReport(0, "0" * 64, (Issue("bad_state", "wrong"),)),))
    monkeypatch.setattr(Blockchain, "validate", lambda self: broken)
    output = io.StringIO()
    with redirect_stdout(output):
        assert demos.ledger_demo(0) is False
    assert "  INVALID  1 broken rule found." in output.getvalue().splitlines()


# -- tampering -------------------------------------------------------------------------


def test_every_step_of_the_attack_moves_the_damage(tamper):
    tables = {
        "Step 1: Edit the transaction": [
            "0 ok ok ok ok ok",
            "1 BROKEN BROKEN ok ok ?",
            "2 ok ok ok ok ?",
        ],
        "Step 2: Recompute the Merkle root and the state root": [
            "0 ok ok ok ok ok",
            "1 BROKEN ok BROKEN ok ?",
            "2 ok ok ok BROKEN ?",
        ],
        "Step 3: Mine the block again": [
            "0 ok ok ok ok ok",
            "1 BROKEN ok ok ok ?",
            "2 ok ok ok BROKEN ?",
        ],
        "Step 4: Mine every later block again": [
            "0 ok ok ok ok ok",
            "1 BROKEN ok ok ok ?",
            "2 ok ok ok ok ?",
        ],
        "Step 5: Sign the edited transaction with the key of the sender": [
            "0 ok ok ok ok ok",
            "1 ok ok ok ok ok",
            "2 ok ok ok ok ok",
        ],
    }
    for heading, expected in tables.items():
        header, _, *rows = section(tamper, heading)[:5]
        assert header.split() == [
            *("block", "hash", "transactions", "Merkle", "root", "proof", "link", "state")
        ]
        cells = [row.split() for row in rows]
        assert [" ".join([number, *checks]) for number, _, *checks in cells] == expected


def test_the_attack_starts_from_the_ledger_of_the_basic_demo(tamper):
    rows = section(tamper, "Step 1: Edit the transaction")[2:5]
    assert [row.split()[1] for row in rows] == [
        f"{full[:12]}…" for full in (GOLDEN_GENESIS, GOLDEN_BLOCK_1, GOLDEN_TIP)
    ]


def test_an_honest_node_keeps_its_own_chain(tamper):
    lines = section(tamper, "The forged chain meets an honest node")
    assert lines[2:8] == [
        "  chain   height  total work  Alice paid Bob",
        "  ------  ------  ----------  --------------",
        "  honest       3     196,608              50",
        "  forged       2     131,072               5",
        "  forged block 1: valid, but on a side branch",
        "  forged block 2: valid, but on a side branch",
    ]


def test_the_attack_ends_early_when_the_work_is_too_much(monkeypatch):
    monkeypatch.setattr("blockchain_demo.tamper.MAX_FORGERY_WORK", 10)
    lines = run(demos.tamper_demo, 1)
    assert "Step 3: Mine it again" in lines
    assert not any(line.startswith("Step 4") for line in lines)
    assert section(lines, "What to try next")[0] == (
        "  python main.py tamper --difficulty 4  less work, so that the attack goes on"
    )
    assert "The forged chain meets an honest node" not in lines


# -- the network -----------------------------------------------------------------------


def test_the_nodes_split_and_find_back_together(partition):
    def table(heading):
        found = section(partition, heading)
        start = next(number for number, line in enumerate(found) if line.startswith("  ----"))
        rows = [line.replace(", ", ",").split() for line in found[start + 1 : start + 4]]
        # The tips are compared with each other below. The other columns are exact.
        return [row[:3] + row[4:] for row in rows], [row[3] for row in rows]

    follow, tips = table("1. A mines a block, B and C follow")
    assert follow == [
        ["A", "B,C", "1", "100", "100", "100"],
        ["B", "A,C", "1", "100", "100", "100"],
        ["C", "A,B", "1", "100", "100", "100"],
    ]
    assert len(set(tips)) == 1

    cut, tips_after_the_cut = table("2. The link between A and the others is cut")
    assert [row[1] for row in cut] == ["nobody", "C", "B"]
    assert tips_after_the_cut == tips

    split, tips = table("3. Alice spends the same coins twice")
    assert split == [
        ["A", "nobody", "2", "20", "180", "100"],
        ["B", "C", "3", "20", "100", "180"],
        ["C", "B", "3", "20", "100", "180"],
    ]
    assert tips[0] != tips[1] == tips[2]
    winner = tips[1]

    healed, tips_at_the_end = table("4. The link is restored")
    assert healed == [
        ["A", "B,C", "3", "20", "100", "180"],
        ["B", "A,C", "3", "20", "100", "180"],
        ["C", "A,B", "3", "20", "100", "180"],
    ]
    assert tips_at_the_end == [winner] * 3
    dropped = section(partition, "4. The link is restored")[-4:]
    assert dropped == [
        f"  Dropped by A:  block 2, {tips[0]}",
        "  Gone with it:  the payment of 80 coins from Alice to Bob",
        "  Why it cannot go into another block: sequence number 0 was already used,"
        " the next one is 1.",
        "  That number belongs to the payment to Charlie now.",
    ]


def test_the_network_demo_explains_confirmations(partition):
    lines = section(partition, "5. Why shops wait for confirmations")
    assert lines[0] == "  Charlie's payment has 2 confirmations."


def test_the_network_demo_leaves_no_thread_behind():
    before = set(threading.enumerate())
    run(demos.network_demo, 0)
    assert set(threading.enumerate()) <= before


def test_nodes_that_never_agree_are_an_error(monkeypatch):
    monkeypatch.setattr(network, "PATIENCE", 0.0)
    with pytest.raises(NetworkError, match="did not reach an agreement in time"):
        network._wait_until(lambda: False)


# -- Proof of Stake --------------------------------------------------------------------


def test_the_draws_follow_the_stakes(stake):
    assert section(stake, "The winners of 1,000 draws")[:5] == [
        "  validator               stake  expected  won",
        "  ----------------------  -----  --------  ---",
        "  Alice (BJr8Cd…WshwD)       60       600  616",
        "  Bob (BJLRyu…dAKxu)         30       300  275",
        "  Charlie (B9rkYK…dT7Qq)     10       100  109",
    ]


def test_five_blocks_name_their_validators(stake):
    rows = [line.split() for line in section(stake, "The first blocks")[2:7]]
    assert [row[:2] for row in rows] == [
        ["1", "Alice"],
        ["2", "Bob"],
        ["3", "Bob"],
        ["4", "Bob"],
        ["5", "Bob"],
    ]
    assert len({row[2] for row in rows}) == 5


def test_a_block_out_of_turn_is_rejected(stake):
    assert section(stake, "Out of turn") == [
        "  Charlie has not won the next slot. He signs a block all the same.",
        "  Rejected: it was not the turn of Charlie in slot 1.",
        "  Block 6 comes from Alice, who had won the slot.",
    ]


def test_the_costs_are_compared_with_the_chosen_difficulty(stake):
    def row(lines, name):
        start = f"  5 blocks with {name}"
        return next(line.split()[-2:] for line in lines if line.startswith(start))

    assert row(stake, "Proof of Work") == ["327,680", "0"]
    assert row(stake, "Proof of Stake") == ["5", "5"]
    assert row(run(demos.stake_demo, 2), "Proof of Work") == ["1,280", "0"]


def test_the_stake_demo_says_what_is_missing(stake):
    lines = section(stake, "What is missing here")
    assert [line.split()[0] for line in lines[::2]] == ["Slashing", "Randomness", "Finality"]


# -- the contract ----------------------------------------------------------------------


def test_the_money_of_the_campaign(contract):
    coins = [line for line in contract if line.startswith("  Coins:")]
    assert coins == [
        "  Coins:    Alice 100   Bob 100   Charlie 68   contract 0",
        "  Coins:    Alice 100   Bob 100   Charlie 58   contract 0",
        "  Coins:    Alice 50   Bob 100   Charlie 58   contract 40",
        "  Coins:    Alice 50   Bob 100   Charlie 48   contract 40",
        "  Coins:    Alice 50   Bob 99   Charlie 48   contract 40",
        "  Coins:    Alice 50   Bob 59   Charlie 48   contract 70",
        "  Coins:    Alice 50   Bob 59   Charlie 108   contract 0",
    ]
    storage = [line for line in contract if line.startswith("  Storage:")]
    assert storage == [
        "  Storage:  empty",
        "  Storage:  status open",
        "  Storage:  status open   raised 40",
        "  Storage:  status open   raised 40",
        "  Storage:  status open   raised 40",
        "  Storage:  status open   raised 70",
        "  Storage:  status claimed   raised 70",
    ]


def test_the_trace_follows_the_excerpt_of_the_source(contract):
    source = section(contract, "The source")[2:]
    assert [line[:18].strip() for line in source] == [
        *('PUSH "raised"', "SLOAD", "VALUE", "ADD", 'PUSH "raised"', "SSTORE")
    ]
    trace = section(contract, "Block 3: Alice contributes 40 coins")
    assert trace[0] == (
        "  Every instruction costs gas. Her fee of 10 buys 1,000 gas. The call takes 37"
        " instructions."
    )
    assert trace[2:11] == [
        "  position  instruction    gas left  stack",
        "  --------  -------------  --------  ------------",
        '        85  PUSH "raised"       954  (empty)',
        '        86  SLOAD               944  "raised"',
        "        87  VALUE               943  0",
        "        88  ADD                 941  0  40",
        '        89  PUSH "raised"       940  40',
        '        90  SSTORE              890  40  "raised"',
        "  The call used 195 gas.",
    ]


def test_failed_calls_give_their_reason(contract):
    early = section(contract, "Block 4: Charlie claims the coins too early")
    assert early[0].startswith('  The call fails: "the goal has not been reached".')
    cheap = section(contract, "Block 5: Bob contributes 30 coins, but saves on the fee")
    assert cheap[0] == '  The call fails: "out of gas". Everything it did is undone.'


def test_the_terms_and_the_payout(contract):
    terms = section(contract, "Block 2: Charlie starts the campaign")
    assert terms[0] == "  Alice reads the terms: goal 60, deadline block 20, owner Charlie."
    payout = section(contract, "Block 7: Charlie claims the coins")
    assert payout[0].endswith('an event: "claimed" 70.')


# -- all of them -----------------------------------------------------------------------


@pytest.fixture(params=["ledger", "tamper", "partition", "stake", "contract"])
def story(request):
    return request.getfixturevalue(request.param)


def test_the_lines_are_short_and_clean(story):
    assert max(map(len, story)) <= 100
    suggestions = section(story, "What to try next")
    # They get longer when the program is started as a module.
    assert max(map(len, suggestions)) <= 100 - len("-m blockchain_demo") + len("main.py")
    assert not [line for line in story if line != line.rstrip()]
    assert "\x1b" not in "".join(story)


def test_every_story_ends_with_what_to_try_next(story):
    suggestions = section(story, "What to try next")
    assert len(suggestions) >= 3
    assert all(line.startswith("  python main.py ") for line in suggestions)
    assert story[-1] == suggestions[-1]


def test_no_story_promises_too_much(story):
    assert not re.search(r"immutable|unbreakable|impossible", " ".join(story), re.IGNORECASE)


# -- mining with a view ----------------------------------------------------------------


@pytest.fixture
def small_chain():
    wallet = Wallet.from_demo_name("alice")
    return Blockchain(ChainConfig(leading_zeros=2), clock=SimulatedClock()), wallet.address


def test_mine_is_the_same_search_as_the_library(small_chain):
    chain, address = small_chain
    block = mining.mine(chain, address)
    twin = Blockchain(chain.config, clock=SimulatedClock())
    assert twin.mine_block(address) == block
    assert chain.tip == block


def test_mine_can_hand_the_block_to_somebody_else(small_chain):
    chain, address = small_chain
    published = []
    block = mining.mine(chain, address, publish=published.append)
    assert published == [block]
    assert chain.height == 0


def test_the_attempts_are_shown_next_to_the_target(small_chain, caplog):
    chain, address = small_chain
    caplog.set_level(logging.DEBUG, logger="blockchain_demo.demos.mining")
    block = mining.mine(chain, address)
    lines = [record.getMessage() for record in caplog.records]
    assert lines[1].split() == ["target", "00" + "f" * 30 + "…"]
    assert [line.split()[:2] for line in lines[2:7]] == [["nonce", str(n)] for n in range(5)]
    assert all(line.endswith("… too high") for line in lines[2:7])
    assert len(lines) == 8
    assert lines[7] == (
        f"  nonce {block.nonce:<9} {block.hash[:32]}… found after {block.nonce + 1} attempts"
    )


def test_an_easy_block_is_only_reported_once(caplog):
    caplog.set_level(logging.DEBUG, logger="blockchain_demo.demos.mining")
    chain = Blockchain(ChainConfig(leading_zeros=0), clock=SimulatedClock())
    mining.mine(chain, Wallet.from_demo_name("alice").address)
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 3
    assert lines[2].endswith("found after 1 attempt")


def progress(attempts, found=False):
    return MiningProgress(attempts - 1, attempts, 2.0, found)


def test_long_searches_show_a_line_from_time_to_time(caplog):
    caplog.set_level(logging.DEBUG, logger="blockchain_demo.demos.mining")
    chain = Blockchain(ChainConfig(leading_zeros=5))
    watch = mining.MiningWatch(chain.create_block_template(Wallet.create().address))
    caplog.clear()
    for batch in range(1, 9):
        watch(progress(batch * 20_000))
    # A line for every twentieth of the expected work, in whole batches.
    assert [record.getMessage().split()[1] for record in caplog.records] == [
        *("39,999", "79,999", "119,999", "159,999")
    ]


def test_the_progress_line_needs_a_terminal(monkeypatch, capsys):
    chain = Blockchain(ChainConfig(leading_zeros=5))
    template = chain.create_block_template(Wallet.create().address)
    now = [0.0]
    monkeypatch.setattr(mining.time, "monotonic", lambda: now[0])

    def search():
        watch = mining.MiningWatch(template)
        watch(progress(20_000))
        now[0] += 1.5
        watch(progress(40_000))
        watch(progress(60_000))
        watch.close()
        return capsys.readouterr().err

    assert search() == ""
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    line = "  mining block 1: 40,000 hashes so far, 20,000 per second"
    assert search() == f"\r\r{line}\r{' ' * len(line)}\r"


def test_ctrl_c_removes_the_progress_line(monkeypatch, capsys, small_chain):
    def interrupted_search(seal_hash, difficulty, *, on_progress):
        on_progress(progress(20_000))
        raise KeyboardInterrupt

    times = iter([0.0, 5.0, 5.0])
    monkeypatch.setattr(mining.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(mining, "search", interrupted_search)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    with pytest.raises(KeyboardInterrupt):
        mining.mine(*small_chain)
    line = "  mining block 1: 20,000 hashes so far, 10,000 per second"
    assert capsys.readouterr().err == f"\r\r{line}\r{' ' * len(line)}\r"
    assert small_chain[0].height == 0


def test_a_high_difficulty_is_announced_with_an_estimate(monkeypatch, capsys):
    monkeypatch.setattr(mining, "measure_hash_rate", lambda: 16**5 / 10)
    mining.announce_difficulty(4)
    assert capsys.readouterr() == ("", "")
    mining.announce_difficulty(5)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines()[:2] == [
        "5 leading zeros = 1,048,576 expected hashes per block.",
        "This computer tries about 104,858 per second: 10.0 seconds per block on average.",
    ]


def test_the_hash_rate_is_plausible():
    assert 10_000 < mining.measure_hash_rate(0.01) < 1e9


# -- the console -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.0, "less than 0.1 ms"),
        (0.0032, "3.2 ms"),
        (0.25, "0.2 seconds"),
        (59.0, "59.0 seconds"),
        (90.0, "1.5 minutes"),
        (7_200.0, "2.0 hours"),
        (864_000_000.0, "10,000.0 days"),
    ],
)
def test_durations_use_a_suitable_unit(seconds, text):
    assert console.duration(seconds) == text


@pytest.mark.parametrize(
    ("started", "name"),
    [
        ("main.py", "python main.py"),
        ("/x/src/blockchain_demo/__main__.py", "python -m blockchain_demo"),
        ("/usr/bin/blockchain-demo", "blockchain-demo"),
        ("/x/pytest/__main__.py", "python main.py"),
    ],
)
def test_suggested_commands_start_like_this_one(monkeypatch, capsys, started, name):
    monkeypatch.setattr("sys.argv", [started])
    console.try_next({"tamper": "why", "web": "how"})
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == [f"  {name} tamper  why", f"  {name} web     how"]


def test_plurals():
    assert console.plural(1, "block") == "1 block"
    assert console.plural(0, "block") == "0 blocks"
    assert console.plural(65_536, "expected hash") == "65,536 expected hashes"
    assert console.plural(4, "process") == "4 processes"


def test_tables_align_numbers_to_the_right(capsys):
    console.table(["name", "coins"], [("Al", 1_000), ("Charlie", 7)], right=[1])
    assert capsys.readouterr().out.splitlines() == [
        "  name     coins",
        "  -------  -----",
        "  Al       1,000",
        "  Charlie      7",
    ]
    console.table([], [])
    assert capsys.readouterr().out == ""


def test_colours_are_only_for_terminals(monkeypatch, capsys):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    assert console.style("ok", "green") == "ok"
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert console.style("ok", "green") == "\x1b[32mok\x1b[0m"
    console.table(["a", "b"], [("ok", "x")], styles={"ok": "green"})
    assert capsys.readouterr().out.splitlines()[-1] == "  \x1b[32mok\x1b[0m  x"
    monkeypatch.setenv("NO_COLOR", "1")
    assert console.style("ok", "green") == "ok"
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert console.style("ok", "green") == "ok"


def test_text_from_strangers_cannot_control_the_terminal():
    assert console.printable("node\x1b[2J\r\n") == "node?[2J??"
    assert console.printable("José") == "José"


def test_people_give_names_to_addresses():
    people = People("Alice", "Bob")
    alice = Wallet.from_demo_name("alice").address
    assert people.name(alice) == "Alice"
    assert people.name("Bxyz") == "Bxyz"
    assert people.name(None) == "nobody"
    assert people.label("Alice") == "Alice (BJr8Cd…WshwD)"
    assert people.with_names(f"not the turn of {alice}") == "not the turn of Alice"
    people.add_address("the contract", "Cabc")
    assert people.name("Cabc") == "the contract"


def test_the_simulated_clock_only_moves_when_told():
    clock = SimulatedClock(1_000)
    assert (clock(), clock()) == (1_000, 1_000)
    clock.advance(2.5)
    assert clock() == 3_500


def test_characters_that_do_not_exist_get_a_stand_in(monkeypatch):
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    monkeypatch.setattr("sys.stderr", io.StringIO())  # it cannot be configured, and need not
    console.prepare_streams()
    print("BJr8Cd…WshwD pays 5 €")
    sys.stdout.flush()
    assert sys.stdout.buffer.getvalue().split() == [b"BJr8Cd~WshwD", b"pays", b"5", b"?"]
