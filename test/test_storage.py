import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from blockchain_demo.block import Block
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.errors import StorageError
from blockchain_demo.storage import BlockStore
from blockchain_demo.utils import canonical_json


@pytest.fixture(scope="module")
def blocks(config, alice, bob):
    """Return three blocks that follow each other. The second one has a payment."""
    now = config.genesis_timestamp
    chain = Blockchain(config, clock=lambda: now)
    chain.mine_block(alice.address)
    chain.add_transaction(alice.transfer(chain, bob.address, 5, timestamp=now))
    chain.mine_block(bob.address)
    chain.mine_block(alice.address)
    return chain.chain[1:]


@pytest.fixture(scope="module")
def log(config, blocks):
    """Return the lines of a healthy file."""
    first = canonical_json({"format": 1, "config": config.to_dict()})
    return [first + b"\n", *(canonical_json(block.to_dict()) + b"\n" for block in blocks)]


@pytest.fixture
def path(tmp_path):
    return tmp_path / "chain.jsonl"


@pytest.fixture
def quick_disk(monkeypatch):
    """Do not wait for the disk, for tests that write hundreds of times."""
    monkeypatch.setattr(os, "fsync", lambda descriptor: None)


def read(path, config):
    with BlockStore(path) as store:
        return list(store.load(config))


def error_of(path, config):
    """Return the error of loading a file, and make sure that the file is left alone."""
    before = path.read_bytes()
    with BlockStore(path) as store, pytest.raises(StorageError) as caught:
        Blockchain(config, store=store)
    assert path.read_bytes() == before
    return str(caught.value)


# --- Writing and reading --------------------------------------------------------------


def test_the_file_has_the_configuration_and_then_one_block_per_line(path, config, blocks, log):
    with BlockStore(path) as store:
        assert store.read_config() is None
        assert list(store.load(config)) == []
        assert store.read_config() == config
        for block in blocks:
            store.append(block)
        # Reading in between does not disturb: writes always go to the end.
        assert store.read_config() == config
        store.append(blocks[0])
    assert path.read_bytes() == b"".join([*log, log[1]])
    assert read(path, config) == [*blocks, blocks[0]]


def test_a_block_is_on_the_disk_when_append_returns(path, config, blocks, monkeypatch):
    synced = []
    monkeypatch.setattr(os, "fsync", lambda descriptor: synced.append(path.read_bytes()))
    with BlockStore(path) as store:
        list(store.load(config))
        assert synced == [path.read_bytes()] != [b""]
        store.append(blocks[0])
        assert len(synced) == 2
        assert Block.from_dict(json.loads(synced[1].splitlines()[1])) == blocks[0]


def test_a_chain_survives_a_restart(path, config, clock, alice, bob):
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store, clock=clock)
        for _ in range(3):
            chain.add_transaction(alice.transfer(chain, bob.address, 10, timestamp=clock.now))
            chain.mine_block(bob.address)
        saved = chain.chain
    with BlockStore(path) as store:
        chain = Blockchain(config, store=store, clock=clock)
        assert chain.chain == saved
        assert chain.balance_of(bob.address) == 1_000 + 3 * (10 + 50)
        chain.mine_block(alice.address)
        assert chain.height == 4
    assert read(path, config) == chain.chain[1:]


def test_the_directory_is_created(tmp_path, config):
    path = tmp_path / "data" / "node-1" / "chain.jsonl"
    assert read(path, config) == []
    assert path.exists()


# --- Killed while writing -------------------------------------------------------------


def test_an_incomplete_last_line_is_removed_wherever_it_was_cut(path, config, blocks, log, caplog):
    healthy, last = b"".join(log[:-1]), log[-1]
    for cut in range(len(last)):
        path.write_bytes(healthy + last[:cut])
        caplog.clear()
        assert read(path, config) == blocks[:-1]
        assert path.read_bytes() == healthy
        assert len(caplog.records) == (1 if cut else 0)
    assert caplog.messages == [f"Removing an incomplete block at the end of {path}"]


@pytest.mark.parametrize("cut", [1, 100, -1])
def test_writing_goes_on_after_the_repair(cut, path, config, blocks, log):
    path.write_bytes(b"".join(log[:-1]) + log[-1][:cut])
    with BlockStore(path) as store:
        assert list(store.load(config)) == blocks[:-1]
        store.append(blocks[-1])
    assert path.read_bytes() == b"".join(log)


def test_an_incomplete_first_line_starts_the_file_again(path, config, log, quick_disk):
    for cut in range(len(log[0])):
        path.write_bytes(log[0][:cut])
        with BlockStore(path) as store:
            assert store.read_config() is None
            assert list(store.load(config)) == []
        assert path.read_bytes() == log[0]


# --- Damage ---------------------------------------------------------------------------


@pytest.mark.parametrize("line", [1, 2, 3])
@pytest.mark.parametrize(
    "damage",
    [
        lambda line: b"\n",
        lambda line: b"garbage\n",
        lambda line: b"null\n",
        lambda line: line[: len(line) // 2] + b"\n",
        lambda line: line[:-1] + b" " + line,
        lambda line: line.replace(b'"nonce"', b'"nonse"'),
        lambda line: line.replace(b'"height":', b'"height":0.'),
        lambda line: b"\x00" * len(line) + b"\n",
        lambda line: b"\xff" + line,
        lambda line: b"[" * 200_000 + b"\n",
    ],
    ids=["blank", "text", "null", "half", "twice", "key", "float", "zeros", "binary", "deep"],
)
def test_a_damaged_line_is_an_error_and_not_the_end(line, damage, path, config, log):
    lines = [*log[:line], damage(log[line]), *log[line + 1 :]]
    path.write_bytes(b"".join(lines))
    start = len(b"".join(log[:line]))
    assert error_of(path, config).startswith(f"{path} is damaged at byte {start}: ")


def test_any_flipped_bit_before_the_last_block_is_noticed(path, config, log):
    # The last block is another matter: a change could, by luck, make another valid block.
    healthy = b"".join(log)
    for position in range(0, len(healthy) - len(log[-1]), 7):
        damaged = bytearray(healthy)
        damaged[position] ^= 1
        path.write_bytes(damaged)
        assert str(path) in error_of(path, config)


@pytest.mark.parametrize(
    ("order", "number"),
    [([0, 2, 3], 1), ([0, 1, 3], 2), ([0, 2, 1, 3], 1), ([0, 1, 3, 2], 2)],
    ids=["first-missing", "second-missing", "first-swapped", "second-swapped"],
)
def test_missing_or_swapped_blocks_are_noticed(order, number, path, config, log):
    path.write_bytes(b"".join(log[index] for index in order))
    message = error_of(path, config)
    assert message.startswith(f"{path} is damaged: block {number} is not valid (block ")
    assert message.endswith(" is not known)")


def test_a_forged_payment_in_the_file_is_noticed(path, config, blocks, log):
    forged = log[2].replace(b'"amount":5,', b'"amount":500,')
    assert forged != log[2]
    path.write_bytes(b"".join([log[0], log[1], forged, log[3]]))
    assert error_of(path, config) == (
        f"{path} is damaged: block 2 is not valid"
        " (the transactions are not those the header commits to)"
    )


# --- Files of somebody else -----------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [{"block_reward": 51}, {"name": "other"}, {"allocations": {}}, {"leading_zeros": 2}],
    ids=["reward", "name", "allocations", "difficulty"],
)
def test_the_file_of_another_chain(changes, path, config, log):
    path.write_bytes(b"".join(log))
    other = ChainConfig.from_dict({**config.to_dict(), **changes})
    assert error_of(path, other) == f"{path} has a chain with another configuration"
    with BlockStore(path) as store:
        assert store.read_config() == config


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b'{"config":{},"format":2}\n', "is not a chain file of this version"),
        (b'{"config":{}}\n', "is not a chain file of this version"),
        (b"[1]\n", "is not a chain file of this version"),
        (b"5\n", "is not a chain file of this version"),
        (b"\n", "does not start with a chain configuration: not valid JSON"),
        (b"Dear diary,\n", "does not start with a chain configuration: not valid JSON"),
        (b'{"format":1}\n', "configuration: chain configuration must be an object, not NoneType"),
        (b'{"config":{"name":"x"},"format":1}\n', "configuration: chain configuration is missing"),
        # Without an end of line, they could be taken for an unfinished chain file and
        # be deleted.
        (b"Dear diary", "is not a chain file"),
        (b"{}", "is not a chain file"),
        (b'{"cards":[1,2,3]}', "is not a chain file"),
        (b'{"config": {}}', "is not a chain file"),
        (b"\x00", "is not a chain file"),
    ],
)
def test_other_files_are_refused_and_left_alone(content, message, path, config):
    path.write_bytes(content)
    assert f"{path} " in error_of(path, config)
    with BlockStore(path) as store, pytest.raises(StorageError) as caught:
        store.read_config()
    assert message in str(caught.value)
    assert path.read_bytes() == content


def test_a_configuration_with_impossible_rules(path, config, log):
    path.write_bytes(log[0].replace(b'"block_reward":50', b'"block_reward":-1'))
    assert error_of(path, config) == (
        f"{path} does not start with a chain configuration:"
        " block_reward must be between 0 and 1000000, got -1"
    )


# --- One program at a time ------------------------------------------------------------


def test_the_file_is_locked_while_it_is_open(path, config):
    with BlockStore(path):
        with pytest.raises(StorageError) as caught:
            BlockStore(path)
        assert str(caught.value).startswith(f"{path} is in use by another process (")
    BlockStore(path).close()


def test_the_lock_on_windows(path, monkeypatch):
    """Windows locks bytes of a file. This only checks how its functions are called."""
    locked = []

    def locking(descriptor, mode, size):
        if locked:
            raise PermissionError(13, "Permission denied")
        locked.append((mode, os.lseek(descriptor, 0, os.SEEK_CUR), size))

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(LK_NBLCK=2, locking=locking))
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        with BlockStore(path), pytest.raises(StorageError, match="is in use by another process"):
            BlockStore(path)
    assert locked == [(2, 0, 1)]


def test_an_error_releases_the_lock(path, config):
    path.write_bytes(b"garbage\n")
    error_of(path, config)
    BlockStore(path).close()


def test_another_process_has_to_wait_until_the_first_one_ends(path):
    program = (
        "import sys, pathlib\n"
        "from blockchain_demo.storage import BlockStore\n"
        "store = BlockStore(pathlib.Path(sys.argv[1]))\n"
        "print('open', flush=True)\n"
        "sys.stdin.read()\n"
    )
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    with subprocess.Popen(
        [sys.executable, "-c", program, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=environment,
    ) as other:
        try:
            assert other.stdout.readline().strip() == b"open"
            with pytest.raises(StorageError, match="is in use by another process"):
                BlockStore(path)
        finally:
            other.kill()  # no chance to clean up
        other.wait()
        BlockStore(path).close()


# --- Trouble with the disk ------------------------------------------------------------


def test_a_directory_is_not_a_chain(tmp_path):
    path = tmp_path / "chain"
    path.mkdir()
    for _ in range(2):  # the second time shows that the lock was released
        with pytest.raises(StorageError) as caught:
            BlockStore(path)
        assert str(caught.value).startswith(f"{path} cannot be opened: ")


def test_an_impossible_directory_is_not_reported_as_a_lock(tmp_path):
    (tmp_path / "file").write_text("x")
    path = tmp_path / "file" / "chain.jsonl"
    with pytest.raises(StorageError) as caught:
        BlockStore(path)
    assert str(caught.value).startswith(f"{path} cannot be opened: ")


def test_a_full_disk(path, config, blocks, monkeypatch):
    def fail(descriptor):
        raise OSError(28, "No space left on device")

    with BlockStore(path) as store:
        chain = Blockchain(config, store=store)
        monkeypatch.setattr(os, "fsync", fail)
        with pytest.raises(StorageError) as caught:
            chain.add_block(blocks[0])
        assert str(caught.value) == (
            f"{path} cannot be written: [Errno 28] No space left on device"
        )
        # A block that is not safe on the disk is not part of the chain either.
        assert chain.height == 0
